"""Deterministic source revisions and conservative protection of handled work."""
from copy import deepcopy
import hashlib
import json
from urllib.parse import urlsplit

from contracts.teaching_io import canonical

CHANGED_SOURCE_REVIEW = '此来源已有任务或处理记录；内容已变化，请核对后更新已有任务或确认新增，避免重复加入。'


def upgrade_pending_candidates(db):
    """Upgrade only the old source-change guard, never user resolutions.

    A successful source is skipped on later syncs, so this cannot wait for a
    rerun. Keep IDs/versions unchanged: only expose the already promised manual
    update option. Both the marker and authenticated source lineage must match.
    """
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='recognition_candidates'").fetchone():
        return
    rows = db.execute('''SELECT id,candidate FROM recognition_candidates c
        WHERE c.state='pending' AND c.resolution IS NULL AND EXISTS (
            SELECT 1 FROM teaching_submission_requests current
            JOIN teaching_submission_requests old ON old.user_id=current.user_id
                AND old.account=current.account AND old.input_id=current.input_id
            JOIN recognition_candidates prior ON prior.user_id=old.user_id AND prior.request_id=old.request_id
            WHERE current.user_id=c.user_id AND current.request_id=c.request_id
                AND old.request_id<>current.request_id)''').fetchall()
    for cid, value in rows:
        card = json.loads(value)
        if (card.get('notice_type') == 'create' and card.get('needs_review') is True
                and CHANGED_SOURCE_REVIEW in card.get('review_reasons', [])):
            card['notice_type'] = 'uncertain'
            db.execute('UPDATE recognition_candidates SET candidate=? WHERE id=?', (json.dumps(card), cid))


def source_digest(entry, assignment, files):
    stable = deepcopy(entry)
    record = stable['record']
    for key in ('collected_at', 'snapshot_id'):
        record.pop(key, None)
    assets = {a['ref_id']: (a['sha256'], a['mime_type']) for a in files}
    for ref in record['references']:
        if ref['ref_id'] in assets:
            # The authenticated bytes define the document, not a transient
            # parser failure or a varying transcript of those same bytes.
            ref.pop('text', None)
            ref.pop('read_state', None)
            ref['file_identity'] = assets[ref['ref_id']]
    record['references'].sort(key=lambda r: r['ref_id'])
    material = dict(entry=stable, assignment=assignment)
    return hashlib.sha256(canonical(material)).hexdigest()


def reuse_capture_ids(old, entry, files, previous_files):
    """Normalize transport-only differences before comparing the complete digest.

    Crawler reference IDs hash a download URL and list position. Bind a new ID
    to the stored one only for the same verified bytes, type, role and label.
    Never infer the identity of an unread link from its title.
    """
    adjusted = deepcopy(entry)
    old_url, url = old['source'].get('url'), entry['source'].get('url')
    if old_url and url and old_url != url:
        def navigation(value):
            parts = urlsplit(value)
            # Only the display URL may change parameter order. Duplicate keys
            # can be order-sensitive, so leave those URLs untouched.
            params = parts.query.split('&')
            if len({p.partition('=')[0] for p in params}) != len(params):
                return value
            return parts._replace(query='&'.join(sorted(params)))
        if navigation(old_url) == navigation(url):
            adjusted['source']['url'] = old_url

    def keys(record, assets):
        refs = {r['ref_id']: r for r in record['references']}
        result = {}
        for asset in assets:
            ref = refs.get(asset['ref_id'])
            if ref:
                key = (ref['kind'], ref['label'], asset['sha256'], asset['mime_type'])
                result.setdefault(key, []).append(ref['ref_id'])
        return result

    saved = keys(old['record'], previous_files)
    current = keys(entry['record'], files)
    ids = {new: before for key, values in current.items() if len(values) == len(saved.get(key, []))
           for new, before in zip(sorted(values), sorted(saved[key]))}
    for ref in adjusted['record']['references']:
        ref['ref_id'] = ids.get(ref['ref_id'], ref['ref_id'])
    return adjusted, [dict(a, ref_id=ids.get(a['ref_id'], a['ref_id'])) for a in files]


