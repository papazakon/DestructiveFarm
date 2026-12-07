import contextlib
import os
import sqlite3
import time
from pathlib import Path

DATA = Path(os.environ.get('FARM_DATA', './data')).resolve()
DATA.mkdir(parents=True, exist_ok=True)

DEFAULTS = {
    'protocol': 'ructf_tcp', 'submission_enabled': False, 'submit_period': 5, 'submit_limit': 50,
    'flag_lifetime': 300, 'config': {}, 'custom_code': '',
    'runner_concurrency': 16,
    'expire_queued': False,
}


@contextlib.contextmanager
def connect():
    db = sqlite3.connect(DATA / 'farm.sqlite', timeout=30)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    try:
        with db:
            yield db
    finally:
        db.close()


def init():
    with connect() as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript('''
        CREATE TABLE IF NOT EXISTS services (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, targets TEXT NOT NULL,
            flag_regex TEXT NOT NULL, period REAL NOT NULL, timeout REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS scripts (
            id INTEGER PRIMARY KEY, service_id INTEGER NOT NULL REFERENCES services(id),
            name TEXT NOT NULL, code TEXT NOT NULL, flag_regex TEXT,
            period REAL, timeout REAL, enabled INTEGER NOT NULL DEFAULT 0,
            next_run REAL NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY, script_id INTEGER REFERENCES scripts(id),
            service_id INTEGER REFERENCES services(id), script_name TEXT NOT NULL,
            target TEXT NOT NULL, started REAL NOT NULL, finished REAL,
            status TEXT NOT NULL, output TEXT NOT NULL DEFAULT '', exit_code INTEGER,
            found INTEGER NOT NULL DEFAULT 0, fresh INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS flags (
            flag TEXT PRIMARY KEY, script_name TEXT NOT NULL, target TEXT NOT NULL,
            service_id INTEGER REFERENCES services(id), created REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'QUEUED', response TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS discoveries (
            id INTEGER PRIMARY KEY, flag TEXT NOT NULL REFERENCES flags(flag),
            run_id INTEGER REFERENCES runs(id), script_id INTEGER REFERENCES scripts(id),
            service_id INTEGER REFERENCES services(id), script_name TEXT NOT NULL,
            target TEXT NOT NULL, created REAL NOT NULL, duplicate INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS attempts (
            id INTEGER PRIMARY KEY, flag TEXT NOT NULL REFERENCES flags(flag),
            created REAL NOT NULL, status TEXT NOT NULL, response TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY, created REAL NOT NULL, message TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS own_findings (
            id INTEGER PRIMARY KEY, flag TEXT NOT NULL, run_id INTEGER REFERENCES runs(id),
            script_id INTEGER REFERENCES scripts(id), service_id INTEGER REFERENCES services(id),
            script_name TEXT NOT NULL, target TEXT NOT NULL, team_name TEXT NOT NULL DEFAULT 'Наша команда',
            created REAL NOT NULL, duplicate INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS own_time ON own_findings(created);
        CREATE INDEX IF NOT EXISTS own_flag ON own_findings(flag);
        CREATE INDEX IF NOT EXISTS own_run ON own_findings(run_id);
        CREATE INDEX IF NOT EXISTS discovery_time ON discoveries(created);
        CREATE INDEX IF NOT EXISTS discovery_script ON discoveries(script_id,created);
        CREATE INDEX IF NOT EXISTS run_script ON runs(script_id,started);
        CREATE INDEX IF NOT EXISTS run_service ON runs(service_id,started);
        CREATE INDEX IF NOT EXISTS flags_queue ON flags(status,created);
        CREATE INDEX IF NOT EXISTS attempt_flag ON attempts(flag,created);
        CREATE UNIQUE INDEX IF NOT EXISTS first_discovery ON discoveries(flag) WHERE duplicate=0;
        CREATE INDEX IF NOT EXISTS discovery_service ON discoveries(service_id,created);
        ''')
        for table, columns in {
            'runs': {'batch_id': 'TEXT', 'team_name': "TEXT NOT NULL DEFAULT ''", 'is_own':'INTEGER NOT NULL DEFAULT 0'},
            'flags': {'team_name': "TEXT NOT NULL DEFAULT ''"},
            'discoveries': {'team_name': "TEXT NOT NULL DEFAULT ''"},
            'scripts': {'max_instances': 'INTEGER'},
            'services': {'created': 'REAL NOT NULL DEFAULT 0', 'updated': 'REAL NOT NULL DEFAULT 0',
                         'target_names': "TEXT NOT NULL DEFAULT '{}'", 'archived': 'INTEGER NOT NULL DEFAULT 0',
                         'own_target': "TEXT NOT NULL DEFAULT ''",
                         'max_instances': 'INTEGER NOT NULL DEFAULT 2'},
        }.items():
            existing = {row['name'] for row in db.execute('PRAGMA table_info(' + table + ')')}
            for column, definition in columns.items():
                if column not in existing:
                    db.execute('ALTER TABLE ' + table + ' ADD COLUMN ' + column + ' ' + definition)
        db.execute('CREATE INDEX IF NOT EXISTS run_batch ON runs(script_id,batch_id)')
        db.execute('UPDATE services SET created=COALESCE((SELECT MIN(created) FROM scripts WHERE service_id=services.id),?) WHERE created=0', (time.time(),))
        db.execute('UPDATE services SET updated=created WHERE updated=0')
        # A worker may have died between recording a start and completing it.
        db.execute("UPDATE runs SET status='INTERRUPTED',finished=? WHERE finished IS NULL", (time.time(),))


