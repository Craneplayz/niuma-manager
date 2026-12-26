"""Authenticated teaching snapshots -> v0.4 recognition -> existing workspace cards."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
if __package__:
    from .runtime_environment import model_env_path
else:
    from runtime_environment import model_env_path
from pathlib import Path
import secrets
import teaching_submission as submission
import teaching_platform
from ddl_text.course_facts import teaching_display_title
import teaching_assets
import teaching_identity
from server.model_queue import WAIT_ERROR, disconnected
from server import operations
import time
from server import recognition_diagnostics as diagnostics
from server import course_context

from contracts.teaching_io import canonical, check_request, snapshot_digest
from contracts.teaching_capture import check_capture
from ddl_text.chat_client import ChatClient
from ddl_text.codex_client import live_options
from server import model_experiment
from ddl_text.config import Settings
from ddl_text.teaching_draft import CLASSIFICATION_MODE, UNRESOLVED_TIME
from ddl_text.teaching_pipeline import process_teaching_request, validate_teaching_result
from ddl_text.teaching_policy import teaching_policy_manifest

ROOT = Path(__file__).resolve().parents[1]
CLASSIFICATION_MODES = (CLASSIFICATION_MODE, 'platform-v1', 'text-v0.2')
VIEW = 'teaching-workspace/0.1'
RUN = 'teaching-run/0.1'


def recognition_finished(result):
    # The evidence contract can record insufficient page evidence without
    # assigning the user a follow-up. Genuine reader/model errors remain failed.
    return result['status'] in ('success','no_tasks') or (
        bool(result['record_results']) and all(row['status'] in ('success','no_tasks','incomplete')
                                               for row in result['record_results']))


def reusable(result, entry):
    if not recognition_finished(result):
        return False
    # Let the next sync recover a platform item omitted by a pre-upgrade reader.
    return not (entry.get('platform_item') and entry['record']['text'].strip()
                and any(row['status']=='incomplete' for row in result['record_results']))


def initialize(db):
    diagnostics.initialize(db)
    submission.initialize(db)
    teaching_assets.initialize(db)
    db.execute('''CREATE TABLE IF NOT EXISTS teaching_sources(
        user_id TEXT NOT NULL, account TEXT NOT NULL, input_id TEXT NOT NULL,
        digest TEXT NOT NULL, request_id TEXT NOT NULL, request TEXT NOT NULL,
        PRIMARY KEY(user_id,account,input_id))''')
    # Snapshot lookup and attachment pruning use request_id, not input_id.
    db.execute('''CREATE INDEX IF NOT EXISTS teaching_sources_request
        ON teaching_sources(user_id,account,request_id)''')
    db.execute('''CREATE INDEX IF NOT EXISTS teaching_sources_user_request
        ON teaching_sources(user_id,request_id)''')
    course_context.initialize(db)
    teaching_identity.initialize_gradebook(db)
    teaching_identity.upgrade_pending_candidates(db)
    db.execute('CREATE TABLE IF NOT EXISTS teaching_migrations(name TEXT PRIMARY KEY)')
    course_context.migrate_implicit_dependencies(db)


def refreshed_platform_field(request, card, field, current):
    entry, = request['records']
    if field == 'description':
        raw = entry['record']['text'].removeprefix(entry['source']['label'] or '').strip()
        if entry.get('platform_item', {}).get('kind') != 'native_assignment' or card.get(field) != raw[:4096] or current != card[field]:
            return None
        value = teaching_platform.assignment_description(raw)[:4096]
        if value == current:
            return None
        card[field] = value
        return value
    if card.get('deadline', {}).get('status') != 'not_provided':
        return None
    result, _ = teaching_platform.classify(request)
    decisions = result['record_results'][0]['decisions']
    if len(decisions) != 1:
        return None
    decision, = decisions
    due = decision['pair']['assessment']['deadline']
    if (decision['pair']['assessment']['candidate_id'] != card.get('candidate_id')
            or decision.get('content_type') != 'notice' or due['derivation'] != 'relative'
            or due['anchor'] != 'published_at' or due['precision'] != 'datetime'):
        return None
    # The parser already expresses this timestamp in the course timezone.
    stamp = datetime.fromisoformat(due['value'])
    value = dict(date=stamp.date().isoformat(), time=stamp.strftime('%H:%M'), precision='datetime')
    fresh = candidate_view(decision, entry, model_routing=True, single=True)
    card.update(deadline=fresh['deadline'], evidence=fresh['evidence'])
    return value


def upgrade_platform_fields(db):
    """Refresh untouched display fields from the same, still-current platform source."""
    if not db.execute("INSERT OR IGNORE INTO teaching_migrations VALUES ('platform-notice-time-and-detail-v1')").rowcount:
        return
    for uid, username in db.execute('SELECT user_id,username FROM source_credentials'):
        tasks, version = submission.controls.workspace(db, uid)
        acct = account(username)
        changed = False
        for task in tasks:
            history = task.get('recognitionHistory') or []
            if (not history or task.get('source') != '教学网' or task.get('recycleBin')
                    or task.get('status') in ('completed', 'cancelled')):
                continue
            last = history[-1]
            candidate_id = last.get('candidateId')
            if candidate_id == 'platform-assignment' and (task.get('description') or '').startswith('列表正文：'):
                field = 'description'
            elif candidate_id in ('platform-announcement', 'course-content-item') and task.get('content_type') == 'notice' and task.get('due') is None:
                field = 'due'
            else:
                continue
            row = db.execute("""SELECT s.request,c.candidate,c.resolution FROM recognition_candidates c
                JOIN teaching_sources s ON s.user_id=c.user_id AND s.request_id=c.request_id
                JOIN recognition_batches b ON b.user_id=c.user_id AND b.request_id=c.request_id
                JOIN teaching_submission_sources st ON st.user_id=s.user_id AND st.account=s.account AND st.input_id=s.input_id
                WHERE c.id=? AND c.user_id=? AND c.request_id=? AND s.account=? AND c.state='applied'
                  AND json_extract(b.result,'$.classification_mode')='platform-v1'
                  AND st.review_pending=0 AND st.state!='submitted'""",
                (last.get('storageId'), uid, last.get('requestId'), acct)).fetchone()
            if not row:
                continue
            card = json.loads(row['candidate'])
            resolution = json.loads(row['resolution'] or '{}')
            baseline = resolution.get('source_draft', resolution.get('draft', {}))
            if (not resolution.get('auto_apply') or field not in baseline or task.get(field) != baseline[field]
                    or card.get('candidate_id') != candidate_id):
                continue
            request = json.loads(row['request'])
            if len(request.get('records', [])) != 1:
                continue
            entry, = request['records']
            if card.get('input_id') != entry['record']['input_id']:
                continue
            value = refreshed_platform_field(request, card, field, task.get(field))
            if value is None:
                continue
            task[field] = value
            resolution.setdefault('source_draft', dict(baseline))[field] = value
            db.execute('UPDATE recognition_candidates SET candidate=?,resolution=? WHERE user_id=? AND id=?',
                       (json.dumps(card), json.dumps(resolution), uid, last['storageId']))
            changed = True
        if changed:
            db.execute("UPDATE workspace SET value=?,version=? WHERE user_id=? AND name='tasks'",
                       (json.dumps(tasks), version+1, uid))


def restore_legacy_source_titles(db):
    """Early releases wrote generated titles into the task and its source baseline."""
    for uid, username in db.execute('SELECT user_id,username FROM source_credentials'):
        tasks, version = submission.controls.workspace(db, uid)
        acct = account(username)
        changed = False
        for task in tasks:
            history = task.get('recognitionHistory') or []
            if (not history or task.get('source') != '教学网' or task.get('recycleBin')
                    or task.get('status') in ('completed', 'cancelled')):
                continue
            last = history[-1]
            rows = db.execute("""SELECT c.candidate,c.resolution,c.request_id,s.request,s.input_id
                FROM recognition_candidates c
                JOIN teaching_sources s ON s.user_id=c.user_id AND s.request_id=c.request_id AND s.account=?
                LEFT JOIN teaching_submission_sources st ON st.user_id=s.user_id AND st.account=s.account AND st.input_id=s.input_id
                WHERE c.user_id=? AND c.id=? AND c.state='applied'
                  AND coalesce(st.review_pending,0)=0 AND coalesce(st.state,'unknown')!='submitted'
                  AND NOT EXISTS (SELECT 1 FROM recognition_candidates other
                      WHERE other.user_id=c.user_id AND other.request_id=c.request_id
                        AND other.state='applied' AND other.id!=c.id)""", (acct, uid, last.get('storageId'))).fetchall()
            if len(rows) != 1:
                continue
            row, = rows
            entries = json.loads(row['request']).get('records', [])
            if len(entries) != 1 or last.get('requestId', row['request_id']) != row['request_id']:
                continue
            entry, = entries
            kind = entry.get('platform_item', {}).get('kind')
            if kind not in teaching_identity.ASSIGNMENT_KINDS and kind != 'announcement':
                continue
            card = json.loads(row['candidate'])
            resolution = json.loads(row['resolution'] or '{}')
            baseline = resolution.get('source_draft', resolution.get('draft', {}))
            current, original = task.get('title'), entry['source']['label']
            expected_id = 'platform-announcement' if kind == 'announcement' else 'platform-assignment'
            if (not original or original == current or card.get('candidate_id') != expected_id
                    or card.get('input_id') != row['input_id'] or entry['record']['input_id'] != row['input_id']
                    or not resolution.get('auto_apply') or baseline.get('title') != current or card.get('title') != current):
                continue
            task['title'] = card['title'] = original
            resolution['source_draft'] = dict(baseline, title=original)
            db.execute('UPDATE recognition_candidates SET candidate=?,resolution=? WHERE user_id=? AND id=?',
                       (json.dumps(card), json.dumps(resolution), uid, last['storageId']))
            changed = True
        if changed:
            db.execute("UPDATE workspace SET value=?,version=? WHERE user_id=? AND name='tasks'",
                       (json.dumps(tasks), version + 1, uid))


def retire_title_suggestions(db):
    if db.execute("INSERT OR IGNORE INTO teaching_migrations VALUES ('teaching-title-display-only-v1')").rowcount:
        restore_legacy_source_titles(db)
    # Older servers can recreate these tables if an installation rolls back and upgrades again.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='teaching_title_jobs'").fetchone():
        db.execute("""UPDATE recognition_candidates SET resolution=json_remove(resolution,'$.short_title')
                      WHERE json_type(resolution,'$.short_title') IS NOT NULL""")
    db.execute("DROP TABLE IF EXISTS teaching_title_jobs")
    db.execute("DROP TABLE IF EXISTS teaching_title_preferences")


def account(username):
    return hashlib.sha256(username.encode()).hexdigest()


def request_view(request):
    records = []
    for entry in request['records']:
        r, source = entry['record'], entry['source']
        p = r['published_at']
        records.append(dict(input_id=r['input_id'], platform=r['platform'], text=r['text'],
            text_quality=r['body_status'], published_at=dict(value=p['value'] if p else None,
                precision=('datetime' if 'T' in p['value'] else 'date') if p else 'unknown',
                basis=p['basis'] if p else 'unknown'), collected_at=r['collected_at'],
            timezone=r['timezone'], timezone_basis='source', source_url=source['url'],
            source_label=source['label'], source_item_id=r['source_item_id'],
            course_or_project=source['course_or_project'], context=[],
            upstream_hints=dict(references=r['references'], course_term=r['course_term'],
                                **({'course_context':r['course_context']} if 'course_context' in r else {}))))
    return dict(contract_version=VIEW, request_id=request['request_id'], records=records)


def candidate_view(decision, entry, *, model_routing=False, single=False):
    r, source = entry['record'], entry['source']
    a = decision['pair']['assessment']; d = a['deadline']
    # A guessed year can be shown without granting auto-apply. Keep actual
    # unresolved/contradictory dates hidden, but do not erase a valid proposal
    # merely because the source's age still needs confirmation.
    codes = set(decision['review_codes'])
    known = d['value'] is not None and (model_routing or not (UNRESOLVED_TIME - {'original_age_unknown'}).intersection(codes))
    context={d['ref_id']:d for d in r.get('course_context',{}).get('documents',[])}
    inferred = known and ((not model_routing and 'original_age_unknown' in codes)
                          or d['derivation'] == 'course_rule'
                          or d['derivation'] == 'missing_year' and (entry.get('platform_item') or teaching_platform.route(entry) == 'platform')
                          or decision.get('content_type') == 'notice' and teaching_platform.route(entry) == 'platform'
                          and d['derivation'] in ('relative','offset')
                          or any(q['part_id'] in context for q in d['evidence']))
    evidence = []; by_quote = {}
    sources=[dict(input_id=r['input_id'],platform=r['platform'],url=source['url'],label=source['label'],source_item_id=r['source_item_id'])]
    for quotes, supports in [(a['action']['evidence'], ['title','description']), (d['evidence'], ['deadline'])]:
        for q in quotes:
            key=(q['part_id'],q['quote'])
            if key not in by_quote:
                origin=context.get(q['part_id'])
                by_quote[key]=dict(input_id=origin['input_id'] if origin else r['input_id'],
                    field=origin['part_id'] if origin else q['part_id'],quote=q['quote'],supports=[])
                evidence.append(by_quote[key])
                if origin and not any(s['input_id']==origin['input_id'] for s in sources):
                    sources.append(dict(input_id=origin['input_id'],platform=r['platform'],url=origin['source_url'],
                                        label=origin['source_label'],source_item_id=None))
            by_quote[key]['supports']=list(dict.fromkeys(by_quote[key]['supports']+supports))
    return dict(candidate_id=a['candidate_id'], input_id=r['input_id'], title=teaching_display_title(decision, entry, single),
        content_type=decision.get('content_type', 'task'),
        description=decision['description'], course_or_project=source['course_or_project'],
        course_basis='provided' if source['course_or_project'] else 'unknown',
        notice_type=decision['notice_type'], target_reference=decision['target']['quote'] if decision['target'] else None, prerequisites=[],
        deadline=dict(kind='deadline', status='inferred' if inferred else 'explicit' if known else 'not_provided' if d['derivation']=='not_provided' else 'unknown',
            value=d['value'] if known else None, precision=d['precision'] if known else 'unknown',
            timezone=r['timezone'], alternatives=[],
            raw=d['evidence'][0]['quote'] if d['evidence'] else None,
            basis='依据原文与课程时间信息推定日期；具体依据见证据。' if inferred else '教学网正文及课程上下文' if known else '原文未提供截止要求。' if d['derivation']=='not_provided' else '请查看原文中的截止要求。'),
        needs_review=decision['recommendation']!='task', review_reasons=decision['review_reasons'],
        evidence=evidence, sources=sources)


def result_view(request, result):
    tasks, rows, errors = [], [], []
    model_routing = result.get('classification_mode') in CLASSIFICATION_MODES
    for entry, row in zip(request['records'], result['record_results']):
        # Viewing a stored result must not reclassify it or change user decisions.
        decisions=row['decisions']
        visible = [d for d in decisions if d['recommendation'] != 'filtered']
        cards = [candidate_view(d, entry, model_routing=model_routing, single=len(visible)==1) for d in visible]
        tasks.extend(cards)
        warnings = list(row['warnings'])
        warnings.extend('history_filtered:'+str(d['filter_reason']) for d in decisions if d['recommendation']=='filtered')
        if row['status']=='no_tasks': warnings.append('no_action:未发现行动要求')
        failed = row['status']=='failed'
        rows.append(dict(input_id=row['input_id'], status='failed' if failed else 'success' if cards else 'no_tasks',
            task_ids=[c['candidate_id'] for c in cards], warnings=warnings))
        if failed:
            failure = row['error']
            errors.append(dict(input_id=row['input_id'], **{k:failure[k] for k in
                ('code','message','retryable','failure','diagnostic','diagnostic_id') if k in failure}))
    status=result['status']
    if any(row['status']=='incomplete' for row in result['record_results']) and recognition_finished(result):
        status='success' if tasks else 'no_tasks'
    return dict(contract_version=VIEW, request_id=request['request_id'], status=status,
        record_results=rows, tasks=tasks, errors=errors)


class CheckedCaptures:
    """Validate the complete crawler output once, including unselected records."""

    def __init__(self, batches, *, input_ids=None):
        self.batches = []
        for batch in batches:
            wrapped = batch.get('contract_version') == 'teaching-capture/0.1'
            if wrapped:
                check_capture(batch)
            else:
                check_request(batch)
                if any('platform_item' in entry for entry in batch['records']):
                    raise ValueError('platform facts require the authenticated capture envelope')
            if input_ids is not None:
                request = batch['request'] if wrapped else batch
                records = [e for e in request['records'] if e['record']['input_id'] in input_ids]
                if not records:
                    continue
                selected = dict(request, records=records)
                batch = dict(batch, request=selected) if wrapped else selected
            self.batches.append(batch)

    def __iter__(self):
        return iter(self.batches)


def register(db, uid, username, requests, *, assets=None):
    """Only call for the authenticated crawler output, never for browser JSON."""
    if not isinstance(requests, CheckedCaptures):
        requests = CheckedCaptures(requests)
    pending, seen, reused = [], set(), set()
    total = skipped = 0
    account_id = account(username)
    retired = False
    if not db.in_transaction: db.execute('BEGIN IMMEDIATE')
    for batch in requests:
        assignment = None
        captured_state = batch.get('contract_version')=='teaching-capture/0.1'
        if captured_state:
            assignment = batch['assignment']; batch = batch['request']
        for entry in batch['records']:
            entry = deepcopy(entry); r = entry['record']
            if 'course_context' in r or any(ref['kind']=='course_context' for ref in r['references']):
                raise ValueError('course context is selected by the server, not the capture producer')
            if r['input_id'] in seen: continue
            seen.add(r['input_id']); total += 1
            previous_state = submission.source_state(db,uid,account_id,r['input_id'])
            observation = assignment if assignment is not None else {'state':'unknown'} if captured_state else None
            if entry.get('platform_item', {}).get('submitted') and (not assignment or assignment['state'] == 'unknown'):
                observation = dict(state='submitted', basis='gradebook_submitted')
            if submission.stale(previous_state,r,observation):
                skipped += 1
                continue
            teaching_identity.record_gradebook_link(db, uid, account_id, entry)
            files = [] if teaching_platform.page_only(entry) else (assets or {}).get(r['input_id'],[])
            digest = teaching_identity.source_digest(entry, assignment, files)
            row = db.execute('SELECT * FROM teaching_sources WHERE user_id=? AND account=? AND input_id=?',
                (uid, account_id, r['input_id'])).fetchone()
            # Upgrade old fingerprints using their original capture and bytes,
            # without needlessly re-running successful recognition on deployment.
            previous_digest = None
            previous_request = None
            if row and row['digest'] != digest:
                previous_request = json.loads(row['request'])
                old = previous_request['records'][0]
                upgrading_page = 'page_attachments' in entry and 'page_attachments' not in old
                old_files = db.execute('''SELECT ref_id,sha256,mime_type FROM teaching_asset_refs
                    WHERE user_id=? AND account=? AND request_id=?''',(uid,account_id,row['request_id'])).fetchall() if files or upgrading_page else []
                adjusted, rebound = teaching_identity.reuse_capture_ids(old, entry, files, old_files)
                if teaching_identity.source_digest(adjusted, assignment, rebound) == row['digest']:
                    entry, files, digest = adjusted, rebound, row['digest']
                    r = entry['record']
                else:
                    if old.get('platform_item', {}).get('gradebook_id') and row['digest'] == teaching_identity.source_digest(
                            old, assignment, old_files, include_legacy_gradebook_id=True):
                        previous_digest = teaching_identity.source_digest(old, assignment, old_files)
                    legacy = deepcopy(old)
                    for key in ('collected_at','snapshot_id'): legacy['record'].pop(key)
                    legacy_material = dict(entry=legacy,assignment=assignment) if assignment else legacy
                    if old_files: legacy_material = dict(source=legacy_material,assets=teaching_assets.identity(old_files))
                    if row['digest']==hashlib.sha256(canonical(legacy_material)).hexdigest():
                        previous_digest = teaching_identity.source_digest(old, assignment, old_files)
                    if upgrading_page and (previous_digest is not None or
                            row['digest'] == teaching_identity.source_digest(old, assignment, old_files)):
                        # Project the old snapshot onto the new page-only format.
                        # Keep the stored request intact for its original IDs.
                        old_page = deepcopy(old)
                        teaching_platform.use_page_evidence(old_page)
                        projection = deepcopy(entry)
                        for link in projection['page_attachments']:
                            link['url'] = None  # The legacy ref_id already binds the original URL.
                        if teaching_identity.source_digest(old_page, assignment, []) == teaching_identity.source_digest(projection, assignment, []):
                            previous_digest = digest
            if row and (row['digest']==digest or previous_digest==digest):
                request = previous_request or json.loads(row['request'])
                if 'page_attachments' in entry and 'page_attachments' not in request['records'][0]:
                    upgraded = deepcopy(entry)
                    for key in ('snapshot_id', 'collected_at'):
                        upgraded['record'][key] = request['records'][0]['record'][key]
                    request['records'] = [upgraded]
                    # With no course references the only old dependency was the file reader.
                    if not teaching_platform.course_references(entry):
                        course_context.remember(db,uid,account_id,entry,[])
                    db.execute('UPDATE teaching_sources SET digest=?,request=? WHERE user_id=? AND account=? AND input_id=?',
                               (digest,json.dumps(request),uid,account_id,r['input_id']))
                elif previous_digest == digest and row['digest'] != digest:
                    db.execute('UPDATE teaching_sources SET digest=? WHERE user_id=? AND account=? AND input_id=?',
                               (digest,uid,account_id,r['input_id']))
            else:
                retired |= row is not None
                r['snapshot_id'] = 'snapshot:'+secrets.token_hex(16)
                request = dict(contract_version='0.4', request_id='teaching:'+secrets.token_hex(16), records=[entry])
                db.execute('INSERT INTO teaching_sources VALUES(?,?,?,?,?,?) ON CONFLICT(user_id,account,input_id) DO UPDATE SET digest=excluded.digest,request_id=excluded.request_id,request=excluded.request',
                    (uid, account_id, r['input_id'], digest, request['request_id'], json.dumps(request)))
            # A capture without verified files cannot add retained bytes. Defer
            # reclaiming retired snapshots until the next quota check or batch end.
            recovered_files = False
            if files:
                same = row and request['request_id'] == row['request_id']
                if same:
                    attempted = teaching_assets.attempted_identity(db, uid, account_id, request['request_id'])
                    retained = teaching_assets.retained_identity(db, uid, account_id, request['request_id'])
                if not same or set(teaching_assets.identity(files)) != retained:
                    teaching_assets.store(db, uid, account_id, request['request_id'], files)
                    retired = False  # store prunes before applying the quota
                    if same:
                        before = retained if attempted is None else attempted
                        recovered_files = bool(teaching_assets.retained_identity(db, uid, account_id, request['request_id']) - before)
                elif attempted is not None:
                    recovered_files = bool(retained - attempted)
            if recovered_files:
                # Captured bytes were known but not retained (e.g. quota). Their
                # arrival is new recognition input even though the source digest
                # is unchanged. Advance the snapshot, preserving prior results
                # and decisions; late attempts on the old snapshot must not win.
                old_request_id=request['request_id']
                request=deepcopy(request)
                request['request_id']='teaching:'+secrets.token_hex(16)
                request['records'][0]['record']['snapshot_id']='snapshot:'+secrets.token_hex(16)
                db.execute('UPDATE teaching_sources SET request_id=?,request=? WHERE user_id=? AND account=? AND input_id=?',
                    (request['request_id'],json.dumps(request),uid,account_id,r['input_id']))
                teaching_assets.rebind(db,uid,account_id,old_request_id,request['request_id'])
            state = submission.observe(db,uid,account_id,r,request['request_id'],observation,
                                       old_request_id=row['request_id'] if row else None,source=entry['source'],
                                       assets=teaching_assets.identity(files))
            submission.observe_linked_status(db, uid, account_id, entry, observation, state)
            course_context.index(db,uid,account_id,request['records'][0]['record'])
            if submission.skip_model(state):
                reused.add(request['request_id'])
                continue
            stored = db.execute('SELECT result,demo FROM recognition_batches WHERE user_id=? AND request_id=?',
                (uid,request['request_id'])).fetchone()
            output = json.loads(stored['result']) if stored else None
            if output and reusable(output,entry):
                reused.add(request['request_id'])
            else: pending.append(request_view(request))
    if retired:
        teaching_assets.prune(db, uid)
    teaching_identity.retire_covered_gradebook(db, uid, account_id)
    for old,current in course_context.refresh_dependents(db,uid,account_id):
        pending=[p for p in pending if p['request_id']!=old]
        state=submission.source_state(db,uid,account_id,current['records'][0]['record']['input_id'])
        if not submission.skip_model(state):
            reused.discard(old)
            pending.append(request_view(current))
    skipped += len(reused)
    # Dependencies are captured when recognition actually starts, after every
    # source in this sync has been registered; capture order is irrelevant.
    return dict(requests=pending, summary=dict(total=max(total,skipped+len(pending)), skipped=skipped, pending=len(pending)))


def resolve_snapshot(db, uid, request_id, ApiError):
    cred = db.execute('SELECT username FROM source_credentials WHERE user_id=?',(uid,)).fetchone()
    row = db.execute('SELECT request FROM teaching_sources WHERE user_id=? AND account=? AND request_id=?',
        (uid, account(cred['username']), request_id)).fetchone() if cred else None
    if not row: raise ApiError(409,'教学网来源已变化或凭据已移除，请重新同步')
    submission.guard_model(db,uid,request_id,ApiError)
    return json.loads(row['request'])


def recognize(request, ApiError, **attachments):
    entry, = request['records']
    if teaching_platform.page_only(entry):
        teaching_platform.use_page_evidence(entry)
    if teaching_platform.route(entry) == 'platform':
        return teaching_platform.classify(request)
    return _extract(request, ApiError, **attachments)


def _extract(request, ApiError, *, files=(), save_cache=None, prepare_context=None):
    entry, = request['records']
    try:
        options = model_experiment.options(live_options(model_env_path(ROOT)))
        if not options['key'].strip() or options['provider']!='qiniu': raise ValueError()
        # Qiniu's DeepSeek defaults to thinking; it can exhaust all 8192 tokens
        # before producing JSON. Keep the bounded extraction call non-thinking.
        settings = Settings(mode='real', model=options['model'], endpoint=options['endpoint'], timeout_seconds=90, max_retries=0,
                            thinking_mode='disabled' if options['model'].startswith('deepseek/') else None)
        policy = teaching_policy_manifest(settings)
    except (OSError,ValueError,KeyError,TypeError):
        error = ApiError(503,'教学网识别配置不可用，请检查当前环境的七牛云模型配置并重启后端')
        error.code = 'model_configuration'
        raise error from None
    client = operations.observe_chat(ChatClient(options['key']))
    diagnostics.event('configuration',model=settings.model,timeout_seconds=settings.timeout_seconds)
    def check_active():
        if disconnected(): raise ApiError(409,'识别已停止或来源已变化，已读附件进度保留。')
    if not teaching_platform.page_only(entry):
        teaching_assets.enrich(request,files,client,settings,save_cache,guard=check_active)
    if prepare_context:
        prepare_context(request,client,settings,check_active)
    check_active()
    with operations.span('recognition') as observation:
        result = process_teaching_request(request, client=client, settings=settings,
            verified_snapshot_digests={snapshot_digest(e) for e in request['records']},
            budget_seconds=90,diagnostic_event=diagnostics.event)
        if not recognition_finished(result):
            code=next((row['error']['code'] for row in result['record_results'] if row.get('error')),'upstream_error')
            observation.update(result='failed',code=code if code in operations.CODES else 'upstream_error')
    return result, policy


def attachment_context(db, uid, request_id):
    """Resolve receipts under the current source account; cache writes use their own short connection."""
    import sqlite3
    from contextlib import closing
    cred = db.execute('SELECT username FROM source_credentials WHERE user_id=?',(uid,)).fetchone()
    path = db.execute('PRAGMA database_list').fetchone()[2]
    def save_cache(asset,version,result):
        if not path: return  # In-memory tests need no durable cache.
        with closing(sqlite3.connect(path,timeout=30,factory=operations.TimedConnection)) as cache_db, cache_db:
            cache_db.execute('BEGIN IMMEDIATE')
            teaching_assets.save_read_cache(cache_db,uid,asset,version,result)
    if not cred: return {}
    acct=account(cred['username'])
    row=db.execute('SELECT request FROM teaching_sources WHERE user_id=? AND account=? AND request_id=?',
                   (uid,acct,request_id)).fetchone()
    if not row: return {}
    captured=json.loads(row[0])
    entry, = captured['records']
    selected=course_context.select(db,uid,acct,entry)
    if teaching_platform.page_only(entry):
        if not selected: return {}
        def prepare_pages(request,client,settings,guard):
            materials=[]
            for item in selected:
                guard()
                material=deepcopy(item['request'])
                teaching_platform.use_page_evidence(material['records'][0])
                materials.append(material)
            course_context.attach(request,materials)
        prepare_pages.selected=selected
        return dict(prepare_context=prepare_pages)
    files = teaching_assets.load(db,uid,acct,request_id)
    def load_files(item):
        if not path: return teaching_assets.load(db,uid,acct,item['request']['request_id'])
        with closing(sqlite3.connect(path,timeout=30)) as current_db:
            current_db.row_factory=sqlite3.Row
            row=current_db.execute('SELECT request_id,digest FROM teaching_sources WHERE user_id=? AND account=? AND input_id=?',
                                   (uid,acct,item['request']['records'][0]['record']['input_id'])).fetchone()
            return teaching_assets.load(current_db,uid,acct,row['request_id']) if row and row['digest']==item['digest'] else []
    # Read metadata before the caller closes the snapshot (e.g. reprocessing).
    # Unretained references need no shared reader lock.
    for item in selected:
        retained = teaching_assets.retained_identity(db, uid, acct, item['request']['request_id'])
        item['available_refs'] = {ref for ref, _, _ in retained}
    def prepare_context(request,client,settings,guard):
        def read_token(item,references):
            options=dict(references=references,observed=item.get('observed_receipts',()))
            if not path: return course_context.readiness(db,uid,acct,item['request']['request_id'],**options)
            with closing(sqlite3.connect(path,timeout=30)) as current_db:
                return course_context.readiness(current_db,uid,acct,item['request']['request_id'],**options)
        def load_cached(item,version):
            if not path: return teaching_assets.load_cached(db,uid,acct,item['request']['request_id'],version)
            with closing(sqlite3.connect(path,timeout=30)) as current_db:
                return teaching_assets.load_cached(current_db,uid,acct,item['request']['request_id'],version)
        course_context.prepare(request,selected,load_files,client,settings,save_cache,guard,read_token=read_token,load_cached=load_cached)
    prepare_context.selected=selected
    # Preserve compatibility for callers without a captured course/semester.
    if not selected:
        return dict(files=files,save_cache=save_cache) if files else {}
    return dict(files=files,save_cache=save_cache,prepare_context=prepare_context)


def validate_current_result(request, result, policy, ApiError):
    try:
        if result.get('classification_mode') not in CLASSIFICATION_MODES: raise ValueError()
        validate_teaching_result(request,result,verified_snapshot_digests={snapshot_digest(e) for e in request['records']})
        if not policy or result['policy_version']!=policy['version']: raise ValueError()
    except Exception as cause:
        from ddl_text import diagnostics as trace
        trace.failure(cause,stage='result_validation',reason='result_contract')
        error=ApiError(502,'教学网结果未通过证据和版本校验，未保存候选')
        error.code='invalid_agent_output'
        error.diagnostic='result_contract'
        raise error from None


def run(db, uid, body, retry, ApiError, *, guard=None, diagnostic_attempt=None, updated_tasks=None):
    import recognition
    if set(body)!={'contract_version','request_id'} or body['contract_version']!=RUN or not isinstance(body['request_id'],str) or len(body['request_id'])>256:
        raise ApiError(400,'教学网运行请求仅接受服务器返回的 request_id')
    if guard: guard(db)
    request = resolve_snapshot(db,uid,body['request_id'],ApiError)
    previous = db.execute('SELECT result FROM recognition_batches WHERE user_id=? AND request_id=?',(uid,request['request_id'])).fetchone()
    if previous and (not retry or reusable(json.loads(previous['result']),request['records'][0])):
        operations.emit('outcome',code='cache_hit')
        return
    if previous:operations.emit('outcome',code='retry')
    captured = deepcopy(request)
    control_token = submission.controls.token(db,uid,request['request_id'])
    cred=db.execute('SELECT username FROM source_credentials WHERE user_id=?',(uid,)).fetchone()
    acct=account(cred['username'])
    context_revision=course_context.catalog_revision(db,uid,acct,captured['records'][0])
    platform_only = teaching_platform.route(captured['records'][0]) == 'platform'
    attachments = {} if platform_only else attachment_context(db,uid,request['request_id'])
    context_selection=getattr(attachments.get('prepare_context'),'selected',None)
    if context_selection is None: context_selection=course_context.select(db,uid,acct,captured['records'][0])
    needs_slot = not platform_only
    if needs_slot and not recognition._ACTIVE.acquire():
        with diagnostics.capture(db,uid,request['request_id']):
            error=ApiError(503,WAIT_ERROR)
            error.code,error.diagnostic='agent_unavailable','model_busy'
            raise error
    try:
        if guard: guard(db)
        with diagnostics.capture(db,uid,request['request_id']) as attempt:
            if diagnostic_attempt is not None and attempt is not None:
                diagnostic_attempt['id'] = attempt['attempt_id']
            (result, policy), exposure = model_experiment.run(db,uid,'teaching',recognize,request,ApiError,**attachments)
            diagnostics.stamp(result)
            for outcome in result['record_results']:
                failure = outcome.get('error') or {}
                diagnostics.event('result',status=outcome['status'],code=failure.get('code'),schema=failure.get('diagnostic'))
            with operations.span('validation'):validate_current_result(request,result,policy,ApiError)
            saving=time.monotonic()
            db.execute('BEGIN IMMEDIATE')
            if guard: guard(db)
            if resolve_snapshot(db,uid,request['request_id'],ApiError)!=captured: raise ApiError(409,'来源在识别期间发生变化，请重新同步')
            if (not course_context.current(db,uid,acct,context_selection)
                    or course_context.catalog_revision(db,uid,acct,captured['records'][0])!=context_revision):
                raise ApiError(409,'课程资料在识别期间发生变化，请重新同步')
            if submission.controls.token(db,uid,request['request_id'])!=control_token: raise ApiError(409,'作业关联在识别期间发生变化，请重新同步')
            now = db.execute('SELECT result FROM recognition_batches WHERE user_id=? AND request_id=?',(uid,request['request_id'])).fetchone()
            if now and (not previous or now['result']!=previous['result']):
                # The stored result belongs to the competing attempt, not this one.
                # Without its exact ID, omit diagnostics rather than misattribute it.
                if diagnostic_attempt is not None: diagnostic_attempt.clear()
                return
            # Every stored teaching request is a single record. Failed/incomplete attempts have no cards.
            attempt_id = attempt['attempt_id'] if attempt is not None else None
            if previous:
                db.execute('UPDATE recognition_batches SET result=?,request=?,fingerprint=?,attempt_id=? WHERE user_id=? AND request_id=?',
                    (json.dumps(result),json.dumps(request),hashlib.sha256(canonical(request)).hexdigest(),attempt_id,uid,request['request_id']))
            else:
                db.execute('INSERT INTO recognition_batches VALUES(?,?,?,?,?,0,?)',(uid,request['request_id'],hashlib.sha256(canonical(request)).hexdigest(),json.dumps(request),json.dumps(result),attempt_id))
            cred=db.execute('SELECT username FROM source_credentials WHERE user_id=?',(uid,)).fetchone()
            used_files = teaching_assets.load(db,uid,acct,request['request_id']) if platform_only and not teaching_platform.page_only(captured['records'][0]) else attachments.get('files',[])
            teaching_assets.remember_inputs(db,uid,account(cred['username']),request['request_id'],used_files)
            course_context.remember(db,uid,acct,captured['records'][0],context_selection,
                references=request['records'][0]['record']['references'],files=used_files)
            unchanged = teaching_identity.reuse_unchanged_result(db,uid,request['request_id'],result)
            if result['status'] in ('success','no_tasks') and not unchanged:
                teaching_identity.supersede_unhandled(db,uid,request['request_id'],captured['records'][0]['record']['snapshot_id'])
            cards = [] if unchanged else teaching_identity.protect_source_changes(db,uid,request['request_id'],result_view(request,result)['tasks'])
            for card in cards:
                db.execute('INSERT INTO recognition_candidates(id,user_id,request_id,candidate,feedback_receipt) VALUES(?,?,?,?,?)',
                    (secrets.token_hex(16),uid,request['request_id'],json.dumps(card),exposure))
            submission.bind_recognition(db,uid,captured,result,teaching_assets.identity(used_files))
            for saved in db.execute("SELECT id,candidate FROM recognition_candidates WHERE user_id=? AND request_id=? AND state='pending'",
                                    (uid,request['request_id'])).fetchall():
                card = submission.decorate(db,uid,request['request_id'],json.loads(saved['candidate']))
                db.execute('UPDATE recognition_candidates SET candidate=? WHERE id=?',(json.dumps(card),saved['id']))
            db.execute('INSERT INTO recognition_record_policies VALUES(?,?,?,?) ON CONFLICT(user_id,request_id,input_id) DO UPDATE SET policy=excluded.policy',
                (uid,request['request_id'],request['records'][0]['record']['input_id'],json.dumps(policy)))
            if captured['records'][0].get('platform_item', {}).get('kind') in ('gradebook_assignment', 'native_assignment', 'listed_assignment'):
                teaching_identity.retire_covered_gradebook(db, uid, acct)
            submission.controls.refresh_request(db,uid,request['request_id'])
            if updated_tasks is not None:
                import source_sync
                before = source_sync.task_snapshot(db, uid)
            published = recognition.publish_results(db, uid, request, ApiError)
            if updated_tasks is not None:
                updated_tasks.extend(source_sync.task_updates(before, source_sync.task_snapshot(db, uid)))
            model_experiment.accept(db,exposure,result['status'])
            operations.emit('save',(time.monotonic()-saving)*1000)
            for row in result['record_results']:
                code=(row.get('error') or {}).get('code') or ('succeeded' if row['status']=='success' else row['status'])
                if code in operations.CODES:operations.after_commit(db,'outcome',code=code,result='failed' if row['status']=='failed' else 'ok')
                filtered=sum(decision.get('recommendation')=='filtered' for decision in row.get('decisions',[]))
                if filtered:operations.after_commit(db,'outcome',code='filtered',quantity=filtered)
        return published
    finally:
        if needs_slot: recognition._ACTIVE.release()
