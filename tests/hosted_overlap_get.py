"""Harmless GET-only overlap check. Leaves one stopped, reusable service.

Run only against the demo installation with examples/mock_services.py running.
FARM_URL and FARM_TOKEN are required. Delay defaults to a real 70-second GET.
"""
import argparse
import os
import time

import requests

parser = argparse.ArgumentParser()
parser.add_argument('--delay', type=int, default=70)
parser.add_argument('--period', type=int, default=30)
args = parser.parse_args()
assert 1 <= args.period < args.delay <= 90
base = os.environ['FARM_URL'].rstrip('/')
session = requests.Session()
session.headers['X-Token'] = os.environ['FARM_TOKEN']


def api(path, method='GET', value=None):
    response = session.request(method, base+'/api/v1/'+path,json=value,timeout=15)
    response.raise_for_status()
    return response.json()


service = next((row for row in api('services') if row['name']=='GET · долгий ответ'),None)
value = dict(name='GET · долгий ответ',targets=['Тестовая команда | 127.0.0.1:48764'],
             flag_regex='DEMO_[a-f0-9]{24}',period=args.period,timeout=args.delay+20,
             max_instances=2,archived=False)
service_id = api('services'+('/'+str(service['id']) if service else ''),
                 'PUT' if service else 'POST',value)['id']
script = next((row for row in api('scripts') if row['service_id']==service_id and row['name']=='slow_get.py'),None)
if script:
    api(f"scripts/{script['id']}/stop",'POST')
    deadline = time.monotonic()+10
    while api(f"scripts/{script['id']}")['running']:
        assert time.monotonic()<deadline
        time.sleep(.2)
source = '''import sys
import urllib.request
with urllib.request.urlopen("http://%s:%s/flag?delay=DELAY" % (sys.argv[1], sys.argv[2]), timeout=NETWORK_TIMEOUT) as response:
    print(response.read().decode(), flush=True)
'''.replace('DELAY',str(args.delay)).replace('NETWORK_TIMEOUT',str(args.delay+10))
script_id = api('scripts'+('/'+str(script['id']) if script else ''),
                'PUT' if script else 'POST',dict(service_id=service_id,name='slow_get.py',code=source))['id']
started = time.time()
before = max((row['id'] for row in api(f'runs?script_id={script_id}&limit=1')['items']),default=0)
api(f'scripts/{script_id}/start','POST')
overlap = warned = False
previous = None
try:
    deadline = time.monotonic()+args.delay+args.period+25
    while time.monotonic()<deadline:
        state = api(f'scripts/{script_id}')
        assert state['running_instances']<=2
        overlap |= state['running_instances']==2
        warned |= state['long_running']
        status = (state['running_instances'],state['long_running'])
        if status != previous:
            print('STATE',round(time.time()-started,1),status,flush=True)
            previous = status
        runs = [row for row in api(f'runs?script_id={script_id}&limit=100')['items'] if row['id']>before]
        completed = [row for row in runs if row['status']=='OK']
        if len(completed)>=2:
            assert overlap and warned
            assert all(row['found']==3 and row['finished']-row['started']>=args.delay-.5 for row in completed)
            ordered = sorted(runs,key=lambda row:row['started'])
            assert ordered[1]['started']<ordered[0]['finished']
            assert abs(ordered[1]['started']-ordered[0]['started']-args.period)<2
            print('PASS GET overlap, max=2, slow warning, two completed batches, multiple flags',
                  'service='+str(service_id),'script='+str(script_id),flush=True)
            break
        time.sleep(.5)
    else:
        raise AssertionError('Overlap check timed out')
finally:
    api(f'scripts/{script_id}/stop','POST')
    deadline = time.monotonic()+10
    while api(f'scripts/{script_id}')['running']:
        assert time.monotonic()<deadline,'Stop did not finish'
        time.sleep(.2)
    print('PASS all overlapping processes stopped',flush=True)
