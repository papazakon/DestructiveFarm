"""GET-only integration checks using the separate loopback demo services."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import requests

BASE = os.environ['FARM_URL'].rstrip('/')
session = requests.Session()
session.headers['X-Token'] = os.environ['FARM_TOKEN']
created = []
SOURCE = '''import sys
import urllib.request
with urllib.request.urlopen("http://%s:%s/flag?delay=1" % (sys.argv[1], sys.argv[2]), timeout=4) as response:
    print(response.read().decode(), flush=True)
'''


def api(path, method='GET', value=None):
    response = session.request(method, BASE + '/api/v1/' + path, json=value, timeout=30)
    response.raise_for_status()
    return response.json()


def wait(check):
    end = time.time() + 25
    while time.time() < end:
        value = check()
        if value:
            return value
        time.sleep(.2)
    raise AssertionError('Condition timed out')


def group(name, targets):
    return api('services', 'POST', dict(name=name, targets=targets,
        flag_regex='(DEMO_)([a-f0-9]{24})', period=60, timeout=5))['id']


def get_script(service, label):
    script = api('scripts', 'POST', dict(service_id=service, name=label, code=SOURCE))['id']
    created.append(script)
    api(f'scripts/{script}/start', 'POST')
    return script


def completed(script, count):
    rows = api(f'runs?script_id={script}')['items']
    return rows if len(rows) >= count and all(row['finished'] for row in rows) else None


def main():
    assert api('capabilities')['runner'] == 'asyncio'
    browser = requests.Session()
    response = browser.get(BASE+'/', allow_redirects=False, timeout=10)
    assert response.status_code == 303 and 'WWW-Authenticate' not in response.headers
    response = browser.post(BASE+'/login', data={'username':os.environ['FARM_USERNAME'],
        'password':os.environ['FARM_PASSWORD'], 'remember':'on'}, allow_redirects=False, timeout=10)
    assert response.status_code == 303
    assert browser.get(BASE+'/api/v1/services', timeout=10).status_code == 200
    browser.post(BASE+'/logout', timeout=10)
    assert browser.get(BASE+'/api/v1/services', timeout=10).status_code == 401
    print('PASS form login, persistent cookie and logout')
    service = group('GET · несколько флагов', [
        {'address':'127.0.0.1:48764','team':'Команда А'},
        {'address':'127.0.0.1:48766','team':'Команда Б'}])
    script = get_script(service, 'get_multiple.py')
    rows = wait(lambda:completed(script, 2))
    api(f'scripts/{script}/stop', 'POST')
    assert {row['team_name'] for row in rows} == {'Команда А','Команда Б'}
    assert all(row['status']=='OK' and row['found']==3 for row in rows)
    assert max(row['started'] for row in rows)-min(row['started'] for row in rows) < .8
    snapshot = api('stats')
    last = next(row for row in snapshot['last_runs'] if row['script_id']==script)
    assert last['targets']==2 and last['found']==6
    counters = next(row for row in snapshot['scripts'] if row['script_id']==script)
    assert counters['found']==6
    assert counters['fresh']+counters['duplicates']==6
    assert sum(row['accepted'] for row in snapshot['scripts'])+sum(row['accepted'] for row in snapshot['external'])==snapshot['lifetime']['accepted']
    print('PASS parallel GET, multiple flags, full regex matches, team labels and batch counters')
    bad_group = group('GET · ошибка HTTP', ['Тестовая команда | 127.0.0.1:48765'])
    bad = get_script(bad_group, 'get_http_error.py')
    rows = wait(lambda:completed(bad, 1))
    api(f'scripts/{bad}/stop', 'POST')
    assert rows[0]['status']=='ERROR'
    assert 'HTTPError' in api('runs/'+str(rows[0]['id']))['output']
    mixed_group = group('GET · частичный результат', ['Команда А | 127.0.0.1:48764','Ошибка HTTP | 127.0.0.1:48765'])
    mixed = get_script(mixed_group, 'get_partial.py')
    rows = wait(lambda:completed(mixed, 2))
    api(f'scripts/{mixed}/stop', 'POST')
    assert {row['status'] for row in rows}=={'OK','ERROR'}
    latest = next(row for row in api('stats')['last_runs'] if row['script_id']==mixed)
    assert api('runs/'+str(latest['id']))['status']=='ERROR'
    print('PASS failed HTTP GET traceback and partial multi-target result')
    response = session.post(BASE+'/api/v1/scripts/validate', json={'code':'def broken('}, timeout=10)
    assert response.status_code==400 and 'строка' in response.json()['error']
    assert api('scripts/validate','POST',{'code':'import sys\nprint(sys.argv[3])'})['warnings']
    detail = api('runs/'+str(api(f'runs?script_id={script}')['items'][0]['id']))
    flag = detail['flags'][0]['flag']
    result = api('flags','POST',[{'flag':flag,'script_id':script}]*3)
    assert result['duplicates']==3 and result['fresh']==0
    before = next(row for row in api('stats')['scripts'] if row['script_id']==script)
    response = session.post(BASE+'/api/v1/flags', json=[{'flag':flag,'script_id':script},
        {'flag':flag,'service_id':999999}], timeout=10)
    assert response.status_code==400
    after = next(row for row in api('stats')['scripts'] if row['script_id']==script)
    assert after==before
    print('PASS format diagnostics, duplicate counters and atomic rejection of bad batches')
    command = [sys.executable,str(Path(__file__).parent.parent/'tools/farmctl.py')]
    result = subprocess.run(command+['get','scripts/'+str(script)], capture_output=True, check=True, text=True, encoding='utf-8')
    assert json.loads(result.stdout)['code']==SOURCE
    print('PASS agent CLI reads saved script through the real API')
    print(json.dumps({'script_ids':created,'counters':before}, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    finally:
        for script in created:
            api(f'scripts/{script}/stop', 'POST')
