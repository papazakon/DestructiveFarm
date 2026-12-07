import ast
import hashlib
import hmac
import json
import os
import sqlite3
import time
from datetime import timedelta

import regex
from flask import Flask, Response, jsonify, redirect, render_template, request, send_from_directory, session
from werkzeug.exceptions import HTTPException

from farm import storage as store
from farm.engine import Engine, ROOT, settings, split_target

app = Flask(__name__, static_folder=str(ROOT / 'farm/web'), static_url_path='/static')
app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024
app.secret_key = os.environ.get('FARM_SESSION_SECRET') or os.environ.get('FARM_TOKEN')
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30))
engine = Engine()


def fail(message):
    raise ValueError(message)


def number(value, minimum=1, maximum=86400):
    value = float(value)
    if not minimum <= value <= maximum:
        fail(f'Value must be between {minimum} and {maximum}')
    return value


def instances(value):
    value = number(value, maximum=4)
    if not value.is_integer():
        fail('max_instances must be an integer from 1 to 4')
    return int(value)


def optional_number(value, maximum=86400):
    return None if value is None or value == '' else number(value, maximum=maximum)


def pattern(value):
    if not isinstance(value, str) or not value or len(value) > 2000:
        fail('Flag regex is required, maximum 2000 characters')
    compiled = regex.compile(value)
    try:
        if compiled.search('', timeout=.1):
            fail('Flag regex must not match an empty string')
    except (TimeoutError, RecursionError):
        fail('Регулярное выражение слишком сложное для проверки')
    return value


def code(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 250000:
        fail('Python source is required, maximum 250 KB')
    try:
        ast.parse(value)
    except SyntaxError as error:
        fail(f'Python, строка {error.lineno}, столбец {error.offset}: {error.msg}')
    return value


def code_warnings(source):
    warnings = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == 'argv':
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int) and node.slice.value > 2:
                warnings.append(f'Строка {node.lineno}: argv[{node.slice.value}] не передается фермой. Доступны argv[1] = host и argv[2] = port. Для дополнительных аргументов нужен собственный default.')
    if not any(marker in source for marker in ('argv', 'FARM_TARGET', 'FARM_HOST', 'argparse', 'click')):
        warnings.append('Не видно чтения цели. Используй sys.argv[1] для host и sys.argv[2] для port или переменные FARM_HOST и FARM_PORT.')
    if 'argparse' in source or 'click' in source:
        warnings.append('Ферма передает позиционные host и port. Проверь совместимость парсера аргументов.')
    return warnings


@app.post('/api/v1/scripts/validate')
def validate_script():
    source = code(request.get_json()['code'])
    return jsonify(valid=True, warnings=code_warnings(source))


def name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 120:
        fail('Name must contain 1 to 120 characters')
    return value.strip()


@app.before_request
def authorize():
    if request.path in ('/healthz', '/login') or request.path.startswith('/static/'):
        return
    token = request.headers.get('X-Token', '')
    bearer = request.headers.get('Authorization', '')
    auth = request.authorization
    expected = os.environ.get('FARM_TOKEN', '')
    if expected and (secure_equal(token, expected) or secure_equal(bearer, 'Bearer ' + expected)):
        return
    password = os.environ.get('FARM_PASSWORD', '')
    username = os.environ.get('FARM_USERNAME', 'admin')
    if password and auth and auth.type == 'basic' and secure_equal(auth.username or '', username) and secure_equal(auth.password or '', password):
        return
    if password and session.get('identity') and secure_equal(session['identity'], session_identity()):
        return
    if request.path.startswith('/api/'):
        return jsonify(error='Authentication required'), 401
    return redirect('/login', code=303)


def secure_equal(left, right):
    return hmac.compare_digest(left.encode('utf-8'), right.encode('utf-8'))


def session_identity():
    value = os.environ.get('FARM_USERNAME', 'admin') + '\0' + os.environ.get('FARM_PASSWORD', '')
    return hmac.new(str(app.secret_key).encode(), value.encode(), hashlib.sha256).hexdigest()


@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    username = request.form.get('username', '')
    if request.method == 'POST':
        password = os.environ.get('FARM_PASSWORD', '')
        if password and secure_equal(username, os.environ.get('FARM_USERNAME', 'admin')) and secure_equal(request.form.get('password', ''), password):
            session.clear()
            session['identity'] = session_identity()
            session.permanent = request.form.get('remember') == 'on'
            return redirect('/', code=303)
        error = 'Проверь логин и пароль'
    return render_template('login.html', error=error, username=username), 401 if error else 200


@app.post('/logout')
def logout():
    session.clear()
    return redirect('/login', code=303)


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
    response.headers['Content-Security-Policy'] = "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    return response


