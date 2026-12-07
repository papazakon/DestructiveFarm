"""Counter regressions use an isolated SQLite database and no network targets."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sqlite3

from farm import storage
from farm.statistics import snapshot


class StatisticsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.previous = storage.DATA
        storage.DATA = Path(self.directory.name)
        storage.init()
        with storage.connect() as db:
            for sid in (1, 2):
                db.execute('INSERT INTO services(id,name,targets,flag_regex,period,timeout) VALUES(?,?,?,?,?,?)', (sid, 'service', '[]', 'FLAG', 30, 5))
                db.execute('''INSERT INTO scripts
                    (id,service_id,name,code,created,updated) VALUES(?,?,?,?,?,?)''',
                    (sid, sid, 'same_name.py', '', 0, 0))

    def tearDown(self):
        storage.DATA = self.previous
        self.directory.cleanup()

    def seed(self):
        storage.ingest(['FLAG_A'], 'same_name.py', 'local:1', 1, 1)
        storage.ingest(['FLAG_A'], 'same_name.py', 'local:1', 1, 1)
        storage.ingest(['FLAG_A'], 'same_name.py', 'local:2', 2, 2)
        storage.ingest(['FLAG_B'], 'external', 'local:1')
        storage.ingest(['FLAG_B'], 'external', 'local:1')
        storage.ingest(['FLAG_C'], 'external', 'local:1')
        with storage.connect() as db:
            db.execute("UPDATE flags SET status='ACCEPTED',attempts=2 WHERE flag='FLAG_A'")
            db.execute("UPDATE flags SET status='REJECTED',attempts=1 WHERE flag='FLAG_B'")

    def test_empty_database(self):
        result = snapshot(300)
        self.assertEqual(result['lifetime']['accepted'], 0)
        self.assertEqual(result['lifetime']['submitted'], 0)
        self.assertEqual(result['lifetime']['found'], 0)
        self.assertEqual(result['scripts'], [])

    def test_unique_credit_duplicates_and_attempts(self):
        self.seed()
        result = snapshot(300)
        total = result['lifetime']
        for key, expected in {'unique_flags': 3, 'found': 6, 'duplicates': 3,
                              'submitted': 2, 'attempts': 3, 'accepted': 1,
                              'rejected': 1, 'queued': 1, 'skipped': 0}.items():
            self.assertEqual(total[key], expected, key)
        scripts = {row['script_id']: row for row in result['scripts']}
        self.assertEqual(scripts[1]['accepted'], 1)
        self.assertEqual(scripts[1]['duplicates'], 1)
        self.assertEqual(scripts[2]['accepted'], 0)
        self.assertEqual(scripts[2]['found'], 1)
        self.assertEqual(scripts[2]['duplicates'], 1)
        self.assertEqual(result['external'][0]['unique_flags'], 2)
        self.assertEqual(sum(row['accepted'] for row in result['scripts']) +
                         sum(row['accepted'] for row in result['external']), total['accepted'])

    def test_rename_move_window_and_reinitialization(self):
        self.seed()
        before = snapshot(300)
        with storage.connect() as db:
            db.execute("UPDATE scripts SET name='renamed.py',service_id=2 WHERE id=1")
            db.execute('UPDATE discoveries SET created=1')
        storage.init()
        after = snapshot(60)
        for key in ('submitted', 'attempts', 'accepted', 'duplicates', 'unique_flags'):
            self.assertEqual(before['lifetime'][key], after['lifetime'][key])
        self.assertEqual(after['groups'], [])
        self.assertEqual(before['scripts'], after['scripts'])
        self.assertEqual(before['services'], after['services'])

    def test_atomic_external_batch_and_script_attribution(self):
        os.environ['FARM_TOKEN'] = 'test-token'
        from farm.app import app
        client = app.test_client()
        headers = {'X-Token': 'test-token'}
        invalid = client.post('/api/v1/flags', headers=headers, json=[
            {'flag': 'ATOMIC_A'}, {'flag': 'ATOMIC_B', 'service_id': 999}])
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(snapshot(300)['lifetime']['unique_flags'], 0)
        response = client.post('/api/v1/flags', headers=headers, json=[
            {'flag': 'ATTRIBUTED', 'script_id': 1}, {'flag': 'ATTRIBUTED', 'script_id': 1}])
        self.assertEqual(response.get_json()['fresh'], 1)
        self.assertEqual(snapshot(300)['scripts'][0]['script_id'], 1)

    def test_browser_login_cookie_logout_and_password_change(self):
        os.environ.update(FARM_TOKEN='test-token', FARM_USERNAME='owner', FARM_PASSWORD='пароль=with spaces')
        from farm.app import app
        app.secret_key = 'test-session-secret'
        client = app.test_client()
        response = client.get('/')
        self.assertEqual(response.status_code, 303)
        self.assertNotIn('WWW-Authenticate', response.headers)
        self.assertIn(b'autocomplete="username"', client.get('/login').data)
        self.assertEqual(client.post('/login', data={'username':'owner', 'password':'wrong'}).status_code, 401)
        response = client.post('/login', data={'username':'owner','password':'пароль=with spaces','remember':'on'})
        self.assertEqual(response.status_code, 303)
        cookie = response.headers['Set-Cookie']
        for value in ('HttpOnly', 'SameSite=Lax', 'Expires='):
            self.assertIn(value, cookie)
        self.assertEqual(client.get('/api/v1/services').status_code, 200)
        client.post('/logout')
        self.assertEqual(client.get('/api/v1/services').status_code, 401)
        client.post('/login', data={'username':'owner','password':'пароль=with spaces'})
        os.environ['FARM_PASSWORD'] = 'changed'
        self.assertEqual(client.get('/api/v1/services').status_code, 401)

    def test_team_names_validation_and_compact_script_list(self):
        os.environ['FARM_TOKEN'] = 'test-token'
        from farm.app import app
        client = app.test_client()
        headers = {'X-Token': 'test-token'}
        result = client.post('/api/v1/services', headers=headers, json={
            'name':'Named service', 'targets':'Команда А | 127.0.0.1:48764\n127.0.0.1:48766',
            'flag_regex':'DEMO_[a-f0-9]{24}', 'period':30, 'timeout':5})
        self.assertEqual(result.status_code, 200)
        service_id = result.get_json()['id']
        groups = client.get('/api/v1/services', headers=headers).get_json()
        group = next(row for row in groups if row['id'] == service_id)
        self.assertEqual(group['target_names'], {'127.0.0.1:48764':'Команда А'})
        client.post('/api/v1/flags', headers=headers, json=[
            {'flag':'TEAM_TEST','service_id':service_id,'target':'127.0.0.1:48764'}])
        flag = client.get('/api/v1/flags', headers=headers).get_json()['items'][0]
        self.assertEqual(flag['team_name'], 'Команда А')
        self.assertEqual(flag['service_name'], 'Named service')
        self.assertNotIn('code', client.get('/api/v1/scripts?include_code=0', headers=headers).get_json()[0])
        bad = client.post('/api/v1/scripts/validate', headers=headers, json={'code':'def broken('})
        self.assertEqual(bad.status_code, 400)
        self.assertIn('строка', bad.get_json()['error'])

    def test_archive_stops_scripts_and_preserves_history(self):
        os.environ['FARM_TOKEN'] = 'test-token'
        from farm.app import app
        client = app.test_client()
        headers = {'X-Token':'test-token'}
        self.seed()
        before = snapshot(300)['lifetime']
        value = {'name':'archived', 'targets':['127.0.0.1:48764'], 'flag_regex':'FLAG',
                 'period':30, 'timeout':120, 'max_instances':2, 'archived':True}
        response = client.put('/api/v1/services/1', headers=headers, json=value)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(client.post('/api/v1/scripts/1/start', headers=headers).status_code, 400)
        self.assertFalse(storage.rows('SELECT enabled FROM scripts WHERE id=1')[0]['enabled'])
        self.assertEqual(snapshot(300)['lifetime'], before)
        value['archived'] = False
        self.assertEqual(client.put('/api/v1/services/1', headers=headers, json=value).status_code, 200)
        self.assertEqual(client.post('/api/v1/scripts/1/start', headers=headers).status_code, 200)

    def test_script_parallelism_overrides_and_running_state(self):
        os.environ['FARM_TOKEN'] = 'test-token'
        from farm.app import app, engine
        client = app.test_client()
        headers = {'X-Token':'test-token'}
        response = client.put('/api/v1/scripts/1', headers=headers, json={
            'service_id':1, 'name':'get.py', 'code':'import sys\nprint(sys.argv[1])', 'max_instances':3})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(client.get('/api/v1/scripts/1', headers=headers).get_json()['max_instances'], 3)
        import time
        with patch.object(engine, 'active', {1}), patch.object(engine, 'instance_counts', {1:2}), \
             patch.object(engine, 'started_batches', {'batch':(1,time.time()-70)}):
            state = client.get('/api/v1/scripts/1', headers=headers).get_json()
            self.assertEqual(state['running_instances'], 2)
            self.assertTrue(state['long_running'])
            self.assertGreaterEqual(state['running_seconds'], 70)

    def test_own_flags_are_separate_from_jury_queue(self):
        os.environ['FARM_TOKEN'] = 'test-token'
        from farm.app import app
        client = app.test_client()
        headers = {'X-Token':'test-token'}
        with storage.connect() as db:
            db.execute("UPDATE services SET own_target='127.0.0.1:48767' WHERE id=1")
        response = client.post('/api/v1/flags', headers=headers, json=[
            {'flag':'SELF_A','script_id':1,'target':'127.0.0.1:48767'},
            {'flag':'SELF_A','target':'127.0.0.1:48767'},
            {'flag':'OPPONENT','script_id':1,'target':'127.0.0.1:48764'}])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'found':3,'fresh':1,'duplicates':0,'own':2})
        self.assertEqual([row['flag'] for row in storage.rows('SELECT flag FROM flags')], ['OPPONENT'])
        self.assertEqual(storage.rows('SELECT * FROM attempts'), [])
        result = client.get('/api/v1/own-findings?window=300&service_id=1', headers=headers).get_json()
        self.assertEqual((result['total'], result['unique_flags']), (2,1))
        self.assertEqual(result['items'][0]['team_name'], 'Наша команда')
        self.assertEqual(snapshot(300)['own_services'][0]['unique_flags'], 1)
        self.assertEqual(snapshot(300)['lifetime']['found'], 1)
        # Same text found on an opponent remains an independent eligible discovery.
        self.assertEqual(storage.ingest(['SELF_A'],'get.py','opponent:80',1,1), 1)
        with storage.connect() as db:
            db.execute('UPDATE own_findings SET created=1')
        self.assertEqual(client.get('/api/v1/own-findings?window=300', headers=headers).get_json()['total'], 0)
        self.assertEqual(snapshot(300)['own_services'], [])

    def test_own_run_details_and_snapshot_survive_target_change(self):
        os.environ['FARM_TOKEN'] = 'test-token'
        from farm.app import app
        client = app.test_client()
        headers = {'X-Token':'test-token'}
        with storage.connect() as db:
            run = db.execute("INSERT INTO runs(script_id,service_id,script_name,target,started,status) VALUES(1,1,'get.py','own:80',1,'OK')").lastrowid
        storage.ingest(['SELF_A','SELF_B'],'get.py','own:80',1,1,run,is_own=True)
        detail = client.get('/api/v1/runs/'+str(run), headers=headers).get_json()
        self.assertEqual(detail['found'], 2)
        self.assertEqual(detail['is_own'], 1)
        self.assertTrue(all(row['status']=='OWN' and row['attempts']==0 for row in detail['flags']))
        self.assertEqual(storage.rows('SELECT * FROM flags'), [])
        last = snapshot(300)['last_runs'][0]
        self.assertEqual((last['found'],last['own_found']),(0,2))
        storage.init()
        self.assertEqual(len(storage.rows('SELECT * FROM own_findings')),2)
        self.assertEqual(storage.rows('SELECT * FROM flags'), [])

    def test_own_target_validation_and_preservation(self):
        os.environ['FARM_TOKEN'] = 'test-token'
        from farm.app import app
        client = app.test_client()
        headers = {'X-Token':'test-token'}
        value = {'name':'test', 'targets':['opponent:80'], 'own_target':'[::1]:8080', 'flag_regex':'FLAG'}
        self.assertEqual(client.put('/api/v1/services/1',headers=headers,json=value).status_code,200)
        value.pop('own_target')
        self.assertEqual(client.put('/api/v1/services/1',headers=headers,json=value).status_code,200)
        self.assertEqual(storage.rows('SELECT own_target FROM services WHERE id=1')[0]['own_target'],'[::1]:8080')
        for invalid in ('no-port','host:0','host:70000',None,'host :80'):
            value['own_target']=invalid
            self.assertEqual(client.put('/api/v1/services/1',headers=headers,json=value).status_code,400,invalid)
        value['own_target']=''
        value['max_instances']=1.5
        self.assertEqual(client.put('/api/v1/services/1',headers=headers,json=value).status_code,400)
        for field in ('period','timeout','max_instances'):
            value = {'service_id':1,'name':'get.py','code':'import sys\nprint(sys.argv[1])',field:0}
            self.assertEqual(client.put('/api/v1/scripts/1',headers=headers,json=value).status_code,400)

    def test_scheduler_claim_reads_current_config_and_limits(self):
        from farm.engine import Engine
        engine = Engine()
        with storage.connect() as db:
            db.execute("UPDATE services SET own_target='own:80',max_instances=2 WHERE id=1")
            db.execute('UPDATE scripts SET enabled=1,next_run=0 WHERE id=1')
        first = engine.claim_script(1)
        self.assertEqual(first['own_target'], 'own:80')
        self.assertEqual(engine.instance_counts[1],1)
        self.assertIsNone(engine.claim_script(1))
        with storage.connect() as db:
            db.execute('UPDATE scripts SET next_run=0 WHERE id=1')
        self.assertIsNotNone(engine.claim_script(1))
        self.assertEqual(engine.instance_counts[1],2)
        with storage.connect() as db:
            db.execute('UPDATE scripts SET next_run=0 WHERE id=1')
        self.assertIsNone(engine.claim_script(1))
        engine.stop_script(1)
        self.assertTrue(engine.canceled(first))
        with storage.connect() as db:
            db.execute('UPDATE services SET archived=1 WHERE id=1')
        self.assertIsNone(engine.claim_script(1))

    def test_invalid_inputs_and_database_failure_are_controlled(self):
        os.environ['FARM_TOKEN'] = 'test-token'
        from farm.app import app
        client = app.test_client()
        headers = {'X-Token':'test-token'}
        for targets in ([None], [{'address':None}], [{'address':'local:5','team':None}], ['no-port']):
            response = client.post('/api/v1/services', headers=headers, json={
                'name':'bad', 'targets':targets, 'flag_regex':'FLAG', 'period':30,'timeout':5})
            self.assertEqual(response.status_code, 400, targets)
        for window in ('nan', 'inf', '-1', '0', '604801'):
            self.assertEqual(client.get('/api/v1/stats?window='+window, headers=headers).status_code, 400)
        with patch.object(storage, 'rows', side_effect=sqlite3.OperationalError('database or disk is full')):
            with self.assertLogs(app.logger, level='ERROR'):
                self.assertEqual(client.get('/api/v1/services', headers=headers).status_code, 503)


if __name__ == '__main__':
    unittest.main()
