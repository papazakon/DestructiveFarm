"""Verify own-target exclusion on the existing harmless demo GET script."""
import os
import time

import requests

base = os.environ['FARM_URL'].rstrip('/')
session = requests.Session()
session.headers['X-Token'] = os.environ['FARM_TOKEN']


def api(path, method='GET', value=None):
    response = session.request(method,base+'/api/v1/'+path,json=value,timeout=15)
    response.raise_for_status()
    return response.json()


service = next(row for row in api('services') if row['id']==1)
api('scripts/1/stop','POST')
deadline = time.monotonic()+10
while api('scripts/1')['running']:
    assert time.monotonic()<deadline
    time.sleep(.2)
service['own_target']='127.0.0.1:48767'
api('services/1','PUT',service)
before = max((row['id'] for row in api('runs?script_id=1&limit=1')['items']),default=0)
api('scripts/1/start','POST')
deadline = time.monotonic()+45
while time.monotonic()<deadline:
    rows = api('runs?script_id=1&limit=20')['items']
    own = next((row for row in rows if row['id']>before and row['is_own'] and row['finished']),None)
    if own:
        assert own['status']=='OK' and own['found']==3
        detail = api('runs/'+str(own['id']))
        assert detail['team_name']=='Наша команда'
        assert all(flag['status']=='OWN' and flag['attempts']==0 for flag in detail['flags'])
        for flag in detail['flags']:
            assert api('flags?target=127.0.0.1%3A48767')['total']==0
            assert api('flag?flag='+flag['flag'])['attempts']==[]
        findings = api('own-findings?service_id=1&script_id=1&window=300')
        assert findings['total']>=3 and findings['unique_flags']>=3
        assert findings['groups'][0]['script_name']==detail['script_name']
        assert next(row for row in api('stats')['own_services'] if row['service_id']==1)['found']>=3
        assert api('own-findings?service_id=999')['total']==0
        print('PASS own GET target, red history metadata, separate findings, no queue or jury attempts',flush=True)
        break
    time.sleep(.25)
else:
    raise AssertionError('Own GET did not complete')
