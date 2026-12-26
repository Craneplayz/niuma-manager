"""Durable teaching sync; crawler/model work never holds a SQLite write lock."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import secrets
import sqlite3
import threading
import time
from copy import deepcopy

from contracts import source_sync as contract
from server.model_queue import cancel_if, ModelQueue
from server import operations
from server import recognition_diagnostics as diagnostics
import recognition
import source_sync
import teaching
import usage

CONCURRENCY = 4
RUN_LIMIT = 4
QUEUE_LIMIT = 20
QUEUE_SECONDS = 180
QUIET_RECEIPT_SECONDS = 24 * 60 * 60
_slots = ModelQueue(limit=RUN_LIMIT, pending=QUEUE_LIMIT, wait=QUEUE_SECONDS, name='sync_queue')
_lock = threading.Lock()
_workers = {}
_RUN_SNAPSHOT = '''r.snapshot, CASE WHEN r.state IN ('queued','crawling','recognizing') THEN
    (SELECT json_group_array(json_array(p.updates,p.updated_at,json(p.item)))
     FROM source_sync_record_progress p WHERE p.run_id=r.run_id AND p.updates>0)
    ELSE '[]' END AS progress'''


def stamp():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def connection(path):
    db = sqlite3.connect(path, timeout=20, factory=operations.TimedConnection)
    db.row_factory = sqlite3.Row
    try:
        with db: yield db
    finally: db.close()


def initialize(db, recover=True):
    db.execute('''CREATE TABLE IF NOT EXISTS source_sync_runs(
        user_id TEXT NOT NULL, run_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL,
        credential TEXT NOT NULL, state TEXT NOT NULL, snapshot TEXT NOT NULL,
        UNIQUE(user_id,operation_id))''')
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS source_sync_one_active
        ON source_sync_runs(user_id) WHERE state IN ('queued','crawling','recognizing')""")
    db.execute('''CREATE TABLE IF NOT EXISTS source_sync_record_progress(
        run_id TEXT NOT NULL, request_id TEXT NOT NULL, item TEXT NOT NULL,
        updates INTEGER NOT NULL, updated_at TEXT,
        PRIMARY KEY(run_id,request_id))''')
    db.execute('''CREATE TRIGGER IF NOT EXISTS source_sync_remove_record_progress
        AFTER DELETE ON source_sync_runs
        BEGIN DELETE FROM source_sync_record_progress WHERE run_id=OLD.run_id; END''')
    db.execute('''CREATE TABLE IF NOT EXISTS source_sync_operations(
        user_id TEXT NOT NULL, operation_id TEXT NOT NULL, run_id TEXT NOT NULL,
        signature TEXT NOT NULL, PRIMARY KEY(user_id,operation_id))''')
    db.execute('''CREATE TABLE IF NOT EXISTS source_sync_quiet_runs(
        user_id TEXT NOT NULL, run_id TEXT PRIMARY KEY, expires_at REAL NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS source_sync_quiet_expiry ON source_sync_quiet_runs(expires_at,user_id)')
    db.execute('''CREATE TABLE IF NOT EXISTS source_sync_checks(
        user_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)''')
    for row in db.execute('SELECT user_id,operation_id,run_id,snapshot FROM source_sync_runs ORDER BY rowid').fetchall():
        run = json.loads(row['snapshot'])
        if run['state'] in contract.FINAL:
            retire_content_gaps(db,run)
        retry_fixed = restore_transport_retries(db, run)
        if retry_fixed:
            run['revision'] += 1
        if compact_diagnostics(run) or retry_fixed:
            db.execute('UPDATE source_sync_runs SET snapshot=? WHERE run_id=?', (json.dumps(run),run['run_id']))
        db.execute('INSERT OR IGNORE INTO source_sync_operations VALUES(?,?,?,?)',
                   (row['user_id'],row['operation_id'],row['run_id'],
                    operation_signature(run['parent_run_id'],run.get('retry_selection'),run.get('recover_sources',False))))
        if run['state'] in contract.FINAL and 'review' not in run.get('counts', {}):
            compact(db, run)
            run['counts'] = counts(run)
            run['revision'] += 1
            db.execute('UPDATE source_sync_runs SET snapshot=? WHERE run_id=?', (json.dumps(run), run['run_id']))
            remember_check(db, run)
        # Backfill names only when stable candidate/task identities reconcile the
        # historical count. Never turn one source label into several task names.
        if run['state'] in contract.FINAL and backfill_items(db, run):
            run['revision'] += 1
            db.execute('UPDATE source_sync_runs SET snapshot=? WHERE run_id=?', (json.dumps(run), run['run_id']))
        if run['state'] in contract.FINAL and collection_completed(run):
            recover_collection_errors(db, run)
    prune_quiet(db)
    if recover:
        for row in db.execute(f"SELECT {_RUN_SNAPSHOT} FROM source_sync_runs r WHERE state IN ('queued','crawling','recognizing')").fetchall():
            run = read_snapshot(row)
            for item in run['records']:
                if item['state'] in ('queued', 'running'): item['state'] = 'interrupted'
            run['error'] = error('interrupted', '服务已重启，已保存结果保留；可继续未完成记录。', True)
            save(db, run, 'interrupted')


def credential(db, uid):
    row = db.execute('SELECT username,secret FROM source_credentials WHERE user_id=?', (uid,)).fetchone()
    return hashlib.sha256(row['username'].encode()+b'\0'+row['secret']).hexdigest() if row else None


def error(code, message, retryable=False):
    return dict(code=code, message=message, retryable=retryable)


def collection_error(exc, ApiError):
    if isinstance(exc, ApiError) and getattr(exc, 'code', None) in ('queue_timeout','queue_full','stopped','source_changed'):
        return error(exc.code, exc.message, exc.code in ('queue_timeout','queue_full'))
    # Preserve the public category used by retry/recovery and add an optional
    # bounded cause so production failures remain diagnosable without raw logs.
    from contracts.collection_failure import parse_failure, user_code
    try:
        failure = parse_failure(json.dumps(getattr(exc, 'collection_failure', None)))
    except (ValueError, TypeError, RecursionError):
        failure = None
    result = error('collection_failed', exc.message if isinstance(exc, ApiError) else
                   '同步暂时失败，请重新获取来源。', True)
    if failure:
        result['collection_failure'] = failure
        result['user_code'] = user_code(failure)
        result['retryable'] = failure['stage'] in ('navigation', 'collection') or failure['code'] in ('timeout', 'site_unreachable')
    return result


def counts(run):
    result = {key: sum(r['state'] == key for r in run['records']) for key in contract.ITEM_STATES}
    result.update(total=len(run['records']), skipped=run['skipped'], added=sum(r['added'] for r in run['records']),
                  review=sum(r.get('review', 0) for r in run['records']), updated=len(run.get('updated_tasks', [])))
    return result


def review_items(db, uid, request_id):
    batch = db.execute('SELECT request,result FROM recognition_batches WHERE user_id=? AND request_id=?', (uid, request_id)).fetchone()
    if not batch: return []
    request, result = json.loads(batch['request']), json.loads(batch['result'])
    cards = None
    if request.get('contract_version') == '0.4':
        projected = teaching.submission.project_result(db, uid, request_id, teaching.result_view(request, result))
        cards = {card['candidate_id'] for card in projected['tasks']}
    return [dict(candidate_id=row['id'], label=card['title'][:200], course=card.get('course_or_project'))
            for row in db.execute('SELECT id,candidate FROM recognition_candidates WHERE user_id=? AND request_id=? AND state="pending"', (uid, request_id))
            for card in [json.loads(row['candidate'])] if cards is None or card['candidate_id'] in cards]


def added_items(db, uid, request_id, candidate_ids=None):
    tasks = source_sync.task_snapshot(db, uid).values()
    targets = {entry.get('storageId'): task for task in tasks for entry in task.get('recognitionHistory', [])
               if entry.get('requestId') == request_id and entry.get('action') == 'create'}
    result = []
    for row in db.execute('SELECT id,candidate,resolution FROM recognition_candidates WHERE user_id=? AND request_id=? AND state="applied"', (uid, request_id)):
        resolution = json.loads(row['resolution'] or '{}')
        if candidate_ids is not None and row['id'] not in candidate_ids: continue
        if resolution.get('action') != 'create' or resolution.get('auto_apply') is not True: continue
        card, task = json.loads(row['candidate']), targets.get(row['id'])
        result.append(dict(candidate_id=row['id'], task_id=task['id'] if task else None,
                           label=str(task['title'] if task else card['title'])[:200],
                           course=task.get('course') if task else card.get('course_or_project')))
    return result


def backfill_items(db, run):
    changed = False
    for item in run['records']:
        for key, count, values in (
            ('added_items', item['added'], added_items), ('review_items', item.get('review', 0), review_items)):
            if key in item: continue
            receipts = values(db, run['user_id'], item['request_id']) if count else []
            if len(receipts) == count:
                item[key] = receipts
                changed = True
    return changed


def useful_record(item):
    return bool(item['added'] or item.get('review') or item['state'] in ('failed', 'incomplete', 'cancelled', 'interrupted'))


def useful_run(run):
    return bool(run.get('updated_tasks') or run['error'] or run['state'] in ('failed', 'interrupted') or
                any(useful_record(item) for item in run['records']))


def collection_completed(run):
    if run['parent_run_id']: return False  # Model retries and scoped recovery do not confirm a full collection.
    if 'collection_completed' in run: return run['collection_completed']
    # Legacy full runs reached recognition only after collection committed. An
    # empty successful check is also evidence, even when it created no tasks.
    return (not run['error'] and run['state'] in ('succeeded','partial_success','failed') and
            bool(run['state']=='succeeded' or run['records'] or run.get('updated_tasks')))


def recover_collection_errors(db, run):
    current = db.execute('SELECT rowid FROM source_sync_runs WHERE user_id=? AND run_id=?',
                         (run['user_id'],run['run_id'])).fetchone()
    if not current: return
    # A whole-collection failure has no saved source content. A later full
    # collection confirms the connection recovered even after fixing credentials.
    # Individual source errors below remain scoped to their original credentials.
    for row in db.execute('''SELECT snapshot FROM source_sync_runs WHERE user_id=? AND rowid<?
        AND state IN ('failed','partial_success','stopped','interrupted')''',
        (run['user_id'],current['rowid'])).fetchall():
        older = json.loads(row['snapshot'])
        if (older['records'] or older.get('recovered_by') or older['sources'] != run['sources'] or
                (older.get('error') or {}).get('code') != 'collection_failed'): continue
        older['recovered_by'] = dict(run_id=run['run_id'])
        older['revision'] += 1
        db.execute('UPDATE source_sync_runs SET snapshot=? WHERE user_id=? AND run_id=?',
                   (json.dumps(older),run['user_id'],older['run_id']))


def compact(db, run):
    if collection_completed(run): recover_collection_errors(db, run)
    succeeded = {item['request_id']: item['request_id'] for item in run['records'] if item['state'] == 'succeeded'}
    current = db.execute('SELECT credential FROM source_sync_runs WHERE user_id=? AND run_id=?',
                         (run['user_id'],run['run_id'])).fetchone()
    succeeded_sources = {identity: item['request_id'] for item in run['records'] if item['state'] == 'succeeded'
                         for identity in [input_identity(db,run['user_id'],item)] if identity}
    succeeded.update((old,succeeded[new]) for new, old in run.get('recovery_replacements', {}).items() if new in succeeded)
    if succeeded:
        older_runs = [json.loads(row['snapshot']) for row in db.execute('''SELECT snapshot FROM source_sync_runs WHERE user_id=? AND run_id<>?
            AND credential=? AND state IN ('failed','partial_success','stopped','interrupted') ORDER BY rowid DESC''',
            (run['user_id'], run['run_id'], current['credential'] if current else '')).fetchall()]
        # A source can need several fresh snapshots before it becomes complete.
        # Resolve its recorded predecessor chain before updating older receipts.
        for older in older_runs:
            succeeded.update((old,succeeded[new]) for new, old in older.get('recovery_replacements', {}).items() if new in succeeded)
        for older in older_runs:
            changed = False
            for item in older['records']:
                if item.get('recovered') or item['state'] not in ('failed','incomplete','cancelled','interrupted'): continue
                target = succeeded.get(item['request_id']) or succeeded_sources.get(input_identity(db,run['user_id'],item))
                if target:
                    item.update(recovered=True,recovered_by=dict(run_id=run['run_id'],request_id=target))
                    changed = True
            if changed:
                older['revision'] += 1
                db.execute('UPDATE source_sync_runs SET snapshot=? WHERE run_id=?', (json.dumps(older), older['run_id']))
    for item in run['records']:
        if 'review' not in item:
            item['review_items'] = review_items(db, run['user_id'], item['request_id'])
            item['review'] = len(item['review_items'])
    run['records'] = [item for item in run['records'] if useful_record(item)]
    if not useful_run(run):
        expires = datetime.fromisoformat(run['updated_at']).timestamp() + QUIET_RECEIPT_SECONDS
        db.execute('INSERT OR REPLACE INTO source_sync_quiet_runs VALUES(?,?,?)', (run['user_id'], run['run_id'], expires))


def remember_check(db, run):
    check = {key: run[key] for key in ('run_id', 'state', 'updated_at', 'trigger')}
    check['skipped'] = run['skipped']
    check['changed'] = bool(run.get('updated_tasks') or any(item['added'] or item.get('review') for item in run['records']))
    db.execute('''INSERT INTO source_sync_checks VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET snapshot=excluded.snapshot
        WHERE json_extract(source_sync_checks.snapshot,'$.updated_at') <= json_extract(excluded.snapshot,'$.updated_at')''',
               (run['user_id'], json.dumps(check)))


def prune_quiet(db, uid=None, now=None):
    query = 'SELECT run_id FROM source_sync_quiet_runs WHERE expires_at<=?'
    args = [time.time() if now is None else now]
    if uid is not None: query += ' AND user_id=?'; args.append(uid)
    for row in db.execute(query, args).fetchall():
        db.execute('DELETE FROM source_sync_operations WHERE run_id=?', (row['run_id'],))
        db.execute('DELETE FROM source_sync_runs WHERE run_id=?', (row['run_id'],))
        db.execute('DELETE FROM source_sync_quiet_runs WHERE run_id=?', (row['run_id'],))


def merge_task_updates(existing, incoming):
    updates = {item['task_id']: dict(item) for item in existing}
    for item in incoming:
        prior = updates.get(item['task_id'], {})
        updates[item['task_id']] = dict(item, changed_fields=list(dict.fromkeys(
            prior.get('changed_fields', []) + item.get('changed_fields', []))))
    return list(updates.values())


def read_snapshot(row):
    run = json.loads(row['snapshot'])
    if row['progress'] == '[]':
        return run
    updates = json.loads(row['progress'])
    if updates:
        # Keep task-update receipts in the same per-record write as progress.
        # This private field never enters the public source-sync item contract.
        for _, _, item in sorted(updates, key=lambda update: update[1]):
            run['updated_tasks'] = merge_task_updates(run.get('updated_tasks', []), item.pop('_updated_tasks', []))
        replacements = {item['request_id']:item for _, _, item in updates}
        run['records'] = [replacements.get(item['request_id'], item) for item in run['records']]
        run['revision'] += sum(number for number, _, _ in updates)
        run['updated_at'] = max(run['updated_at'], *(updated for _, updated, _ in updates))
        run['counts'] = counts(run)
    return run


def note_record_completion(db, uid, previous, item):
    if (previous.get('state') in ('queued','running') and item['state'] in ('succeeded','failed','incomplete')
            and item.get('seconds') is not None):
        usage.record(db,uid,'recognition',item['state']!='failed',item['seconds']*1000)


def read_record(db, uid, run_id, request_id, ApiError, *, seed=False):
    row = db.execute('''SELECT p.item FROM source_sync_record_progress p
        JOIN source_sync_runs r USING(run_id)
        WHERE r.user_id=? AND p.run_id=? AND p.request_id=?''', (uid,run_id,request_id)).fetchone()
    if row:
        return json.loads(row['item'])
    run = get(db,uid,run_id,ApiError)
    if seed:
        db.executemany('''INSERT OR IGNORE INTO source_sync_record_progress
            (run_id,request_id,item,updates) VALUES(?,?,?,0)''',
            [(run_id,item['request_id'],json.dumps(item)) for item in run['records']])
    return next(item for item in run['records'] if item['request_id']==request_id)


def save_record(db, uid, run_id, previous, item, *, updated_tasks=None):
    item = dict(item)
    if updated_tasks:
        item['_updated_tasks'] = merge_task_updates(item.get('_updated_tasks', []), updated_tasks)
    if item.get('error'):
        item['error'] = diagnostics.compact(item['error'])
    db.execute('''INSERT INTO source_sync_record_progress VALUES(?,?,?,1,?)
        ON CONFLICT(run_id,request_id) DO UPDATE SET
        item=excluded.item,updates=updates+1,updated_at=excluded.updated_at''',
        (run_id,item['request_id'],json.dumps(item),stamp()))
    note_record_completion(db,uid,previous,item)


def save(db, run, state=None):
    row = db.execute(f'SELECT {_RUN_SNAPSHOT} FROM source_sync_runs r WHERE r.run_id=?', (run['run_id'],)).fetchone()
    previous = read_snapshot(row) if row else {}
    if state: run['state'] = state
    run['revision'] = max(run['revision'],previous.get('revision',0)) + 1
    run['updated_at'] = stamp()
    if run['state'] in contract.FINAL: compact(db, run)
    run['counts'] = counts(run)
    compact_diagnostics(run)
    db.execute('UPDATE source_sync_runs SET state=?,snapshot=? WHERE user_id=? AND run_id=?',
               (run['state'], json.dumps(run), run['user_id'], run['run_id']))
    # The replacement rows belong to this snapshot. At a queue handoff the
    # records are unchanged, so their current values stay ready for the next worker.
    if run['state'] in contract.FINAL or run['records'] != previous.get('records',[]):
        db.execute('DELETE FROM source_sync_record_progress WHERE run_id=?',(run['run_id'],))
    else:
        db.execute('UPDATE source_sync_record_progress SET updates=0,updated_at=NULL WHERE run_id=? AND updates>0',
                   (run['run_id'],))
    old_records = {r['request_id']:r for r in previous.get('records',[])}
    for item in run['records']:
        note_record_completion(db,run['user_id'],old_records.get(item['request_id'],{}),item)
    if previous.get('state') in contract.ACTIVE and run['state'] in contract.FINAL:
        duration=(datetime.fromisoformat(run['updated_at'])-datetime.fromisoformat(run['created_at'])).total_seconds()*1000
        usage.record(db,run['user_id'],'sync',run['state']=='succeeded',duration)
        remember_check(db, run)


def retire_content_gaps(db, run):
    """Settle only historical content gaps, preserving actual collection and model errors."""
    changed=False
    settled=False
    for item in run['records']:
        if item['state'] != 'incomplete': continue
        changed=True
        if (item.get('error') or {}).get('code') in ('source_incomplete','incomplete_source'):
            settled=True
            item.update(state='succeeded',error=None)
            item.pop('recovered',None)
            item.pop('recovered_by',None)
        else:
            item['state']='failed'
    if not changed: return
    if (run.get('error') or {}).get('code') in ('source_incomplete','incomplete_source'):
        run['error']=None
    if run['state']=='failed' and settled:
        run['state']='partial_success'
    run['records']=[item for item in run['records'] if useful_record(item)]
    if run['state'] in ('failed','partial_success') and not run.get('error') and all(
            item['state']=='succeeded' for item in run['records']):
        run['state']='succeeded'
    compact(db,run)
    run['counts']=counts(run)
    run['revision']+=1
    db.execute('UPDATE source_sync_runs SET state=?,snapshot=? WHERE user_id=? AND run_id=?',
               (run['state'],json.dumps(run),run['user_id'],run['run_id']))
    remember_check(db,run)


def restore_transport_retries(db, run):
    """Old clients also used model_unavailable for rejected HTTP requests.
    Only enable a retry when this item's exact attempt lost the transport.
    """
    changed = False
    for item in run['records']:
        failure = item.get('error') or {}
        if (item['state'] != 'failed' or item.get('recovered') or failure.get('retryable') is not False
                or failure.get('code') != 'agent_unavailable'
                or failure.get('failure', {}).get('reason') != 'model_unavailable'):
            continue
        attempt_id = failure.get('diagnostic_id') or failure.get('_diagnostic_attempt', {}).get('id')
        row = db.execute("""SELECT detail FROM recognition_attempt_diagnostics
            WHERE user_id=? AND request_id=? AND id=?""",
            (run['user_id'], item['request_id'], attempt_id)).fetchone()
        if not row:
            continue
        transport = next((event for event in reversed(json.loads(row[0])['events'])
                          if event['stage'] == 'model_transport'), {})
        if transport.get('status') == 'unavailable':
            if run.get('error') == failure:
                run['error'] = dict(failure, retryable=True)
            failure['retryable'] = True
            changed = True
    return changed


def compact_diagnostics(run):
    changed = False
    for item in [run,*run['records']]:
        previous = item.get('error')
        current = diagnostics.compact(previous)
        if current != previous:
            item['error'] = current
            changed = True
    return changed


def view(run, db=None):
    result = deepcopy({k: v for k, v in run.items() if k not in ('user_id', 'retry_selection', 'recover_sources', 'recovery_targets', 'recovery_replacements', 'collection_completed')})
    for item in [result,*result['records']]:
        if item.get('error'): item['error'] = diagnostics.hydrate(db,run.get('user_id'),item['error'])
    return result


def can_retry(item):
    return not item.get('recovered') and (item['state'] in ('cancelled', 'interrupted') or (
        item['state']=='failed' and (item['error'] or {}).get('retryable', False)))


def needs_collection(item):
    return (item.get('error') or {}).get('code') in ('source_changed','source_missing','collection_failed')


def input_identity(db, uid, item):
    if item.get('input_id'): return item['input_id']
    row = db.execute('SELECT request FROM teaching_sources WHERE user_id=? AND request_id=?', (uid,item['request_id'])).fetchone()
    if not row: row = db.execute('SELECT request FROM recognition_batches WHERE user_id=? AND request_id=?', (uid,item['request_id'])).fetchone()
    if row:
        first = json.loads(row['request'])['records'][0]
        return first.get('record',first).get('input_id')
    # This durable binding survives replacement of teaching_sources even when a
    # model configuration error prevented a recognition batch from being saved.
    bindings = db.execute('SELECT DISTINCT input_id FROM teaching_submission_requests WHERE user_id=? AND request_id=?',
                          (uid,item['request_id'])).fetchall()
    if len(bindings) == 1: return bindings[0]['input_id']


def reconcile_record_recovery(run, credential, identity, completed_requests, completed_sources):
    for item in run['records']:
        if item['state'] not in ('failed','incomplete','cancelled','interrupted'): continue
        target = item.get('recovered_by') or completed_requests.get((credential,item['request_id'])) or completed_sources.get((credential,identity(item)))
        if target: item.update(recovered=True,recovered_by=target)


def remember_recovery_targets(run, credential, identity, completed_requests, completed_sources):
    for item in run['records']:
        if item['state'] != 'succeeded': continue
        target = dict(run_id=run['run_id'],request_id=item['request_id'])
        completed_requests[credential,item['request_id']] = target
        source = identity(item)
        if source: completed_sources[credential,source] = target
    for new,old in run.get('recovery_replacements',{}).items():
        target = completed_requests.get((credential,new))
        if target: completed_requests[credential,old] = target


def get_details(db, uid, run_id, ApiError):
    """Enrich recovery links without projecting or rewriting the raw receipt."""
    run = get(db, uid, run_id, ApiError)
    if run['state'] not in contract.FINAL or not any(
            item['state'] in ('failed','incomplete','cancelled','interrupted') and not item.get('recovered_by')
            for item in run['records']): return run
    current = db.execute('SELECT rowid,credential FROM source_sync_runs WHERE user_id=? AND run_id=?', (uid,run_id)).fetchone()
    if not current: return run
    identities, completed_requests, completed_sources = {}, {}, {}
    def identity(item):
        rid = item['request_id']
        if rid not in identities: identities[rid] = input_identity(db,uid,item)
        return identities[rid]
    # Include hidden and quiet receipts and continue beyond the history limit.
    # Older receipts cannot establish that this run's failures later recovered.
    rows = db.execute('''SELECT snapshot FROM source_sync_runs WHERE user_id=? AND credential=? AND rowid>?
        AND state IN ('succeeded','partial_success','failed','stopped','interrupted') ORDER BY rowid DESC''',
        (uid,current['credential'],current['rowid']))
    for row in rows:
        remember_recovery_targets(json.loads(row['snapshot']),current['credential'],identity,completed_requests,completed_sources)
    reconcile_record_recovery(run,current['credential'],identity,completed_requests,completed_sources)
    return run


def history(db, uid):
    """Project visible results without changing receipts used by retry/recovery."""
    rows = db.execute(f'''SELECT {_RUN_SNAPSHOT},r.credential,q.run_id AS quiet FROM source_sync_runs r
        LEFT JOIN source_sync_quiet_runs q ON r.run_id=q.run_id
        WHERE r.user_id=? ORDER BY r.rowid DESC''', (uid,))
    result, seen, identities, completed_requests, completed_sources, completed_collections = [], set(), {}, {}, {}, {}
    for row in rows:
        run = read_snapshot(row)
        def identity(item):
            rid = item['request_id']
            if rid not in identities: identities[rid] = input_identity(db,uid,item)
            return identities[rid]
        # Read-only reconciliation for receipts written before recovery links
        # existed. Source results require account credentials and stable identity;
        # whole-collection connection failures only require the same app user/source.
        if run['state'] in contract.FINAL:
            scope = tuple(run['sources'])
            if (not run['records'] and (run.get('error') or {}).get('code')=='collection_failed' and
                    scope in completed_collections and not run.get('recovered_by')):
                run['recovered_by'] = completed_collections[scope]
            if collection_completed(run):
                completed_collections[scope] = dict(run_id=run['run_id'])
            reconcile_record_recovery(run,row['credential'],identity,completed_requests,completed_sources)
            remember_recovery_targets(run,row['credential'],identity,completed_requests,completed_sources)
        if row['quiet']: continue
        if run['state'] in contract.ACTIVE:
            result.append(view(run,db))
        else:
            original = run['records']
            visible = []
            for item in original:
                if item['state'] not in ('failed','incomplete','cancelled','interrupted'):
                    visible.append(item)
                    continue
                rid = item['request_id']
                key = (row['credential'],identity(item) or rid,(item.get('error') or {}).get('code') or item['state'])
                hidden = key in seen
                seen.add(key)
                if not hidden: visible.append(item)
                elif item['added'] or item.get('review'):
                    settled = dict(item,state='succeeded',error=None)
                    settled.pop('recovered',None)
                    settled.pop('recovered_by',None)
                    visible.append(settled)
            # A whole-run error can repeat the per-source error. Do not bring it
            # back after the corresponding source has been hidden or recovered.
            failure = run.get('error')
            if failure and any(item.get('error') == failure for item in original):
                run['error'] = None
            elif failure or not original and run['state'] in ('failed','interrupted'):
                key = (row['credential'],tuple(run['sources']),None,failure['code'] if failure else run['state'])
                if key in seen:
                    run['error'] = None
                    run.pop('recovered_by',None)
                    if not original and not run.get('updated_tasks'): continue
                seen.add(key)
            run['records'] = visible
            useful = bool(run.get('updated_tasks') or run['error'] or any(useful_record(item) for item in visible))
            if not useful and not original and run['state'] in ('failed','interrupted'): useful = True
            if not useful: continue
            if run.get('recovered_by') or ((original or run.get('updated_tasks')) and not run['error'] and not any(item['state'] != 'succeeded' and not item.get('recovered') for item in visible) and run['state'] in ('failed','partial_success')):
                run['state'] = 'succeeded'
            run['counts'] = counts(run)
            result.append(view(run,db))
        if len(result) == 20: break
    return result


def recovery_records(db, uid, old, selection, ApiError):
    selected = set(selection) if selection is not None else {item['request_id'] for item in old['records']}
    if not selected.issubset({item['request_id'] for item in old['records']}): raise ApiError(400,'所选记录不属于本轮同步')
    latest = {}
    for row in db.execute('SELECT snapshot FROM source_sync_runs WHERE user_id=? ORDER BY rowid DESC', (uid,)):
        run = json.loads(row['snapshot'])
        for item in run['records']: latest.setdefault(item['request_id'], run['run_id'])
    records, targets = [], {}
    for original in old['records']:
        rid = original['request_id']
        if rid not in selected or latest.get(rid) != old['run_id'] or original.get('recovered'): continue
        if not (can_retry(original) or needs_collection(original)): continue
        identity = input_identity(db,uid,original)
        if not identity: raise ApiError(409,'异常来源标识已失效，请从顶部重新获取教学网内容')
        item = deepcopy(original)
        targets[rid] = dict(input_id=identity, needs_collection=needs_collection(original))
        item.update(input_id=identity,state='queued',added=0,review=0,added_items=[],review_items=[],error=None,seconds=None)
        records.append(item)
    if not records: raise ApiError(409,'所选异常已恢复或已有更新的处理记录，请刷新进度')
    return records, targets


def retry_records(db, uid, old, selection, ApiError):
    """Resolve each requested record against its newest attempt, not a stale parent."""
    originals = {r['request_id']: r for r in old['records']}
    selected = set(selection) if selection is not None else set(originals)
    if not selected.issubset(originals): raise ApiError(400, '所选记录不属于本轮同步')
    latest = {}
    for row in db.execute('SELECT snapshot FROM source_sync_runs WHERE user_id=? ORDER BY rowid DESC', (uid,)):
        run = json.loads(row['snapshot'])
        for item in run['records']:
            if item['request_id'] in selected: latest.setdefault(item['request_id'], (run['run_id'],item))
        if selected.issubset(latest): break
    records = []
    for identity, original in originals.items():
        latest_run, latest_item = latest.get(identity, (old['run_id'],original))
        if (identity not in selected or latest_run!=old['run_id'] or
                not can_retry(original) or not can_retry(latest_item)): continue
        stored = db.execute('SELECT result FROM recognition_batches WHERE user_id=? AND request_id=?', (uid, identity)).fetchone()
        if stored:
            result = json.loads(stored['result'])
            if teaching.recognition_finished(result): continue
        try: teaching.resolve_snapshot(db, uid, identity, ApiError)
        except ApiError as exc:
            if exc.status==409: continue  # removed, replaced or already submitted
            raise
        item = deepcopy(original); item.update(state='queued', added=0, review=0, added_items=[], review_items=[], error=None, seconds=None)
        records.append(item)
    if not records: raise ApiError(409, '所选记录已恢复、来源已变化或不可重试；请刷新进度，需要补全内容时重新获取来源')
    return records


def stop(db, run):
    if run['state'] not in contract.ACTIVE: return
    for item in run['records']:
        if item['state']=='queued': item['state']='cancelled'
        elif item['state']=='running': item['state']='interrupted'
    save(db,run,'stopped')


def get(db, uid, run_id, ApiError):
    row = db.execute(f'SELECT {_RUN_SNAPSHOT} FROM source_sync_runs r WHERE r.user_id=? AND r.run_id=?',
                     (uid, run_id)).fetchone()
    if not row: raise ApiError(404, '同步记录不存在')
    return read_snapshot(row)



def active_runs(db, uid):
    rows = db.execute(f'''SELECT {_RUN_SNAPSHOT} FROM source_sync_runs r
        WHERE r.user_id=? AND r.state IN ('queued','crawling','recognizing')''',(uid,)).fetchall()
    return [read_snapshot(row) for row in rows]

def guard(db, uid, run_id, ApiError):
    row = db.execute('SELECT credential,state FROM source_sync_runs WHERE user_id=? AND run_id=?', (uid, run_id)).fetchone()
    if not row or row['state'] not in contract.ACTIVE: raise ApiError(409, '本轮同步已停止或失效')
    if credential(db, uid) != row['credential']:
        exc=ApiError(409, '教学网凭据已变化，请重新同步')
        exc.code='source_changed'
        raise exc


def operation_signature(parent, selection, recover=False):
    value = [parent,sorted(selection) if selection is not None else None]
    if recover: value.append('recover')
    return json.dumps(value)


def operation(db, uid, body, parent, ApiError, recover=False):
    prior = db.execute('''SELECT o.signature,r.run_id FROM source_sync_operations o
        JOIN source_sync_runs r ON r.user_id=o.user_id AND r.run_id=o.run_id
        WHERE o.user_id=? AND o.operation_id=?''',(uid,body['operation_id'])).fetchone()
    if prior:
        if prior['signature'] != operation_signature(parent,body.get('request_ids'),recover):
            raise ApiError(409, '同一操作编号不能用于不同运行或不同记录')
        return get(db,uid,prior['run_id'],ApiError)


def bind_operation(db, uid, body, parent, run_id, recover=False):
    db.execute('INSERT INTO source_sync_operations VALUES(?,?,?,?)',
               (uid,body['operation_id'],run_id,operation_signature(parent,body.get('request_ids'),recover)))


def start(db, uid, body, ApiError, *, trigger='manual', records=None, parent=None, recovery_targets=None):
    recover = recovery_targets is not None
    contract.check('recover' if recover else 'retry' if parent else 'start', body)
    prior = operation(db,uid,body,parent,ApiError,recover)
    if prior: return prior
    key = credential(db, uid)
    if not key: raise ApiError(400, '请先保存教学网账号和密码')
    active = db.execute("SELECT run_id FROM source_sync_runs WHERE user_id=? AND state IN ('queued','crawling','recognizing')", (uid,)).fetchone()
    if active:
        if parent: raise ApiError(409, '已有同步正在执行，请等待或停止后重试')
        run = get(db,uid,active['run_id'],ApiError)
        bind_operation(db,uid,body,parent,run['run_id'])
        return run
    with _lock:
        if len(_workers)>=RUN_LIMIT+QUEUE_LIMIT: raise ApiError(503, '同步资源仍在使用或释放中，请稍后重试')
    if db.execute("SELECT count(*) FROM source_sync_runs WHERE state IN ('queued','crawling','recognizing')").fetchone()[0] >= RUN_LIMIT+QUEUE_LIMIT:
        raise ApiError(503, '同步队列已满，请稍后重试')
    run = dict(contract_version=contract.VERSION, run_id=secrets.token_hex(16), user_id=uid,
               operation_id=body['operation_id'], sources=['teaching_web'], trigger=trigger, parent_run_id=parent,
               state='queued', revision=0, created_at=stamp(), updated_at=stamp(), skipped=0,
               records=records or [], updated_tasks=[], counts={}, error=None, collection_completed=False)
    if parent: run['retry_selection'] = sorted(body['request_ids']) if 'request_ids' in body else None
    if recover: run.update(recover_sources=True,recovery_targets=recovery_targets,recovery_replacements={})
    db.execute('INSERT INTO source_sync_runs VALUES(?,?,?,?,?,?)', (uid, run['run_id'], body['operation_id'], key, 'queued', '{}'))
    bind_operation(db,uid,body,parent,run['run_id'],recover)
    save(db, run)
    return run


def record(request):
    row = request['records'][0]
    item = dict(request_id=request['request_id'], label=(row.get('text', '').split('\n')[0] or '课程通知')[:160],
                course=row.get('course_or_project'), state='queued', added=0, error=None, seconds=None)
    if row.get('input_id'): item['input_id'] = row['input_id']
    return item


def cancelled(path, uid, run_id, ApiError):
    with connection(path) as db:
        try: guard(db, uid, run_id, ApiError)
        except ApiError: return True
    return False


def process_record(path, uid, run_id, request_id, ApiError):
    # Keep one opaque trace per record so concurrent queue and model waits can
    # be distinguished within a run. Never log the source ID or the document.
    started = time.monotonic()
    with operations.scope(path,request_id=secrets.token_hex(16),run_id=run_id,operation='sync.record'):
        item = _process_record(path,uid,run_id,request_id,ApiError)
        if item:
            code=(item.get('error') or {}).get('code') or item['state']
            if code not in operations.CODES:code='upstream_error'
            operations.emit('run',(time.monotonic()-started)*1000,code=code,result='ok' if item['state']=='succeeded' else 'failed')


def _process_record(path, uid, run_id, request_id, ApiError):
    started = time.monotonic()
    diagnostic_attempt = {}
    try:
        with connection(path) as db:
            db.execute('BEGIN IMMEDIATE'); guard(db, uid, run_id, ApiError)
            previous = read_record(db,uid,run_id,request_id,ApiError,seed=True)
            save_record(db,uid,run_id,previous,dict(previous,state='running'))
        with cancel_if(lambda: cancelled(path, uid, run_id, ApiError)), connection(path) as db:
            updated_tasks = []
            published = teaching.run(db, uid, dict(contract_version=teaching.RUN, request_id=request_id), True, ApiError,
                         guard=lambda current: guard(current, uid, run_id, ApiError), diagnostic_attempt=diagnostic_attempt, updated_tasks=updated_tasks)
            if not db.in_transaction: db.execute('BEGIN IMMEDIATE')
            guard(db, uid, run_id, ApiError)
            batch = db.execute('SELECT result FROM recognition_batches WHERE user_id=? AND request_id=?', (uid, request_id)).fetchone()
            result = json.loads(batch['result'])
            previous = read_record(db,uid,run_id,request_id,ApiError)
            item = dict(previous)
            if teaching.recognition_finished(result):
                receipts = added_items(db, uid, request_id, published or set())
                item.update(state='succeeded', added=len(receipts), added_items=receipts,
                            review=0, review_items=[], error=None)
            else:
                failure = next((r.get('error') for r in result['record_results'] if r.get('error')), {})
                item.update(state='failed', error=diagnostics.reference(db,uid,request_id,
                    dict(error(failure.get('code', 'recognition_failed'), failure.get('message', '识别失败，请重试。'), failure.get('retryable', True)),
                         **{key:failure[key] for key in ('failure','diagnostic','diagnostic_id') if key in failure}),
                    attempt_id=diagnostic_attempt.get('id')))
            item['seconds'] = round(time.monotonic()-started, 2)
            save_record(db,uid,run_id,previous,item,updated_tasks=updated_tasks if teaching.recognition_finished(result) else None)
            return item
    except Exception as exc:
        with connection(path) as db:
            if not getattr(exc,'_recognition_attempt',None):
                # Cover post-recognition auto-apply/storage failures as well as
                # model failures; never rerun recognition to obtain diagnostics.
                try:
                    with diagnostics.capture(db,uid,request_id):
                        raise exc
                except Exception:
                    pass
            diagnostics.persist(db,uid,getattr(exc,'_recognition_attempt',None))
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT state FROM source_sync_runs WHERE user_id=? AND run_id=?',(uid,run_id)).fetchone()
            if not row or row['state'] not in contract.ACTIVE: return
            previous = read_record(db,uid,run_id,request_id,ApiError)
            item = dict(previous)
            conflict = isinstance(exc, ApiError) and exc.status==409
            configuration = getattr(exc, 'code', None)=='model_configuration'
            item.update(state='failed', seconds=round(time.monotonic()-started, 2),
                        error=error('source_changed' if conflict else 'model_configuration' if configuration else 'recognition_failed',
                                    exc.message if isinstance(exc, ApiError) else '识别暂时失败，已保存的其他结果不受影响。', not (conflict or configuration)))
            item['error'] = diagnostics.reference(db,uid,request_id,item['error'],attempt_id=diagnostic_attempt.get('id'))
            if getattr(exc, '_recognition_failure', None):
                # Uncoded ApiErrors retain the source-sync legacy code; classification
                # and retryability must survive without changing receipt identities.
                item['error'].update({k:v for k,v in exc._recognition_failure.items()
                                     if k not in ('diagnostics','code') or k=='code' and getattr(exc,'code',None)})
            save_record(db,uid,run_id,previous,item)
            return item


def collect_recovery(db, uid, run, ApiError, path):
    targets = run['recovery_targets']
    attempt = None
    try:
        with diagnostics.capture(db,uid,'collect:'+run['run_id']) as attempt:
            diagnostics.event('collection_recovery',timeout_seconds=300)
            response = source_sync.collect(db, uid, ApiError, path.parent/'credential.key',
                guard=lambda current: guard(current, uid, run['run_id'], ApiError),
                input_ids={item['input_id'] for item in targets.values()})
    except Exception as exc:
        if db.in_transaction: db.rollback()
        diagnostics.persist(db,uid,attempt)
        if not db.in_transaction: db.execute('BEGIN IMMEDIATE')
        guard(db, uid, run['run_id'], ApiError)
        run = get(db, uid, run['run_id'], ApiError)
        run['error'] = collection_error(exc, ApiError)
        run['error'] = diagnostics.reference(db,uid,'collect:'+run['run_id'],run['error'],attempt_id=attempt['attempt_id'] if attempt else None)
        # A collection outage must not prevent recognition retries that can use
        # their already captured source. Incomplete sources remain unresolved.
        for item in run['records']:
            if targets[item['request_id']]['needs_collection']:
                item.update(state='failed',error=run['error'])
        return run
    guard(db, uid, run['run_id'], ApiError)
    run = get(db, uid, run['run_id'], ApiError)
    incoming = {request['records'][0]['input_id']: request for request in response['requests']}
    credentials = db.execute('SELECT username FROM source_credentials WHERE user_id=?',(uid,)).fetchone()
    records = []
    for original in run['records']:
        target = targets[original['request_id']]
        request = incoming.get(target['input_id'])
        if request:
            item = record(request)
            if item['request_id'] != original['request_id']:
                run['recovery_replacements'][item['request_id']] = original['request_id']
        else:
            item = original
            source = db.execute('SELECT request_id FROM teaching_sources WHERE user_id=? AND account=? AND input_id=?',
                (uid,teaching.account(credentials['username']),target['input_id'])).fetchone()
            batch = db.execute('SELECT result FROM recognition_batches WHERE user_id=? AND request_id=?',
                (uid,source['request_id'])).fetchone() if source else None
            result = json.loads(batch['result']) if batch else None
            settled = result and teaching.recognition_finished(result)
            if source and teaching.submission.skip_model(teaching.submission.for_request(db,uid,source['request_id'])): settled = True
            item.update(state='succeeded' if settled else 'failed',error=None if settled else
                        error('source_missing','本次未取得这条教学网页面，请重新获取。'))
        records.append(item)
    run['records'] = records
    run['updated_tasks'] = response.get('updated_tasks', [])
    return run


@contextmanager
def run_slot(path, uid, run_id, ApiError):
    with cancel_if(lambda: cancelled(path,uid,run_id,ApiError)):
        if not _slots.acquire():
            code = _slots.failure or 'queue_timeout'
            if code == 'stopped':
                with connection(path) as db:guard(db,uid,run_id,ApiError)
            message = {'queue_full':'同步排队已满，请稍后重试；尚未开始采集。',
                       'queue_timeout':'同步排队等待超时，请重试；尚未开始采集。',
                       'stopped':'本轮同步已停止。'}[code]
            exc = ApiError(409 if code == 'stopped' else 503, message)
            exc.code = code
            raise exc
    turn = dict(requeue=False)
    try:
        yield turn
    finally:
        _slots.release(requeue=turn['requeue'])


def process(path, uid, run_id, ApiError):
    with operations.scope(path,run_id=run_id,operation='sync'):
        _process(path,uid,run_id,ApiError)
        with connection(path) as db:
            row=db.execute('SELECT snapshot FROM source_sync_runs WHERE user_id=? AND run_id=?',(uid,run_id)).fetchone()
            if not row: return
            run=json.loads(row['snapshot'])
            if run['state'] in contract.FINAL:
                operations.emit('run',code=run['state'],result='ok' if run['state']=='succeeded' else 'cancelled' if run['state']=='stopped' else 'failed')


def _process(path, uid, run_id, ApiError):
    first=True
    while _process_turn(path,uid,run_id,ApiError,first):first=False


def _process_turn(path, uid, run_id, ApiError, first):
    collection_attempt = None
    try:
        with run_slot(path,uid,run_id,ApiError) as turn:
            with connection(path) as db:
                db.execute('BEGIN IMMEDIATE'); guard(db, uid, run_id, ApiError)
                run = get(db, uid, run_id, ApiError)
                save(db, run, 'recognizing' if not first or run['parent_run_id'] and not run.get('recover_sources') else 'crawling')
            if first and run.get('recover_sources'):
                with connection(path) as db:
                    run = collect_recovery(db, uid, run, ApiError, path)
                    for item in run['records']:
                        if item['state'] == 'queued':
                            db.execute('INSERT INTO recognition_import_records VALUES(?,?,?,?,?,0) ON CONFLICT(user_id,request_id) DO UPDATE SET import_id=excluded.import_id,created_at=excluded.created_at,source=excluded.source,archived=0',
                                (uid,item['request_id'],run_id,run['created_at'],'教学网'))
                    save(db,run,'recognizing')
            elif first and not run['parent_run_id']:
                with connection(path) as db:
                    with diagnostics.capture(db,uid,'collect:'+run_id) as collection_attempt:
                        diagnostics.event('collection',timeout_seconds=300)
                        response = source_sync.collect(db, uid, ApiError, path.parent/'credential.key',
                                                       guard=lambda current: guard(current, uid, run_id, ApiError))
                    if len(response['requests']) > 1000: raise ApiError(413,'单轮待识别通知超过 1000 条，请缩小采集范围')
                    run = get(db, uid, run_id, ApiError)
                    run['records'] = [record(r) for r in response['requests']]
                    run['skipped'] = response['summary']['skipped']
                    run['updated_tasks'] = response.get('updated_tasks', [])
                    run['collection_completed'] = True
                    for item in run['records']:
                        db.execute('INSERT INTO recognition_import_records VALUES(?,?,?,?,?,0) ON CONFLICT(user_id,request_id) DO UPDATE SET import_id=excluded.import_id,created_at=excluded.created_at,source=excluded.source,archived=0',
                                   (uid, item['request_id'], run_id, run['created_at'], '教学网'))
                    save(db, run, 'recognizing')
            pending = iter(item for item in run['records'] if item['state']=='queued')
            with ThreadPoolExecutor(max_workers=CONCURRENCY, thread_name_prefix='source-record') as pool:
                futures = set()
                exhausted = False
                dispatched = 0
                while not exhausted or futures:
                    if cancelled(path, uid, run_id, ApiError): break
                    if dispatched>=CONCURRENCY and _slots.snapshot()['queued']:
                        exhausted=True  # Yield after this in-flight slice; do not monopolize a run slot.
                    while not exhausted and len(futures) < CONCURRENCY:
                        item = next(pending, None)
                        if item is None: exhausted=True;break
                        futures.add(pool.submit(process_record, path, uid, run_id, item['request_id'], ApiError))
                        dispatched+=1
                    if futures:
                        done, futures = wait(futures, timeout=.25, return_when=FIRST_COMPLETED)
                        for future in done: future.result()
            with connection(path) as db:
                db.execute('BEGIN IMMEDIATE')
                run = get(db, uid, run_id, ApiError)
                if run['state'] not in contract.ACTIVE: return
                try: guard(db,uid,run_id,ApiError)
                except ApiError as exc:
                    run['error'] = error('source_changed',exc.message,False)
                    for item in run['records']:
                        if item['state'] in ('queued','running'):
                            item.update(state='failed',error=run['error'])
                if any(item['state']=='queued' for item in run['records']):
                    save(db,run,'queued')
                    continuing = True
                else:
                    continuing = False
                    bad = bool(run.get('error')) or any(r['state'] != 'succeeded' for r in run['records'])
                    good = any(r['state'] == 'succeeded' for r in run['records'])
                    save(db, run, ('partial_success' if good else 'failed') if bad else 'succeeded')
            if continuing:
                turn['requeue'] = True  # Atomically move this accepted slot to the FIFO tail.
                return True
    except Exception as exc:
        with connection(path) as db:
            diagnostics.persist(db,uid,collection_attempt)
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM source_sync_runs WHERE user_id=? AND run_id=?',(uid,run_id)).fetchone(): return
            run = get(db, uid, run_id, ApiError)
            if run['state'] not in contract.ACTIVE: return
            run['error'] = collection_error(exc, ApiError)
            run['error'] = diagnostics.reference(db,uid,'collect:'+run_id,run['error'],attempt_id=collection_attempt['attempt_id'] if collection_attempt else None)
            for item in run['records']:
                if item['state'] in ('queued','running'): item['state']='interrupted'
            save(db, run, 'failed')


def launch(path, uid, run_id, ApiError):
    key = (str(path), run_id)
    observation=operations.captured()
    def work():
        try:
            with operations.scope(path,request_id=(observation or {}).get('request_id'),run_id=run_id,operation='sync'):
                process(path, uid, run_id, ApiError)
        finally:
            with _lock: _workers.pop(key, None)
    with _lock:
        if key in _workers: return
        thread = threading.Thread(target=work, daemon=True, name='source-sync')
        _workers[key] = thread; thread.start()


def wait_for_jobs(path, timeout=30):
    until = time.monotonic()+timeout
    while time.monotonic() < until:
        with _lock: workers = [t for (p,_),t in _workers.items() if p==str(path)]
        if not workers: return
        for worker in workers: worker.join(.05)
    raise TimeoutError('source sync workers still running')


def route(handler, db, uid, path, body, ApiError, database):
    root = '/api/sources/sync-runs'
    if not (path==root or path.startswith(root+'/')): return False
    if handler.command == 'GET': prune_quiet(db, uid)
    if path==root and handler.command=='POST':
        db.execute('BEGIN IMMEDIATE')
        prune_quiet(db, uid)
        run = start(db, uid, body, ApiError)
        db.commit()
        if run['state'] in contract.ACTIVE: launch(database, uid, run['run_id'], ApiError)
        handler.reply(202, view(run,db)); return True
    if path==root and handler.command=='GET':
        last = db.execute('SELECT snapshot FROM source_sync_checks WHERE user_id=?', (uid,)).fetchone()
        handler.reply(200, dict(contract_version=contract.VERSION, runs=history(db,uid),
                                last_check=json.loads(last['snapshot']) if last else None)); return True
    run_id, *suffix = path[len(root)+1:].split('/')
    if handler.command=='GET' and not suffix:
        handler.reply(200, view(get_details(db, uid, run_id, ApiError),db)); return True
    if handler.command=='POST' and suffix==['stop']:
        contract.check('stop',body); db.execute('BEGIN IMMEDIATE')
        prune_quiet(db, uid)
        run = get(db, uid, run_id, ApiError)
        stop(db,run)
        handler.reply(200,view(run,db)); return True
    if handler.command=='POST' and suffix in (['retry'],['recover']):
        recover = suffix == ['recover']
        contract.check('recover' if recover else 'retry',body); db.execute('BEGIN IMMEDIATE')
        prune_quiet(db, uid)
        old = get(db,uid,run_id,ApiError)
        # A lost HTTP response can be retried even after its child has completed.
        prior = operation(db,uid,body,run_id,ApiError,recover)
        if prior:
            run = start(db,uid,body,ApiError,trigger='retry',parent=run_id,recovery_targets={} if recover else None)
            db.commit()
            if run['state'] in contract.ACTIVE: launch(database,uid,run['run_id'],ApiError)
            handler.reply(202,view(run,db));return True
        if old['state'] in contract.ACTIVE: raise ApiError(409,'本轮同步仍在执行，请等待或停止后继续')
        key = db.execute('SELECT credential FROM source_sync_runs WHERE user_id=? AND run_id=?',(uid,run_id)).fetchone()[0]
        if credential(db,uid)!=key: raise ApiError(409,'教学网凭据已改变，请重新获取来源')
        if recover: records,targets = recovery_records(db,uid,old,body.get('request_ids'),ApiError)
        else: records,targets = retry_records(db,uid,old,body.get('request_ids'),ApiError),None
        run=start(db,uid,body,ApiError,trigger='retry',records=records,parent=run_id,recovery_targets=targets)
        db.commit()
        if run['state'] in contract.ACTIVE: launch(database,uid,run['run_id'],ApiError)
        handler.reply(202,view(run,db));return True
    raise ApiError(404,'同步操作不存在')