@app.errorhandler(Exception)
def error(error):
    if isinstance(error, HTTPException):
        return jsonify(error=error.description), error.code
    if isinstance(error, (ValueError, KeyError, TypeError, SyntaxError, regex.error)):
        return jsonify(error=str(error)), 400
    if isinstance(error, sqlite3.OperationalError):
        app.logger.exception('Database operation unavailable')
        return jsonify(error='База временно недоступна. Повтори запрос или проверь диск и журнал сервера.'), 503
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
        row['target_names'] = json.loads(row['target_names'])
    return jsonify(result)


@app.get('/api/v1/capabilities')
def capabilities():
    return jsonify(api_version=1, revision=os.environ.get('FARM_REVISION', 'unknown'), runner='asyncio',
        limits={'running_batches':16,'instances_per_script_max':4,'concurrent_targets_max':16,'source_characters':250000,'output_bytes':128*1024},
        authentication={'browser':'/login','api':['X-Token','Authorization: Bearer']},
        routes=sorted([{'path':rule.rule,'methods':sorted(rule.methods - {'HEAD','OPTIONS'})}
                       for rule in app.url_map.iter_rules() if rule.rule.startswith('/api/')], key=lambda row:row['path']))


@app.route('/api/v1/services', methods=['POST'])
@app.route('/api/v1/services/<int:sid>', methods=['PUT'])
def save_service(sid=None):
    data = request.get_json()
    targets = data['targets']
    if isinstance(targets, str):
        targets = targets.splitlines()
    target_names = dict(data.get('target_names', {}))
    addresses = []
    for entry in targets:
        team = ''
        if isinstance(entry, dict):
            if not isinstance(entry.get('address'), str) or not isinstance(entry.get('team', ''), str):
                fail('Target address and team must be strings')
            address, team = entry['address'].strip(), entry.get('team', '').strip()
        elif not isinstance(entry, str):
            fail('Target must be a host:port string or an object with address and team')
        elif '|' in entry:
            team, address = (part.strip() for part in entry.split('|', 1))
        else:
            address = entry.strip()
        if address:
            addresses.append(address)
            if team:
                target_names[address] = name(team)
    targets = list(dict.fromkeys(addresses))
    if any(target not in targets for target in target_names):
        fail('Team names must refer to configured targets')
    target_names = {target: name(team) for target, team in target_names.items() if team}
    if not 1 <= len(targets) <= 2000:
        fail('Specify 1 to 2000 host:port targets')
    for target in targets:
        host, port = split_target(target)
        if not host or any(char.isspace() for char in host) or '/' in host or not 1 <= port <= 65535:
            fail('Invalid host:port target')
    values = (name(data['name']), json.dumps(targets), pattern(data['flag_regex']),
              number(data.get('period', 120)), number(data.get('timeout', 120), maximum=300))
    values += (json.dumps(target_names),)
    previous = store.rows('SELECT archived,own_target FROM services WHERE id=?', (sid,)) if sid else []
    archived = data.get('archived', previous[0]['archived'] if previous else False)
    if archived not in (True, False, 0, 1):
        fail('archived must be a boolean')
    values += (int(archived),)
    values += (instances(data.get('max_instances', 2)),)
    own_target = data.get('own_target', previous[0]['own_target'] if previous else '')
    if not isinstance(own_target, str):
        fail('own_target must be a host:port string or empty')
    own_target = own_target.strip()
    if own_target:
        host, port = split_target(own_target)
        if not host or any(char.isspace() for char in host) or '/' in host or not 1 <= port <= 65535:
            fail('Invalid own_target host:port')
    values += (own_target,)
    stopped = []
    with engine.lock, store.connect() as db:
        if sid:
            if not db.execute('SELECT id FROM services WHERE id=?', (sid,)).fetchone():
                return jsonify(error='Service not found'), 404
            db.execute('UPDATE services SET name=?,targets=?,flag_regex=?,period=?,timeout=?,target_names=?,archived=?,max_instances=?,own_target=?,updated=? WHERE id=?', values + (time.time(), sid))
        else:
            sid = db.execute('INSERT INTO services(name,targets,flag_regex,period,timeout,target_names,archived,max_instances,own_target,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?,?)', values + (time.time(),time.time())).lastrowid
        if archived:
            stopped = [row['id'] for row in db.execute('SELECT id FROM scripts WHERE service_id=?', (sid,))]
            db.execute('UPDATE scripts SET enabled=0 WHERE service_id=?', (sid,))
            for script_id in stopped:
                engine.stop_script(script_id)
    return jsonify(id=sid)


@app.get('/api/v1/scripts')
def scripts():
    result = store.rows('''SELECT s.*,g.name AS service_name,g.period AS group_period,
        g.timeout AS group_timeout,g.flag_regex AS group_regex,g.max_instances AS group_max_instances FROM scripts s
        JOIN services g ON g.id=s.service_id ORDER BY s.service_id,s.id''')
    with engine.lock:
        for row in result:
            add_running_state(row)
            if request.args.get('include_code') == '0':
                row.pop('code')
    return jsonify(result)


