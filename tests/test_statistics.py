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
