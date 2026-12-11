"""Account-bound native status and explicit submission action controls."""
import json
import submission_runtime as controls
from datetime import datetime, timezone

SCOPE_REVIEW = '原生作业显示已提交，但尚未明确对应哪些行动，请核对后决定是否保留。'
STATUS_REVIEW = '该作业曾显示已提交，提交状态发生变化；来源核对状态尚未明确解除。'


def initialize(db):
    controls.initialize(db)
    db.executescript('''
    CREATE TABLE IF NOT EXISTS teaching_submission_sources(
        user_id TEXT NOT NULL, account TEXT NOT NULL, input_id TEXT NOT NULL,
        state TEXT NOT NULL, observed_at TEXT NOT NULL, review_pending INTEGER NOT NULL,
        PRIMARY KEY(user_id,account,input_id));
    CREATE TABLE IF NOT EXISTS teaching_submission_requests(
        user_id TEXT NOT NULL, account TEXT NOT NULL, request_id TEXT NOT NULL, input_id TEXT NOT NULL,
        PRIMARY KEY(user_id,account,request_id));
    CREATE TABLE IF NOT EXISTS teaching_submission_recoveries(
        candidate_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,
        previous_resolution TEXT NOT NULL,recovered_at TEXT NOT NULL);
    ''')
    # Recover only this draft's automatic whole-source withdrawals. Keep the
    # original reason in an audit row and never reopen a user's ignore/delete.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recognition_candidates'").fetchone():
        return
    for row in db.execute('''SELECT c.* FROM recognition_candidates c
        WHERE c.state='ignored' AND c.resolution IS NOT NULL
        AND NOT EXISTS(SELECT 1 FROM teaching_submission_recoveries a WHERE a.candidate_id=c.id)''').fetchall():
        try: reason = json.loads(row['resolution'])
        except (ValueError,TypeError): continue
        if not isinstance(reason,dict) or reason.get('action')!='source_submitted': continue
        bound = db.execute('''SELECT 1 FROM teaching_submission_requests
            WHERE user_id=? AND request_id=? AND input_id=?''',
            (row['user_id'],row['request_id'],reason.get('input_id'))).fetchone()
        if not bound: continue
        db.execute('INSERT INTO teaching_submission_recoveries VALUES(?,?,?,?)',
            (row['id'],row['user_id'],row['resolution'],datetime.now(timezone.utc).isoformat()))
        db.execute("UPDATE recognition_candidates SET state='pending',version=version+1,resolution=NULL WHERE id=?",
                   (row['id'],))


def source_state(db, uid, account, input_id):
    row=db.execute('SELECT * FROM teaching_submission_sources WHERE user_id=? AND account=? AND input_id=?',
                      (uid,account,input_id)).fetchone()
    if not row:return None
    state=dict(row);control=controls.find(db,uid,account,input_id)
    state['scope']=json.loads(control['detail'])['observation']['scope'] if control else 'unknown'
    return state


def stale(previous, record, assignment):
    if not previous or not assignment: return False
    old = datetime.fromisoformat(previous['observed_at'].replace('Z','+00:00'))
    new = datetime.fromisoformat(record['collected_at'].replace('Z','+00:00'))
    return new < old or (new == old and assignment['state'] != previous['state'])


def observe(db, uid, account, record, request_id, assignment, old_request_id=None, source=None, assets=()):
    # Bind only versions actually registered under this campus account. Do not
    # guess the account of older batches from their title/course/input alone.
    for rid in (old_request_id, request_id):
        if rid:
            db.execute('INSERT OR IGNORE INTO teaching_submission_requests VALUES(?,?,?,?)',
                       (uid,account,rid,record['input_id']))
    previous = source_state(db,uid,account,record['input_id'])
    if assignment:
        review = bool(previous and (previous['review_pending'] or
                      previous['state']=='submitted' and assignment['state']!='submitted'))
        db.execute('''INSERT INTO teaching_submission_sources VALUES(?,?,?,?,?,?)
            ON CONFLICT(user_id,account,input_id) DO UPDATE SET state=excluded.state,
            observed_at=excluded.observed_at,review_pending=excluded.review_pending''',
            (uid,account,record['input_id'],assignment['state'],record['collected_at'],int(review)))
        controls.observe(db,uid,account,record,assignment,previous,source=source,assets=assets)
    return source_state(db,uid,account,record['input_id'])


def for_request(db, uid, request_id):
    # Credential removal/switching invalidates this lookup, never granting trust
    # to a same-named assignment belonging to another account.
    from teaching import account
    cred=db.execute('SELECT username FROM source_credentials WHERE user_id=?',(uid,)).fetchone()
    if not cred: return None
    row=db.execute('''SELECT s.* FROM teaching_submission_requests r JOIN teaching_submission_sources s
        ON s.user_id=r.user_id AND s.account=r.account AND s.input_id=r.input_id
        WHERE r.user_id=? AND r.account=? AND r.request_id=?''',
        (uid,account(cred['username']),request_id)).fetchone()
    return source_state(db,uid,row['account'],row['input_id']) if row else None