def rows(sql, args=()):
    with connect() as db:
        return [dict(row) for row in db.execute(sql, args)]


def event(message):
    with connect() as db:
        db.execute('INSERT INTO events(created,message) VALUES (?,?)', (time.time(), message[:4000]))


def own_service(db, target):
    return db.execute('SELECT id FROM services WHERE own_target=? AND own_target!=?', (target, '')).fetchone()


def ingest(values, script_name, target, service_id=None, script_id=None, run_id=None, connection=None, team_name='', is_own=False):
    """Deduplication and provenance are committed in the same transaction."""
    fresh = 0
    with (connect() if connection is None else contextlib.nullcontext(connection)) as db:
        own = own_service(db, target)
        if is_own or own:
            for flag in values:
                duplicate = bool(db.execute('SELECT 1 FROM own_findings WHERE flag=? LIMIT 1', (flag,)).fetchone())
                db.execute('''INSERT INTO own_findings
                    (flag,run_id,script_id,service_id,script_name,target,team_name,created,duplicate)
                    VALUES (?,?,?,?,?,?,?,?,?)''',
                    (flag,run_id,script_id,service_id or (own['id'] if own else None),script_name,target,
                     'Наша команда',time.time(),duplicate))
            if run_id:
                db.execute('UPDATE runs SET found=found+?,is_own=1,team_name=? WHERE id=?', (len(values),'Наша команда',run_id))
            return 0
        for flag in values:
            cur = db.execute('INSERT OR IGNORE INTO flags(flag,script_name,target,service_id,created,team_name) VALUES (?,?,?,?,?,?)',
                             (flag, script_name, target, service_id, time.time(), team_name))
            duplicate = cur.rowcount == 0
            fresh += not duplicate
            db.execute('''INSERT INTO discoveries
                (flag,run_id,script_id,service_id,script_name,target,created,duplicate,team_name)
                VALUES (?,?,?,?,?,?,?,?,?)''',
                (flag, run_id, script_id, service_id, script_name, target, time.time(), duplicate, team_name))
        if run_id:
            db.execute('UPDATE runs SET found=found+?,fresh=fresh+? WHERE id=?', (len(values), fresh, run_id))
    return fresh
