import concurrent.futures
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import regex

from farm import storage as store
from server.submit_loop import get_fair_share

ROOT = Path(__file__).resolve().parent.parent
MAX_OUTPUT = 128 * 1024
MAX_MATCHES = 10000


def settings():
    rows = store.rows('SELECT value FROM settings WHERE id=1')
    return json.loads(rows[0]['value']) if rows else dict(store.DEFAULTS)


def kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class Engine:
    def __init__(self):
        self.lock = threading.RLock()
        self.active = set()
        self.processes = {}
        self.pending = set()
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=16)
        self.process_slots = threading.BoundedSemaphore(8)
        self.last_submit = 0
        self.submitting = False
        self.heartbeat = 0

    def start(self):
        threading.Thread(target=self.loop, daemon=True, name='farm-scheduler').start()

    def stop_script(self, script_id):
        with self.lock:
            self.pending.discard(script_id)
            for (sid, _), process in list(self.processes.items()):
                if sid == script_id:
                    kill_group(process)

    def loop(self):
        while True:
            try:
                self.heartbeat = time.time()
                with self.lock:
                    scripts = store.rows('''SELECT s.*,g.targets,g.flag_regex AS group_regex,
                        g.period AS group_period,g.timeout AS group_timeout FROM scripts s
                        JOIN services g ON s.service_id=g.id WHERE s.enabled=1''')
                    for script in scripts:
                        sid = script['id']
                        if sid in self.active or (script['next_run'] > time.time() and sid not in self.pending):
                            continue
                        if len(self.active) >= 16:
                            break
                        self.pending.discard(sid)
                        self.active.add(sid)
                        with store.connect() as db:
                            db.execute('UPDATE scripts SET next_run=? WHERE id=?',
                                       (time.time() + (script['period'] or script['group_period']), sid))
                        self.pool.submit(self.run_batch, script)
                config = settings()
                if not self.submitting and time.time() - self.last_submit >= config['submit_period']:
                    self.last_submit = time.time()
                    self.submitting = True
                    threading.Thread(target=self.submit, args=(config,), daemon=True).start()
            except Exception:
                logging.exception('Scheduler recovered after an error')
            time.sleep(.5)

    def run_batch(self, script):
        try:
            with tempfile.TemporaryDirectory(prefix='farm-') as directory:
                path = Path(directory) / 'script.py'
                path.write_text(script['code'], encoding='utf-8')
                # Per-script targets use a bounded pool. Total processes are also capped below.
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    list(pool.map(lambda target: self.run_target(script, target, path), json.loads(script['targets'])))
        except Exception as error:
            store.event(f"Script {script['id']} failed: {error}")
            logging.exception('Batch failed')
        finally:
            with self.lock:
                self.active.discard(script['id'])

    def run_target(self, script, target, path):
        with self.process_slots:
            self.run_target_process(script, target, path)

    def run_target_process(self, script, target, path):
        with self.lock:
            enabled = store.rows('SELECT enabled FROM scripts WHERE id=?', (script['id'],))
            if not enabled or not enabled[0]['enabled']:
                return
            with store.connect() as db:
                run_id = db.execute('''INSERT INTO runs
                    (script_id,service_id,script_name,target,started,status) VALUES (?,?,?,?,?,'RUNNING')''',
                    (script['id'], script['service_id'], script['name'], target, time.time())).lastrowid
            host, port = split_target(target)
            pattern = script['flag_regex'] or script['group_regex']
            environment = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8',
                           'PYTHONUNBUFFERED': '1', 'FARM_TARGET': target, 'FARM_HOST': host,
                           'FARM_PORT': str(port), 'FARM_FLAG_REGEX': pattern,
                           'FARM_SERVICE_ID': str(script['service_id']), 'FARM_SCRIPT_ID': str(script['id'])}
            try:
                process = subprocess.Popen([sys.executable, str(ROOT / 'farm/child.py'), str(path), host, str(port)],
                    cwd=path.parent, env=environment, start_new_session=True,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                self.processes[script['id'], run_id] = process
            except Exception as error:
                with store.connect() as db:
                    db.execute("UPDATE runs SET finished=?,status='ERROR',output=? WHERE id=?",
                               (time.time(), str(error), run_id))
                return
        output = bytearray()
        state = {'limited': False}

        def read_output():
            while True:
                chunk = process.stdout.read(4096)
                if not chunk:
                    return
                output.extend(chunk[:max(0, MAX_OUTPUT - len(output))])
                if len(output) >= MAX_OUTPUT:
                    state['limited'] = True
                    kill_group(process)
                    return

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()
        status = 'OK'
        try:
            process.wait(timeout=script['timeout'] or script['group_timeout'])
            if process.returncode:
                status = 'ERROR'
        except subprocess.TimeoutExpired:
            status = 'TIMEOUT'
        finally:
            kill_group(process)
            process.wait()
            reader.join(2)
            process.stdout.close()
            with self.lock:
                self.processes.pop((script['id'], run_id), None)
        text = output.decode('utf-8', errors='replace')
        enabled = store.rows('SELECT enabled FROM scripts WHERE id=?', (script['id'],))
        if enabled and not enabled[0]['enabled']:
            status = 'STOPPED'
        try:
            matches = regex.finditer(pattern, text, timeout=.2)
            values = list(dict.fromkeys(match.group(0) for _, match in zip(range(MAX_MATCHES), matches)))
            store.ingest(values, script['name'], target, script['service_id'], script['id'], run_id)
        except Exception as error:
            status = 'REGEX_ERROR'
            text += '\n' + str(error)
        if state['limited']:
            status = 'OUTPUT_LIMIT'
        with store.connect() as db:
            db.execute('UPDATE runs SET finished=?,status=?,output=?,exit_code=? WHERE id=?',
                       (time.time(), status, text, process.returncode, run_id))

    def submit(self, config):
        try:
            cutoff = time.time() - config['flag_lifetime']
            with store.connect() as db:
                db.execute("UPDATE flags SET status='SKIPPED',response='Flag lifetime exceeded' WHERE status='QUEUED' AND created<?", (cutoff,))
            if config['protocol'] == 'disabled':
                return
            queued = store.rows("SELECT * FROM flags WHERE status='QUEUED'")
            groups = {}
            for row in queued:
                groups.setdefault((row['script_name'], row['target']), []).append(row)
            batch = get_fair_share(groups.values(), config['submit_limit'])
            if not batch:
                return
            process = subprocess.Popen([sys.executable, '-m', 'farm.protocol_worker'], cwd=ROOT,
                                       start_new_session=True, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       env={'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8'})
            try:
                out, err = process.communicate(json.dumps({'settings': config, 'flags': batch}).encode(), timeout=20)
                if process.returncode:
                    raise ValueError(err.decode(errors='replace')[-3000:])
                results = {row['flag']: row for row in json.loads(out)}
            except Exception as error:
                results = {row['flag']: {'status': 'QUEUED', 'response': str(error)} for row in batch}
            finally:
                kill_group(process)
                process.wait()
            with store.connect() as db:
                for row in batch:
                    result = results.get(row['flag'], {'status': 'QUEUED', 'response': 'Adapter omitted flag'})
                    status = result['status']
                    if status not in ('QUEUED', 'ACCEPTED', 'REJECTED', 'SKIPPED'):
                        status = 'QUEUED'
                    response = str(result.get('response', ''))[:4000]
                    db.execute('INSERT INTO attempts(flag,created,status,response) VALUES (?,?,?,?)',
                               (row['flag'], time.time(), status, response))
                    db.execute('UPDATE flags SET status=?,response=?,attempts=attempts+1 WHERE flag=?',
                               (status, response, row['flag']))
        except Exception as error:
            logging.exception('Submission recovered after an error')
            store.event(f'Submission error: {error}')
        finally:
            self.submitting = False


def split_target(target):
    if target.startswith('['):
        host, port = target[1:].split(']:', 1)
    else:
        host, port = target.rsplit(':', 1)
    return host, int(port)