@app.get('/api/v1/scripts/<int:sid>')
def script_detail(sid):
    result = store.rows('''SELECT s.*,g.name AS service_name,g.period AS group_period,
        g.timeout AS group_timeout,g.flag_regex AS group_regex,g.max_instances AS group_max_instances FROM scripts s
        JOIN services g ON g.id=s.service_id WHERE s.id=?''', (sid,))
    if not result:
        return jsonify(error='Script not found'), 404
    with engine.lock:
        add_running_state(result[0])
    return jsonify(result[0])


def add_running_state(row):
    row['running'] = row['id'] in engine.active
    row['running_instances'] = engine.instance_counts.get(row['id'], 0)
    started = [start for sid, start in engine.started_batches.values() if sid == row['id']]
    row['running_seconds'] = max(0, time.time() - min(started)) if started else 0
    row['long_running'] = bool(started and row['running_seconds'] > (row['period'] or row['group_period']))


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
              optional_number(data.get('period')),
              optional_number(data.get('timeout'), maximum=300), time.time())
    values += (None if data.get('max_instances') in (None,'') else instances(data['max_instances']),)
    with engine.lock, store.connect() as db:
        if sid:
            if sid in engine.active:
                return jsonify(error='Stop the script and wait for completion before editing'), 409
            if not db.execute('SELECT id FROM scripts WHERE id=?', (sid,)).fetchone():
                return jsonify(error='Script not found'), 404
            db.execute('UPDATE scripts SET service_id=?,name=?,code=?,flag_regex=?,period=?,timeout=?,updated=?,max_instances=? WHERE id=?', values + (sid,))
        else:
            sid = db.execute('''INSERT INTO scripts
                (service_id,name,code,flag_regex,period,timeout,updated,max_instances,created) VALUES (?,?,?,?,?,?,?,?,?)''', values + (time.time(),)).lastrowid
    return jsonify(id=sid, warnings=code_warnings(data['code']))


@app.post('/api/v1/scripts/<int:sid>/<action>')
def action(sid, action):
    if action not in ('start', 'stop'):
        fail('Unknown action')
    with engine.lock, store.connect() as db:
        if not db.execute('SELECT id FROM scripts WHERE id=?', (sid,)).fetchone():
            return jsonify(error='Script not found'), 404
        if action == 'start' and db.execute('SELECT g.archived FROM services g JOIN scripts s ON s.service_id=g.id WHERE s.id=?', (sid,)).fetchone()['archived']:
            fail('Сервис в архиве. Сначала восстанови его в настройках.')
        db.execute('UPDATE scripts SET enabled=?,next_run=? WHERE id=?',
                   (action != 'stop', 0 if action != 'stop' else time.time(), sid))
        if action == 'stop':
            engine.stop_script(sid)
    return jsonify(ok=True)


def page_args():
    return min(200, max(1, int(request.args.get('limit', 50)))), max(0, int(request.args.get('offset', 0)))


def annotate_sources(items):
    groups = {row['id']: row for row in store.rows('SELECT id,name,target_names FROM services')}
    for row in items:
        group = groups.get(row.get('service_id'))
        row['service_name'] = group['name'] if group else ''
        row['team_name'] = row.get('team_name') or (json.loads(group['target_names']).get(row['target'], '') if group else '')
    return items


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
    return jsonify(items=annotate_sources(result), total=count)


@app.get('/api/v1/runs/<int:rid>')
def run_detail(rid):
    rows = store.rows('SELECT * FROM runs WHERE id=?', (rid,))
    if not rows:
        return jsonify(error='Run not found'), 404
    result = rows[0]
    result['flags'] = store.rows('''SELECT d.*,f.status,f.response,f.attempts FROM discoveries d
        JOIN flags f ON f.flag=d.flag WHERE d.run_id=? ORDER BY d.id''', (rid,))
    result['flags'] += store.rows('''SELECT *, 'OWN' AS status, 'Своя цель, жюри не отправляется' AS response,
        0 AS attempts, 1 AS is_own FROM own_findings WHERE run_id=? ORDER BY id''', (rid,))
    annotate_sources(result['flags'])
    return jsonify(annotate_sources([result])[0])