def history_states(db, uid):
    """Read live status for visible receipts only under the current campus account."""
    acct = controls.current_account(db, uid)
    if not acct:
        return {}
    rows = db.execute("""SELECT r.request_id,s.state,s.review_pending,
            coalesce(json_extract(c.detail,'$.observation.scope'),'unknown') AS scope
        FROM teaching_submission_requests r
        JOIN teaching_submission_sources s USING(user_id,account,input_id)
        LEFT JOIN submission_controls c USING(user_id,account,input_id)
        JOIN recognition_batches b ON b.user_id=r.user_id AND b.request_id=r.request_id
        LEFT JOIN recognition_import_records m ON m.user_id=r.user_id AND m.request_id=r.request_id
        WHERE r.user_id=? AND r.account=? AND coalesce(m.archived,0)=0""", (uid, acct))
    return {row['request_id']: dict(row) for row in rows}


def skip_model(state):
    # submission-policy/0.1: unknown scope is not enough to skip a model call;
    # review_pending, however, pauses all later calls until explicit resolution.
    return bool(state and (state['review_pending'] or state['state']=='submitted' and state.get('scope')=='submission_only'))


def review_reason(state):
    if state and state['review_pending']: return STATUS_REVIEW
    if state and state['state']=='submitted' and state.get('scope','unknown')=='unknown': return SCOPE_REVIEW
    return None


def guard_model(db, uid, request_id, ApiError):
    state=for_request(db,uid,request_id)
    if skip_model(state):
        raise ApiError(409,STATUS_REVIEW if state['review_pending'] else '该来源已明确关联为已提交作业，无需重复识别')
    return state


def guard_auto_apply(db, uid, request_id, ApiError):
    state=for_request(db,uid,request_id)
    reason=review_reason(state)
    if reason: raise ApiError(400,reason)
    return state


def decorate(db, uid, request_id, card):
    return decorate_card(for_request(db, uid, request_id), card)


def decorate_card(state, card):
    reason=review_reason(state)
    if reason:
        card['needs_review']=True
        card['review_reasons']=list(dict.fromkeys(card['review_reasons']+[reason]))
    return card


def project_result(db, uid, request_id, result):
    return project_cards(for_request(db, uid, request_id), result)


def project_cards(state, result):
    """Keep unknown/independent actions and failures visible; never erase a run."""
    reason=review_reason(state)
    if reason:
        code='submission_status_changed' if skip_model(state) else 'submission_scope_unknown'
        for card in result['tasks']:
            decorate_card(state, card)
        for row in result['record_results']:
            row['warnings']=list(dict.fromkeys(row['warnings']+[code+':'+reason]))
    return result


def bind_recognition(db, uid, captured, result, assets=()):
    """Bind action semantics to an authenticated native assignment, never titles.

    Model output can describe an action, but cannot supply submitted state or
    select another source/account. Existing user decisions always take precedence.
    """
    state = for_request(db, uid, captured['request_id'])
    if not state or state['state'] not in ('active','submitted') or state['review_pending']: return
    row = controls.find(db, uid, state['account'], state['input_id'])
    if not row: return
    try: detail, refs = controls.refresh(db, row)
    except controls.ActionLimitError:
        # Keep the full recognition result even when historic actions/tombstones
        # exceed the policy limit; an incomplete action list cannot authorize binding.
        detail = json.loads(row['detail'])
        detail['observation']['scope'] = 'unknown'
        detail['observation']['control_revision'] += 1
        controls.persist(db, row, detail)
        return
    obs = detail['observation']
    proposals = {d['pair']['assessment']['candidate_id']: d for r in result['record_results'] for d in r['decisions']}
    candidates = {c['id']: c for c in db.execute('''SELECT * FROM recognition_candidates
        WHERE user_id=? AND request_id=? AND state='pending' AND version=1 AND resolution IS NULL''',
        (uid,captured['request_id']))}
    changed = False
    for action in obs['actions']:
        candidate = candidates.get(refs.get(action['action_id']))
        if not candidate or action['relation'] != 'unknown': continue
        proposal = proposals.get(json.loads(candidate['candidate'])['candidate_id'], {})
        relation = proposal.get('submission_relation','unknown')
        if proposal.get('pair',{}).get('assessment',{}).get('action',{}).get('state') != 'supported': continue
        if relation == 'assignment_submission' and (proposal.get('content_type','task') != 'task' or proposal.get('notice_type') != 'create'): continue
        if relation not in ('assignment_submission','other'): continue
        action.update(relation=relation, link_basis='server_exact'); changed = True
    if not changed: return
    # Mixed scope keeps later changed content eligible for recognition. In
    # particular, a partially captured submission-history page is not a claim
    # that the entire source contains only submission actions.
    obs['scope'] = 'unknown' if any(a['relation']=='unknown' and a['decision'] not in ('ignored','deleted') for a in obs['actions']) else 'mixed'
    obs['control_revision'] += 1
    controls.persist(db,row,detail)
    entry = captured['records'][0]
    controls.observe(db,uid,state['account'],entry['record'],dict(state=state['state']),state,
                     source=entry['source'],assets=assets)
