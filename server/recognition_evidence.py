"""Read-only teaching evidence, bound to the batch that produced the result."""
import json


def omissions(captured, executed, read_states=None):
    """Legacy snapshots prove exclusion, but not the final reader status."""
    originals = {(entry['record']['input_id'], entry['record']['snapshot_id']): entry['record']
                 for entry in captured['records']}
    result = {}
    for entry in executed['records']:
        record = entry['record']
        source = originals.get((record['input_id'], record['snapshot_id']))
        if not source:
            continue
        included = {ref['ref_id'] for ref in record['references'] if ref['kind'] != 'course_context'}
        for ref in source['references']:
            if ref['kind'] not in ('attachment', 'content_image') or ref['ref_id'] in included:
                continue
            item = dict(ref_id=ref['ref_id'], kind=ref['kind'], label=ref['label'], excluded=True)
            if read_states is not None:
                # Without retained bytes only the captured reading was available.
                item['read_state'] = read_states.get(ref['ref_id'], ref['read_state'])
            result.setdefault(record['input_id'], []).append(item)
    return result


def initialize(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recognition_attachment_omissions'").fetchone():
        return
    # Upgrade once, before a later sync can supersede the last original snapshot.
    # Never infer a link by title/input_id alone, or copy file contents into history.
    db.execute('SAVEPOINT evidence_upgrade')
    try:
        db.execute('''CREATE TABLE IF NOT EXISTS recognition_attachment_omissions(
            user_id TEXT NOT NULL, request_id TEXT NOT NULL, omitted TEXT NOT NULL,
            PRIMARY KEY(user_id, request_id))''')
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='teaching_sources'").fetchone():
            for uid, rid, raw, saved in db.execute('''SELECT s.user_id,s.request_id,s.request,b.request
                    FROM teaching_sources s JOIN recognition_batches b USING(user_id,request_id)'''):
                request = json.loads(saved)
                if request.get('contract_version') != '0.4':
                    continue
                missing = omissions(json.loads(raw), request)
                if missing:
                    db.execute('INSERT OR IGNORE INTO recognition_attachment_omissions VALUES(?,?,?)',
                               (uid, rid, json.dumps(missing)))
    except Exception:
        db.execute('ROLLBACK TO evidence_upgrade')
        raise
    finally:
        db.execute('RELEASE evidence_upgrade')


def save(db, uid, captured, executed, attachments):
    """Replace a failed attempt's omissions atomically with the new result."""
    rid = executed['request_id']
    missing = omissions(captured, executed, attachments.get('read_states', {}))
    if missing:
        db.execute('INSERT OR REPLACE INTO recognition_attachment_omissions VALUES(?,?,?)',
                   (uid, rid, json.dumps(missing)))
    else:
        db.execute('DELETE FROM recognition_attachment_omissions WHERE user_id=? AND request_id=?', (uid, rid))
