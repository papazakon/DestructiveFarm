"""Opt-in end-to-end checks against a running farm and examples/mock_services.py.

FARM_URL and FARM_TOKEN are required. Creates test records, keeps their history,
and stops all scripts it creates before exiting.
"""
import os
import time
from pathlib import Path
import requests

BASE = os.environ['FARM_URL'].rstrip('/')
session = requests.Session()
session.headers['X-Token'] = os.environ['FARM_TOKEN']
created_scripts = []


def api(path, method='GET', data=None):
    response = session.request(method, BASE + '/api/v1/' + path, json=data, timeout=30)
    response.raise_for_status()
    return response.json()


def wait_for(check, seconds=30):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = check()
        if value:
            return value
        time.sleep(.5)
    raise AssertionError('Condition timed out')


def script(service, name, code, **kwargs):
    sid = api('scripts', 'POST', dict(service_id=service, name=name, code=code, **kwargs))['id']
    created_scripts.append(sid)
    return sid


def main():
    assert requests.get(BASE + '/api/v1/services', timeout=10).status_code == 401
    assert session.get(BASE + '/static/app.css', timeout=10).status_code == 200
    assert session.get(BASE + '/static/app.js', timeout=10).status_code == 200
    service = api('services', 'POST', dict(name='Demo HTTP', targets=['127.0.0.1:48764','127.0.0.1:48766'],
                  flag_regex='(DEMO_[a-f0-9]{24})', period=4, timeout=3))['id']
    source = (Path(__file__).parent.parent / 'examples/demo_script.py').read_text()
    sid = script(service, 'demo_get.py', source)
    protocol = '''import requests
def submit_flags(flags, config):
    response = requests.post(config['url'], json=[f.flag for f in flags], headers=config.get('headers', {}), timeout=3)
    response.raise_for_status()
    for row in response.json():
        yield SubmitResult(row['flag'], FlagStatus[row['status']], row['message'])
'''
    config = dict(protocol='custom', config={'url':'http://127.0.0.1:48765/submit','headers':{'retry':'1'}},
                  custom_code=protocol, submit_period=1, submit_limit=50, flag_lifetime=300)
    api('settings', 'PUT', config)
    api(f'scripts/{sid}/start','POST')
    wait_for(lambda: any(row['found'] == 3 for row in api(f'runs?script_id={sid}')['items']))
    wait_for(lambda: any(row['attempts'] and row['status']=='QUEUED' for row in api('flags?service_id='+str(service))['items']))
    config['config'].pop('headers')
    api('settings','PUT',config)
    wait_for(lambda: any(row['status']=='ACCEPTED' for row in api('flags?service_id='+str(service))['items']))
    wait_for(lambda: any(row['found'] > row['fresh'] for row in api(f'runs?script_id={sid}')['items']))
    api(f'scripts/{sid}/stop','POST')
    detail = api('flag?flag=' + 'DEMO_' + '0'*24)
    assert len(detail['discoveries']) >= 2
    assert any(row['status']=='REJECTED' and 'invalid' in row['response'] for row in detail['attempts'])
    print('PASS GET collection, capture-group regex, source history, local duplicates, jury retry and verdicts')
    for label, code, expected, override in [
        ('timeout.py','import time\ntime.sleep(30)','TIMEOUT', {'timeout':1}),
        ('crash.py','raise RuntimeError("intentional demo failure")','ERROR', {}),
        ('flood.py','print("x" * 200000)','OUTPUT_LIMIT', {}),
    ]:
        test = script(service,label,code,**override)
        api(f'scripts/{test}/start','POST')
        wait_for(lambda: any(row['status']==expected for row in api(f'runs?script_id={test}')['items']))
        api(f'scripts/{test}/stop','POST')
        print('PASS',expected)
    stop = script(service,'stop.py','import time\ntime.sleep(30)',timeout=20)
    api(f'scripts/{stop}/start','POST')
    wait_for(lambda: any(row['status']=='RUNNING' for row in api(f'runs?script_id={stop}')['items']))
    api(f'scripts/{stop}/stop','POST')
    wait_for(lambda: all(row['status']!='RUNNING' for row in api(f'runs?script_id={stop}')['items']))
    print('PASS stopping active processes')
    upload = session.post(BASE+'/api/v1/scripts', data={'service_id':service,'name':'file_upload.py'},
                          files={'file':('example.py',source.encode())},timeout=10)
    upload.raise_for_status()
    created_scripts.append(upload.json()['id'])
    assert session.get(BASE+'/api/get_config?service_id='+str(service),timeout=10).json()['FLAG_FORMAT'].startswith('(')
    result = api('flags','POST',[{'flag':'MANUAL_DEMO_' + str(time.time_ns()),'sploit':'external','team':'local'}]*2)
    assert result['fresh']==1 and result['duplicates']==1
    assert api('runs?only_flags=1')['items']
    assert session.get(BASE+'/api/v1/backup',timeout=10).content.startswith(b'SQLite format 3')
    assert session.post(BASE+'/api/v1/scripts',headers={'Origin':'https://example.invalid'},json={},timeout=10).status_code==403
    assert session.post(BASE+'/api/v1/services',json={'name':'bad','targets':['x:5'],'flag_regex':'[','period':2,'timeout':2},timeout=10).status_code==400
    print('PASS upload, external API, service config, history filter, backup, auth and input validation')


if __name__ == '__main__':
    try:
        main()
    finally:
        for sid in created_scripts:
            api(f'scripts/{sid}/stop','POST')
