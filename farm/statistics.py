"""Consistent counters derived from durable flag ownership and discovery history."""
import time

from farm import storage

FLAG_COUNTERS = '''COUNT(*) AS unique_flags,
    COALESCE(SUM(f.attempts>0),0) AS submitted,
    COALESCE(SUM(f.attempts),0) AS attempts,
    COALESCE(SUM(f.status='ACCEPTED'),0) AS accepted,
    COALESCE(SUM(f.status='REJECTED'),0) AS rejected,
    COALESCE(SUM(f.status='QUEUED'),0) AS queued,
    COALESCE(SUM(f.status='SKIPPED'),0) AS skipped'''


def snapshot(window):
    now = time.time()
    with storage.connect() as db:
        # All numbers in this response describe the same database snapshot.
        db.execute('BEGIN')
        lifetime = dict(db.execute('SELECT ' + FLAG_COUNTERS + ' FROM flags f').fetchone())
        lifetime.update(dict(db.execute('''SELECT COUNT(*) AS found,
            COALESCE(SUM(duplicate),0) AS duplicates,MIN(created) AS since FROM discoveries''').fetchone()))
        lifetime['fresh'] = lifetime['unique_flags']
        result = {'lifetime': lifetime, 'window': window, 'generated_at': now}
        origins = ''' FROM flags f LEFT JOIN discoveries origin
            ON origin.flag=f.flag AND origin.duplicate=0'''
        for field, key in (('script_id', 'scripts'), ('service_id', 'services')):
            owned = {row[field]: dict(row) for row in db.execute(
                'SELECT origin.' + field + ',' + FLAG_COUNTERS + origins +
                ' WHERE origin.' + field + ' IS NOT NULL GROUP BY origin.' + field)}
            discoveries = db.execute('SELECT ' + field + ''',COUNT(*) AS found,
                SUM(duplicate) AS duplicates FROM discoveries WHERE ''' + field +
                ' IS NOT NULL GROUP BY ' + field)
            for row in discoveries:
                counters = owned.setdefault(row[field], dict.fromkeys(
                    ('unique_flags', 'submitted', 'attempts', 'accepted', 'rejected', 'queued', 'skipped'), 0))
                counters.update(dict(row))
                counters['fresh'] = counters['unique_flags']
            result[key] = list(owned.values())
        result['external'] = [dict(row) for row in db.execute(
            'SELECT f.script_name,' + FLAG_COUNTERS + origins +
            ' WHERE origin.script_id IS NULL GROUP BY f.script_name ORDER BY accepted DESC,f.script_name')]
        # Keep the original rolling API fields for existing clients.
        result['groups'] = [dict(row) for row in db.execute('''SELECT d.script_id,d.service_id,
            COUNT(*) AS found,SUM(1-d.duplicate) AS fresh,SUM(d.duplicate) AS duplicates,
            SUM(CASE WHEN f.status='ACCEPTED' THEN 1 ELSE 0 END) AS accepted
            FROM discoveries d JOIN flags f ON d.flag=f.flag WHERE d.created>=?
            GROUP BY d.script_id,d.service_id''', (now-window,))]
        result['queue'] = [dict(row) for row in db.execute('SELECT status,COUNT(*) AS count FROM flags GROUP BY status')]
        result['last_runs'] = [dict(row) for row in db.execute('''
            WITH latest AS (SELECT r.* FROM runs r JOIN
                (SELECT script_id,MAX(id) AS id FROM runs GROUP BY script_id) chosen ON chosen.id=r.id)
            SELECT r.script_id,COALESCE(MAX(CASE WHEN r.status IN ('ERROR','TIMEOUT','REGEX_ERROR','OUTPUT_LIMIT') THEN r.id END),MAX(r.id)) AS id,
                MIN(r.started) AS started,MAX(r.finished) AS finished,
                SUM(CASE WHEN r.is_own=0 THEN r.found ELSE 0 END) AS found,
                SUM(CASE WHEN r.is_own=1 THEN r.found ELSE 0 END) AS own_found,
                SUM(r.fresh) AS fresh,COUNT(*) AS targets,
                SUM(r.finished IS NULL) AS running,
                GROUP_CONCAT(DISTINCT r.status) AS statuses
            FROM latest chosen JOIN runs r ON r.script_id=chosen.script_id AND
                ((chosen.batch_id IS NOT NULL AND r.batch_id=chosen.batch_id) OR
                 (chosen.batch_id IS NULL AND r.id=chosen.id)) GROUP BY r.script_id''')]
        result['events'] = [dict(row) for row in db.execute('SELECT * FROM events ORDER BY id DESC LIMIT 10')]
        result['own_services'] = [dict(row) for row in db.execute('''SELECT service_id,COUNT(*) AS found,
            COUNT(DISTINCT flag) AS unique_flags,MAX(created) AS last_seen FROM own_findings
            WHERE created>=? GROUP BY service_id''', (now-window,))]
        result['own_scripts'] = [dict(row) for row in db.execute('''SELECT script_id,COUNT(*) AS found,
            COUNT(DISTINCT flag) AS unique_flags,MAX(created) AS last_seen FROM own_findings
            WHERE created>=? GROUP BY script_id''', (now-window,))]
        return result
