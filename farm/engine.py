import asyncio
import json
import logging
import os
import signal
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import regex

from farm import storage as store
from server.submit_loop import get_fair_share

ROOT = Path(__file__).resolve().parent.parent
MAX_OUTPUT = 128 * 1024
MAX_MATCHES = 10000


def settings():
    rows = store.rows('SELECT value FROM settings WHERE id=1')
    if not rows:
        return dict(store.DEFAULTS)
    saved = json.loads(rows[0]['value'])
    return {**store.DEFAULTS, **saved,
            'submission_enabled': saved.get('submission_enabled', saved['protocol'] != 'disabled')}


def kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def record_finish(run_id, status, output, exit_code):
    with store.connect() as db:
        db.execute('UPDATE runs SET finished=?,status=?,output=?,exit_code=? WHERE id=?',
                   (time.time(), status, output, exit_code, run_id))


class Engine:
    def __init__(self):
        self.lock = threading.RLock()
        self.active = set()
        self.processes = {}
        self.generations = {}
        self.condition = asyncio.Condition()
        self.running_targets = 0
        self.target_limit = 16
        self.last_submit = 0
        self.submitting = False
        self.heartbeat = 0
        self.event_loop = None
        self.instance_counts = {}
        self.started_batches = {}

    def start(self):
        threading.Thread(target=lambda: asyncio.run(self.loop()), daemon=True, name='farm-scheduler').start()

    def stop_script(self, script_id):
        with self.lock:
            self.generations[script_id] = self.generations.get(script_id, 0) + 1
            for (sid, _), process in list(self.processes.items()):
                if sid == script_id:
                    kill_group(process)
        if self.event_loop:
            asyncio.run_coroutine_threadsafe(self.wake_waiters(), self.event_loop)

    async def wake_waiters(self):
        async with self.condition:
            self.condition.notify_all()

    def canceled(self, script):
        with self.lock:
            return self.generations.get(script['id'], 0) != script['_generation']

    def claim_script(self, sid):
        # Read the current configuration and reserve the slot together. A stop,
        # edit and start must not dispatch a stale snapshot fetched earlier.
        with self.lock:
            with store.connect() as db:
                row = db.execute('''SELECT s.*,g.targets,g.target_names,g.own_target,
                    g.flag_regex AS group_regex,g.period AS group_period,g.timeout AS group_timeout,
                    g.max_instances AS group_max_instances FROM scripts s JOIN services g ON s.service_id=g.id
                    WHERE s.id=? AND s.enabled=1 AND g.archived=0''',(sid,)).fetchone()
                if not row:
                    return None
                script = dict(row)
                now = time.time()
                if self.instance_counts.get(sid,0) >= (script['max_instances'] or script['group_max_instances']) or script['next_run']>now or sum(self.instance_counts.values())>=16:
                    return None
                db.execute('UPDATE scripts SET next_run=? WHERE id=?',
                           (now+(script['period'] or script['group_period']),sid))
                script['_generation'] = self.generations.get(sid,0)
            self.active.add(sid)
            self.instance_counts[sid] = self.instance_counts.get(sid,0)+1
            return script

    async def loop(self):
        self.event_loop = asyncio.get_running_loop()
        tasks = set()
        while True:
            try:
                self.heartbeat = time.time()
                config = await asyncio.to_thread(settings)
                async with self.condition:
                    self.target_limit = config.get('runner_concurrency', 16)
                    self.condition.notify_all()
                scripts = await asyncio.to_thread(store.rows, '''SELECT s.id FROM scripts s
                    JOIN services g ON s.service_id=g.id WHERE s.enabled=1 AND g.archived=0''')
                for row in scripts:
                    sid = row['id']
                    script = await asyncio.to_thread(self.claim_script,sid)
                    if not script:
                        continue
                    task = asyncio.create_task(self.run_batch(script))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
                if not self.submitting and time.time() - self.last_submit >= config['submit_period']:
                    self.last_submit = time.time()
                    self.submitting = True
                    threading.Thread(target=self.submit, args=(config,), daemon=True).start()
            except Exception:
                logging.exception('Scheduler recovered after an error')
            await asyncio.sleep(.25)

    async def run_batch(self, script):
        batch_id = uuid.uuid4().hex
        with self.lock:
            self.started_batches[batch_id] = (script['id'], time.time())
        try:
            with tempfile.TemporaryDirectory(prefix='farm-') as directory:
                path = Path(directory) / 'script.py'
                path.write_text(script['code'], encoding='utf-8')
                targets = json.loads(script['targets'])
                if script['own_target'] and script['own_target'] not in targets:
                    targets.append(script['own_target'])
                await asyncio.gather(*(self.run_target(script, target, path, batch_id) for target in targets))
        except Exception as error:
            await asyncio.to_thread(store.event, f"Script {script['id']} failed: {error}")
            logging.exception('Batch failed')
        finally:
            with self.lock:
                self.started_batches.pop(batch_id, None)
                self.instance_counts[script['id']] -= 1
                if self.instance_counts[script['id']] == 0:
                    self.instance_counts.pop(script['id'])
                    self.active.discard(script['id'])

    async def run_target(self, script, target, path, batch_id):
        async with self.condition:
            await self.condition.wait_for(lambda: self.canceled(script) or self.running_targets < self.target_limit)
            if self.canceled(script):
                return
            self.running_targets += 1
        try:
            if not self.canceled(script):
                await self.run_target_process(script, target, path, batch_id)
        except Exception as error:
            logging.exception('Target failed')
            await asyncio.to_thread(store.event, f"Target {target} for script {script['id']}: {error}")
        finally:
            async with self.condition:
                self.running_targets -= 1
                self.condition.notify_all()

    async def run_target_process(self, script, target, path, batch_id):
        enabled = await asyncio.to_thread(store.rows, 'SELECT enabled FROM scripts WHERE id=?', (script['id'],))
        if self.canceled(script) or not enabled or not enabled[0]['enabled']:
            return
        def create_run():
            with store.connect() as db:
                return db.execute('''INSERT INTO runs
                    (script_id,service_id,script_name,target,started,status,batch_id,is_own)
                    VALUES (?,?,?,?,?,'RUNNING',?,?)''',
                    (script['id'], script['service_id'], script['name'], target, time.time(), batch_id,
                     target == script['own_target'] or bool(store.own_service(db,target)))).lastrowid
        run_id = await asyncio.to_thread(create_run)
        team_name = 'Наша команда' if target == script['own_target'] else json.loads(script['target_names']).get(target, '')
        if team_name:
            def label_run():
                with store.connect() as db:
                    db.execute('UPDATE runs SET team_name=? WHERE id=?', (team_name, run_id))
            await asyncio.to_thread(label_run)
        host, port = split_target(target)
        pattern = script['flag_regex'] or script['group_regex']
        environment = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8',
                       'PYTHONUNBUFFERED': '1', 'FARM_TARGET': target, 'FARM_HOST': host,
                       'FARM_PORT': str(port), 'FARM_FLAG_REGEX': pattern,
                       'FARM_SERVICE_ID': str(script['service_id']), 'FARM_SCRIPT_ID': str(script['id'])}
        try:
            process = await asyncio.create_subprocess_exec(sys.executable, str(ROOT / 'farm/child.py'),
                str(path), host, str(port), cwd=path.parent, env=environment,
                start_new_session=True, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        except Exception as error:
            await asyncio.to_thread(record_finish, run_id, 'ERROR', str(error), None)
            return
        with self.lock:
            self.processes[script['id'], run_id] = process
        if self.canceled(script):
            kill_group(process)
        output = bytearray()
        limited = False

        async def collect():
            nonlocal limited
            while True:
                chunk = await process.stdout.read(4096)
                if not chunk:
                    break
                output.extend(chunk[:max(0, MAX_OUTPUT - len(output))])
                if len(output) >= MAX_OUTPUT:
                    limited = True
                    kill_group(process)
                    break
            await process.wait()

        status = 'OK'
        try:
            await asyncio.wait_for(collect(), timeout=script['timeout'] or script['group_timeout'])
            if process.returncode:
                status = 'ERROR'
        except asyncio.TimeoutError:
            status = 'TIMEOUT'
        finally:
            kill_group(process)
            await process.wait()
            with self.lock:
                self.processes.pop((script['id'], run_id), None)
        text = output.decode('utf-8', errors='replace')
        if self.canceled(script):
            status = 'STOPPED'
        try:
            def extract():
                matches = regex.finditer(pattern, text, timeout=.2)
                return list(dict.fromkeys(match.group(0) for _, match in zip(range(MAX_MATCHES), matches)
                                          if match.end() > match.start()))
            values = await asyncio.to_thread(extract)
            await asyncio.to_thread(store.ingest, values, script['name'], target,
                                    script['service_id'], script['id'], run_id, team_name=team_name,
                                    is_own=target == script['own_target'])
        except Exception as error:
            status = 'REGEX_ERROR'
            text += '\n' + str(error)
        if limited:
            status = 'OUTPUT_LIMIT'
        await asyncio.to_thread(record_finish, run_id, status, text, process.returncode)

    def submit(self, config):
        try:
            cutoff = time.time() - config['flag_lifetime']
            if config.get('expire_queued', False):
                with store.connect() as db:
                    db.execute("UPDATE flags SET status='SKIPPED',response='Flag lifetime exceeded' WHERE status='QUEUED' AND created<?", (cutoff,))
            if config['protocol'] == 'disabled' or not config.get('submission_enabled', True):
                return
            with store.connect() as db:
                db.execute("""UPDATE flags SET status='SKIPPED',response='Своя цель, отправка исключена'
                    WHERE status='QUEUED' AND target IN (SELECT own_target FROM services WHERE own_target!='')""")
                queued = [dict(row) for row in db.execute("SELECT * FROM flags WHERE status='QUEUED'")]
            groups = {}
            for row in queued:
                groups.setdefault((row['script_name'], row['target']), []).append(row)
            batch = get_fair_share(groups.values(), config['submit_limit'])
            if not batch:
                return
            import subprocess
            process = subprocess.Popen([sys.executable, '-m', 'farm.protocol_worker'], cwd=ROOT,
                start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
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
                    status = result.get('status', 'QUEUED')
                    if status not in ('QUEUED', 'ACCEPTED', 'REJECTED', 'SKIPPED'):
                        status = 'QUEUED'
                    response = str(result.get('response', 'Adapter omitted status' if 'status' not in result else ''))[:4000]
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
