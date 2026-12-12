"""Read-only teaching evidence, bound to the batch that produced the result."""
import json

from contracts.mail_import import is_import as is_mail_import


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


def source_evidence(record, omitted):
    """Only context passages include text. Own-file quotes already live on the card."""
    hints = record['upstream_hints']
    context = hints.get('course_context')
    refs = []
    for ref in hints['references']:
        if ref['kind'] == 'course_context':
            refs.append(ref)
        elif ref['kind'] in ('attachment', 'content_image'):
            refs.append({key: ref[key] for key in ('ref_id', 'kind', 'label', 'read_state')})
    refs.extend(omitted.get(record['input_id'], []))
    if refs or (context and context['omitted_documents']):
        return dict(course_context=context, references=refs)
    return None


def task_entries(db, uid, task):
    history = [item for item in task.get('recognitionHistory') or []
               if isinstance(item, dict) and isinstance(item.get('storageId'), str)]
    if not history:
        return []
    # The workspace controls order, never ownership. Keep archived evidence
    # accessible. One query regardless of the number of task updates.
    ids = list(dict.fromkeys(item['storageId'] for item in history))
    rows = db.execute('''SELECT c.id,c.candidate,b.request,o.omitted
        FROM recognition_candidates c JOIN recognition_batches b USING(user_id,request_id)
        LEFT JOIN recognition_attachment_omissions o USING(user_id,request_id)
        WHERE c.user_id=? AND c.id IN (SELECT value FROM json_each(?))''', (uid, json.dumps(ids)))
    entries = {}
    for row in rows:
        item = json.loads(row['candidate'])
        request = json.loads(row['request'])
        native = request.get('contract_version') == '0.4'
        if native:
            import teaching
            request = teaching.request_view(request)
        record = next((r for r in request.get('records', []) if r.get('input_id') == item.get('input_id')), {})
        original = request.get('mail_original', record.get('text', '')) if is_mail_import(record) else record.get('text', '')
        entry = dict(quotes=item.get('evidence', []), basis=(item.get('deadline') or {}).get('basis'),
                     sources=item.get('sources', []), original=original,
                     sourceUrl=record.get('source_url'), sourceLabel=record.get('source_label'),
                     platform=record.get('platform'))
        if native and record:
            entry['input_id'] = record['input_id']
            source = source_evidence(record, json.loads(row['omitted'] or '{}'))
            if source:
                entry['sourceEvidence'] = source
        entries[row['id']] = entry
    return [dict(entries[item['storageId']], action=item.get('action'))
            for item in history if item['storageId'] in entries]