@app.get('/api/v1/own-findings')
def own_findings():
    window = number(request.args.get('window',300), maximum=604800)
    where, args = ['created>=?'], [time.time()-window]
    for key in ('script_id','service_id'):
        if request.args.get(key):
            where.append(key+'=?')
            args.append(int(request.args[key]))
    if request.args.get('flag'):
        where.append('flag=?')
        args.append(request.args['flag'])
    clause = ' WHERE '+' AND '.join(where)
    with store.connect() as db:
        db.execute('BEGIN')
        total = db.execute('SELECT COUNT(*) AS n, COUNT(DISTINCT flag) AS unique_flags FROM own_findings'+clause,args).fetchone()
        items = [dict(row) for row in db.execute('SELECT *,1 AS is_own FROM own_findings'+clause+
                    ' ORDER BY id DESC LIMIT ? OFFSET ?',args+list(page_args()))]
        groups = [dict(row) for row in db.execute('''SELECT service_id,script_id,script_name,target,
            COUNT(*) AS found,COUNT(DISTINCT flag) AS unique_flags,MAX(created) AS last_seen
            FROM own_findings'''+clause+' GROUP BY service_id,script_id,script_name,target ORDER BY last_seen DESC',args)]
    return jsonify(total=total['n'],unique_flags=total['unique_flags'],window=window,
                   items=annotate_sources(items),groups=annotate_sources(groups))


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
    if request.args.get('script_id'):
        where.append('flag IN (SELECT flag FROM discoveries WHERE script_id=? AND duplicate=0)')
        args.append(int(request.args['script_id']))
    clause = ' WHERE ' + ' AND '.join(where) if where else ''
    return jsonify(total=store.rows('SELECT COUNT(*) AS n FROM flags' + clause, args)[0]['n'],
        items=annotate_sources(store.rows('SELECT * FROM flags' + clause + ' ORDER BY created DESC LIMIT ? OFFSET ?', args + list(page_args()))))


@app.get('/api/v1/flag')
def flag_detail():
    flag = request.args['flag']
    return jsonify(discoveries=annotate_sources(store.rows('SELECT * FROM discoveries WHERE flag=? ORDER BY id DESC', (flag,))),
                   attempts=store.rows('SELECT * FROM attempts WHERE flag=? ORDER BY id DESC', (flag,)))


@app.get('/api/v1/stats')
def stats():
    from farm.statistics import snapshot
    result = snapshot(number(request.args.get('window', 300), maximum=604800))
    result['heartbeat'] = engine.heartbeat
    return jsonify(result)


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
    data['runner_concurrency'] = int(number(request.json.get('runner_concurrency', 16), maximum=16))
    enabled = request.json.get('submission_enabled', data['protocol'] != 'disabled')
    if not isinstance(enabled, bool):
        fail('submission_enabled must be a boolean')
    data['submission_enabled'] = enabled
    expire = request.json.get('expire_queued', False)
    if not isinstance(expire, bool):
        fail('expire_queued must be a boolean')
    data['expire_queued'] = expire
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
    targets = json.loads(service['targets'])
    if service['own_target'] and service['own_target'] not in targets:
        targets.append(service['own_target'])
    return jsonify(TEAMS={target: target for target in targets}, OWN_TARGET=service['own_target'],
                   FLAG_FORMAT=service['flag_regex'], FLAG_LIFETIME=config['flag_lifetime'],
                   SUBMIT_PERIOD=config['submit_period'])


@app.post('/api/post_flags')
@app.post('/api/v1/flags')
def receive_flags():
    data = request.get_json()
    if not isinstance(data, list) or len(data) > 10000:
        fail('Expected a list of up to 10000 flags')
    records = []
    for item in data:
        flag = item['flag']
        if not isinstance(flag, str) or not 1 <= len(flag) <= 4096:
            fail('Invalid flag value')
        script_id = int(item['script_id']) if item.get('script_id') else None
        service_id = int(item['service_id']) if item.get('service_id') else None
        script_name = item.get('sploit', 'API')
        target = item.get('target', item.get('team', '*'))
        team_name = item.get('team_name', '')
        if script_id:
            script = store.rows('SELECT name,service_id FROM scripts WHERE id=?', (script_id,))
            if not script:
                fail('Script not found')
            if service_id and service_id != script[0]['service_id']:
                fail('Script belongs to a different service')
            service_id = script[0]['service_id']
            script_name = script[0]['name']
        if service_id and not store.rows('SELECT id FROM services WHERE id=?', (service_id,)):
            fail('Service not found')
        if service_id and not team_name:
            group = store.rows('SELECT target_names FROM services WHERE id=?', (service_id,))[0]
            team_name = json.loads(group['target_names']).get(target, '')
        records.append((flag, name(script_name), name(target), service_id, script_id, name(team_name) if team_name else ''))
    fresh = 0
    own = 0
    with store.connect() as db:
        for flag, script_name, target, service_id, script_id, team_name in records:
            own += bool(store.own_service(db,target))
            fresh += store.ingest([flag], script_name, target, service_id, script_id, connection=db, team_name=team_name)
    return jsonify(found=len(data), fresh=fresh, duplicates=len(data) - fresh - own, own=own)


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