def protect_source_changes(db, uid, request_id, cards):
    """Do not use index-based model candidate IDs as cross-version task IDs.

    Genuine new actions remain reviewable. Existing tasks, manual edits,
    completion and deletion decisions are never overwritten or resurrected.
    The authenticated account/source binding prevents cross-account matches.
    """
    previous = db.execute('''SELECT 1 FROM teaching_submission_requests current
        JOIN teaching_submission_requests old ON old.user_id=current.user_id
          AND old.account=current.account AND old.input_id=current.input_id
        JOIN recognition_candidates c ON c.user_id=old.user_id AND c.request_id=old.request_id
        WHERE current.user_id=? AND current.request_id=? AND old.request_id<>current.request_id
        LIMIT 1''', (uid, request_id)).fetchone()
    if previous:
        for card in cards:
            if card['notice_type'] == 'create':
                card['notice_type'] = 'uncertain'
                card['needs_review'] = True
                card['review_reasons'] = list(dict.fromkeys(card['review_reasons'] + [CHANGED_SOURCE_REVIEW]))
    return cards


def reuse_unchanged_result(db, uid, request_id, result):
    """Reuse processing only when the latest verified source result is equal.

    Ignore retrieval context and per-attempt candidate IDs, NOT evidence,
    deadlines, decisions, titles, descriptions, or primary attachment text.
    Compare a multiset so model output order is never a cross-version identity.
    No task/candidate state is mutated, including manual/deleted/ignored work.
    """
    prior = db.execute('''SELECT b.result FROM recognition_batches b
        WHERE b.user_id=? AND b.request_id<>? AND EXISTS (
          SELECT 1 FROM teaching_submission_requests current
          JOIN teaching_submission_requests old ON old.user_id=current.user_id
            AND old.account=current.account AND old.input_id=current.input_id
          WHERE current.user_id=b.user_id AND current.request_id=? AND old.request_id=b.request_id)
        ORDER BY b.rowid DESC LIMIT 1''', (uid, request_id, request_id)).fetchone()
    if not prior or result.get('status') not in ('success', 'no_tasks'): return False
    old = json.loads(prior[0])
    if old.get('status') not in ('success', 'no_tasks'): return False

    return decision_proof(old) == decision_proof(result)


def decision_proof(value):
    rows = []
    for raw in value['record_results']:
        row = deepcopy(raw)
        decisions = row.pop('decisions')
        normalized = []
        for d in decisions:
            record = d['pair']['record']
            record.pop('course_context', None)
            record['references'] = [r for r in record['references'] if r['kind'] != 'course_context']
            d['pair']['assessment'].pop('candidate_id', None)
            normalized.append(canonical(d))
        row['decisions'] = [json.loads(d) for d in sorted(normalized)]
        rows.append(canonical(row))
    return sorted(rows)


def supersede_unhandled(db, uid, request_id, snapshot_id):
    """A context-only revision replaces untouched proposals of the same capture."""
    import submission_runtime as controls
    rows=db.execute('''SELECT c.*,b.request AS old_request FROM teaching_submission_requests current
        JOIN teaching_submission_requests old ON old.user_id=current.user_id
            AND old.account=current.account AND old.input_id=current.input_id
        JOIN recognition_candidates c ON c.user_id=old.user_id AND c.request_id=old.request_id
        JOIN recognition_batches b ON b.user_id=c.user_id AND b.request_id=c.request_id
        WHERE current.user_id=? AND current.request_id=? AND old.request_id<>current.request_id
            AND c.state='pending' AND c.version=1 AND c.resolution IS NULL''',(uid,request_id)).fetchall()
    protected=controls.manually_controlled_candidates(db,uid,rows)
    for row in rows:
        original=json.loads(row['old_request'])
        same=any(e.get('record',{}).get('snapshot_id')==snapshot_id for e in original.get('records',[]))
        if same and row['id'] not in protected:
            db.execute("DELETE FROM recognition_candidates WHERE id=? AND user_id=? AND state='pending' AND version=1 AND resolution IS NULL",(row['id'],uid))
