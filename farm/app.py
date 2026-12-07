import ast
import hmac
import io
import json
import os
import time

import regex
from flask import Flask, Response, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException

from farm import storage as store
from farm.engine import Engine, ROOT, settings, split_target

app = Flask(__name__, static_folder=str(ROOT / 'farm/web'), static_url_path='/static')
app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024
engine = Engine()


def fail(message):
    raise ValueError(message)


def number(value, minimum=1, maximum=86400):
    value = float(value)
    if not minimum <= value <= maximum:
        fail(f'Value must be between {minimum} and {maximum}')
    return value


def pattern(value):
    if not isinstance(value, str) or not value or len(value) > 2000:
        fail('Flag regex is required, maximum 2000 characters')
    compiled = regex.compile(value)
    if compiled.search('', timeout=.1):
        fail('Flag regex must not match an empty string')
    return value


def code(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 250000:
        fail('Python source is required, maximum 250 KB')
    ast.parse(value)
    return value


def name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 120:
        fail('Name must contain 1 to 120 characters')
    return value.strip()


@app.before_request
def authorize():
    if request.path == '/healthz':
        return
    token = request.headers.get('X-Token', '')
    bearer = request.headers.get('Authorization', '')
    auth = request.authorization
    expected = os.environ.get('FARM_TOKEN', '')
    if expected and (hmac.compare_digest(token, expected) or hmac.compare_digest(bearer, 'Bearer ' + expected)):
        return
    password = os.environ.get('FARM_PASSWORD', '')
    if password and auth and auth.type == 'basic' and hmac.compare_digest(auth.password or '', password):
        return
    return Response('Authentication required', 401, {'WWW-Authenticate': 'Basic realm="CTF Farm"'})


@app.before_request
def check_origin():
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        origin = request.headers.get('Origin')
        if origin and origin != request.host_url.rstrip('/'):
            return jsonify(error='Cross-origin request rejected'), 403


@app.after_request
def headers(response):
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Content-Security-Policy'] = "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'"
    return response


@app.errorhandler(Exception)
def error(error):
    if isinstance(error, HTTPException):
        return jsonify(error=error.description), error.code
    if isinstance(error, (ValueError, KeyError, TypeError, SyntaxError, regex.error)):
        return jsonify(error=str(error)), 400
    app.logger.exception('Request failed')
    return jsonify(error='Internal error, see server logs'), 500


@app.get('/healthz')
def health():
    ok = time.time() - engine.heartbeat < 10
    return jsonify(status='ok' if ok else 'starting'), 200 if ok else 503


@app.get('/')
def home():
    return send_from_directory(app.static_folder, 'index.html')


@app.get('/api/v1/services')
def services():
    result = store.rows('SELECT * FROM services ORDER BY id')
    for row in result:
        row['targets'] = json.loads(row['targets'])
    return jsonify(result)


@app.route('/api/v1/services', methods=['POST'])
@app.route('/api/v1/services/<int:sid>', methods=['PUT'])
def save_service(sid=None):
    data = request.get_json()
    targets = data['targets']
    if isinstance(targets, str):
        targets = targets.splitlines()
    targets = list(dict.fromkeys(target.strip() for target in targets if target.strip()))
    if not 1 <= len(targets) <= 2000:
        fail('Specify 1 to 2000 host:port targets')
    for target in targets:
        host, port = split_target(target)
        if not host or any(char.isspace() for char in host) or '/' in host or not 1 <= port <= 65535:
            fail('Invalid host:port target')
    values = (name(data['name']), json.dumps(targets), pattern(data['flag_regex']),
              number(data.get('period', 120)), number(data.get('timeout', 15), maximum=300))
    with store.connect() as db:
        if sid:
            if not db.execute('SELECT id FROM services WHERE id=?', (sid,)).fetchone():
                return jsonify(error='Service not found'), 404
            db.execute('UPDATE services SET name=?,targets=?,flag_regex=?,period=?,timeout=? WHERE id=?', values + (sid,))
        else:
            sid = db.execute('INSERT INTO services(name,targets,flag_regex,period,timeout) VALUES (?,?,?,?,?)', values).lastrowid
    return jsonify(id=sid)


@app.get('/api/v1/scripts')
def scripts():
    result = store.rows('''SELECT s.*,g.name AS service_name,g.period AS group_period,
        g.timeout AS group_timeout,g.flag_regex AS group_regex FROM scripts s
        JOIN services g ON g.id=s.service_id ORDER BY s.service_id,s.id''')
    with engine.lock:
        for row in result:
            row['running'] = row['id'] in engine.active
    return jsonify(result)


@app.route('/api/v1/scripts', methods=['POST'])
@app.route('/api/v1/scripts/<int:sid>', methods=['PUT'])
def save_script(sid=None):
    if request.mimetype == 'multipart/form-data':
        data = dict(request.form)
        upload = request.files.get('file')
        if upload:
            data['code'] = upload.read().decode('utf-8-sig')
            data.setdefault('name', upload.filename)
    else:
        data = request.get_json()
    service_id = int(data['service_id'])
    if not store.rows('SELECT id FROM services WHERE id=?', (service_id,)):
        fail('Service not found')
    values = (service_id, name(data['name']), code(data['code']),
              pattern(data['flag_regex']) if data.get('flag_regex') else None,
              number(data['period']) if data.get('period') else None,
              number(data['timeout'], maximum=300) if data.get('timeout') else None, time.time())
    with engine.lock, store.connect() as db:
        if sid:
            if sid in engine.active:
                return jsonify(error='Stop the script and wait for completion before editing'), 409
            if not db.execute('SELECT id FROM scripts WHERE id=?', (sid,)).fetchone():
                return jsonify(error='Script not found'), 404
            db.execute('UPDATE scripts SET service_id=?,name=?,code=?,flag_regex=?,period=?,timeout=?,updated=? WHERE id=?', values + (sid,))
        else:
            sid = db.execute('''INSERT INTO scripts
                (service_id,name,code,flag_regex,period,timeout,updated,created) VALUES (?,?,?,?,?,?,?,?)''', values + (time.time(),)).lastrowid
    return jsonify(id=sid)


@app.post('/api/v1/scripts/<int:sid>/<action>')
def action(sid, action):
    if action not in ('start', 'stop'):
        fail('Unknown action')
    with engine.lock, store.connect() as db:
        if not db.execute('SELECT id FROM scripts WHERE id=?', (sid,)).fetchone():
            return jsonify(error='Script not found'), 404
        db.execute('UPDATE scripts SET enabled=?,next_run=? WHERE id=?',
                   (action != 'stop', 0 if action != 'stop' else time.time(), sid))
    if action == 'stop':
        engine.stop_script(sid)
    return jsonify(ok=True)


def page_args():
    return min(200, max(1, int(request.args.get('limit', 50)))), max(0, int(request.args.get('offset', 0)))


@app.get('/api/v1/runs')
def runs():
    where, args = [], []
    for key in ('script_id', 'service_id'):
        if request.args.get(key):
            where.append(key + '=?')
            args.append(int(request.args[key]))
    if request.args.get('only_flags') == '1':
        where.append('found>0')
    if request.args.get('since'):
        where.append('started>=?')
        args.append(float(request.args['since']))
    clause = ' WHERE ' + ' AND '.join(where) if where else ''
    count = store.rows('SELECT COUNT(*) AS n FROM runs' + clause, args)[0]['n']
    result = store.rows('SELECT * FROM runs' + clause + ' ORDER BY id DESC LIMIT ? OFFSET ?', args + list(page_args()))
    for row in result:
        row.pop('output')
    return jsonify(items=result, total=count)


@app.get('/api/v1/runs/<int:rid>')
def run_detail(rid):
    rows = store.rows('SELECT * FROM runs WHERE id=?', (rid,))
    if not rows:
        return jsonify(error='Run not found'), 404
    result = rows[0]
    result['flags'] = store.rows('''SELECT d.*,f.status,f.response,f.attempts FROM discoveries d
        JOIN flags f ON f.flag=d.flag WHERE d.run_id=? ORDER BY d.id''', (rid,))
    return jsonify(result)


@app.get('/api/v1/flags')
def flags():
    where, args = [], []
    for key in ('status', 'script_name', 'target'):
        if request.args.get(key):
            where.append(key + '=?')
            args.append(request.args[key])
    if request.args.get('q'):
        where.append('(instr(flag,?)>0 OR instr(response,?)>0)')
        args += [request.args['q']] * 2
    if request.args.get('service_id'):
        where.append('service_id=?')
        args.append(int(request.args['service_id']))
    clause = ' WHERE ' + ' AND '.join(where) if where else ''
    return jsonify(total=store.rows('SELECT COUNT(*) AS n FROM flags' + clause, args)[0]['n'],
        items=store.rows('SELECT * FROM flags' + clause + ' ORDER BY created DESC LIMIT ? OFFSET ?', args + list(page_args())))


@app.get('/api/v1/flag')
def flag_detail():
    flag = request.args['flag']
    return jsonify(discoveries=store.rows('SELECT * FROM discoveries WHERE flag=? ORDER BY id DESC', (flag,)),
                   attempts=store.rows('SELECT * FROM attempts WHERE flag=? ORDER BY id DESC', (flag,)))


@app.get('/api/v1/stats')
def stats():
    cutoff = time.time() - number(request.args.get('window', 300), maximum=604800)
    groups = store.rows('''SELECT d.script_id,d.service_id,COUNT(*) AS found,SUM(1-d.duplicate) AS fresh,
        SUM(d.duplicate) AS duplicates,SUM(CASE WHEN f.status='ACCEPTED' THEN 1 ELSE 0 END) AS accepted
        FROM discoveries d JOIN flags f ON d.flag=f.flag WHERE d.created>=?
        GROUP BY d.script_id,d.service_id''', (cutoff,))
    return jsonify(groups=groups, queue=store.rows('SELECT status,COUNT(*) AS count FROM flags GROUP BY status'),
        events=store.rows('SELECT * FROM events ORDER BY id DESC LIMIT 10'), heartbeat=engine.heartbeat)


@app.route('/api/v1/settings', methods=['GET', 'PUT'])
def configuration():
    if request.method == 'GET':
        return jsonify(settings())
    data = request.get_json()
    if data['protocol'] not in ('disabled', 'custom', 'ructf_tcp', 'ructf_http', 'forcad_tcp', 'volgactf'):
        fail('Unknown protocol')
    if not isinstance(data.get('config'), dict):
        fail('Protocol config must be a JSON object')
    if data['protocol'] == 'custom':
        code(data['custom_code'])
    data = {'protocol': data['protocol'], 'config': data['config'],
            'custom_code': data.get('custom_code', ''),
            'submit_period': number(data.get('submit_period', 5)),
            'submit_limit': int(number(data.get('submit_limit', 50), maximum=1000)),
            'flag_lifetime': number(data.get('flag_lifetime', 300))}
    with store.connect() as db:
        db.execute('INSERT OR REPLACE INTO settings(id,value) VALUES(1,?)', (json.dumps(data),))
    return jsonify(ok=True)


@app.get('/api/get_config')
def legacy_config():
    service_id = request.args.get('service_id')
    rows = store.rows('SELECT * FROM services' + (' WHERE id=?' if service_id else ' ORDER BY id LIMIT 1'),
                      (int(service_id),) if service_id else ())
    if not rows:
        fail('Create a service first')
    service = rows[0]
    config = settings()
    return jsonify(TEAMS={target: target for target in json.loads(service['targets'])},
                   FLAG_FORMAT=service['flag_regex'], FLAG_LIFETIME=config['flag_lifetime'],
                   SUBMIT_PERIOD=config['submit_period'])


@app.post('/api/post_flags')
@app.post('/api/v1/flags')
def receive_flags():
    data = request.get_json()
    if not isinstance(data, list) or len(data) > 10000:
        fail('Expected a list of up to 10000 flags')
    fresh = 0
    for item in data:
        flag = item['flag']
        if not isinstance(flag, str) or not 1 <= len(flag) <= 4096:
            fail('Invalid flag value')
        fresh += store.ingest([flag], name(item.get('sploit', 'API')), name(item.get('team', '*')),
                              int(item['service_id']) if item.get('service_id') else None)
    return jsonify(found=len(data), fresh=fresh, duplicates=len(data) - fresh)


@app.get('/api/v1/backup')
def backup():
    import sqlite3
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, 'farm.sqlite')
        with store.connect() as source, sqlite3.connect(path) as destination:
            source.backup(destination)
        with open(path, 'rb') as file:
            data = file.read()
    return Response(data, mimetype='application/vnd.sqlite3',
                    headers={'Content-Disposition': 'attachment; filename=farm.sqlite'})


def main():
    import fcntl
    import signal
    from waitress import serve
    if not os.environ.get('FARM_PASSWORD') or not os.environ.get('FARM_TOKEN'):
        raise RuntimeError('Set FARM_PASSWORD and FARM_TOKEN before starting')
    lock = open(store.DATA / 'worker.lock', 'w')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    store.init()
    engine.start()
    def terminate(signum, frame):
        with engine.lock:
            for process in list(engine.processes.values()):
                from farm.engine import kill_group
                kill_group(process)
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, terminate)
    serve(app, host=os.environ.get('FARM_BIND', '0.0.0.0'), port=int(os.environ.get('FARM_PORT', 48763)), threads=12)


if __name__ == '__main__':
    main()
