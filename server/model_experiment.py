"""Opt-in account-level model comparison. Persist metadata, never task content."""
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextvars import ContextVar

from ddl_text.chat_client import ChatClient
from ddl_text.codex_client import validate_endpoint, validate_provider_endpoint
from server import operations

_current = ContextVar('model_experiment', default=None)
MODULES = {'text', 'teaching', 'decomposition', 'estimation'}
B_MODELS = {'google/gemini-3.1-flash-lite'}
ENDPOINTS = {'https://api.qnaigc.com/v1', 'https://api.modelink.ai/v1'}
RETENTION = 30 * 86400
BASELINE_FEEDBACK = "baseline-feedback"
GENERATED = ('success', 'no_tasks', 'partial_success', 'ready_to_plan', 'no_split', 'needs_clarification')
DIMENSION_DEFINITIONS = (
    dict(id='accuracy', label='信息准确性', description='核对日期、课程和提交要求等关键信息。'),
    dict(id='completeness', label='任务覆盖完整性', description='看是否漏掉重要待办、通知或限制条件。'),
    dict(id='relevance', label='结果相关性', description='看是否混入无关内容或原文未要求的待办。'),
    dict(id='readability', label='文本可读性', description='看标题和说明是否清晰、易读。'),
    dict(id='actionability', label='任务可执行性', description='看完是否知道要做什么、交什么或下一步怎么做。'),
    dict(id='planning', label='任务安排合理性', description='涉及拆解或规划时，判断步骤顺序、优先级和时间安排。'),
)
DIMENSION_IDS = {definition['id'] for definition in DIMENSION_DEFINITIONS}


def actor(uid, name):
    salt = os.environ.get('NIUMA_EXPERIMENT_SALT', '')
    if len(salt) < 32:
        return None
    return hmac.new(salt.encode(), f'{name}:{uid}'.encode(), hashlib.sha256).hexdigest()


def assignment(uid):
    name = os.environ.get('NIUMA_EXPERIMENT_ID', '')
    model = os.environ.get('NIUMA_EXPERIMENT_B_MODEL', '')
    endpoint = os.environ.get('NIUMA_EXPERIMENT_B_ENDPOINT', '')
    dedicated_key = bool(os.environ.get('NIUMA_EXPERIMENT_B_KEY', '').strip())
    same_endpoint = (os.environ.get('NIUMA_EXPERIMENT_USE_BASE_CREDENTIAL') == '1'
                     and os.environ.get('DDL_PROVIDER') == 'qiniu'
                     and endpoint == os.environ.get('DDL_ENDPOINT'))
    enrolled = (os.environ.get('NIUMA_EXPERIMENT_ALL_ACCOUNTS') == '1'
                or uid in os.environ.get('NIUMA_EXPERIMENT_ACCOUNTS', '').split())
    if (not re.fullmatch(r'[A-Za-z0-9_-]{1,48}', name)
            or name == BASELINE_FEEDBACK
            or model not in B_MODELS or endpoint not in ENDPOINTS
            or not (dedicated_key or same_endpoint) or not enrolled):
        return None
    validate_endpoint(endpoint)
    validate_provider_endpoint('qiniu', endpoint)
    identity = actor(uid, name)
    if identity:
        return dict(experiment=name, actor=identity, arm='A' if int(identity[-1], 16) % 2 == 0 else 'B',
                    alternative=dict(model=model, endpoint=endpoint))


def feedback_assignment(uid):
    entry = assignment(uid)
    if entry or os.environ.get('NIUMA_ENABLE_MODEL_FEEDBACK') != '1':
        return entry
    identity = actor(uid, BASELINE_FEEDBACK)
    if identity:
        return dict(experiment=BASELINE_FEEDBACK, actor=identity, arm='baseline')


def options(base):
    run = _current.get()
    if not run or base['provider'] != 'qiniu' or not base['key'].strip():
        return base
    selected = base
    if run['arm'] == 'B':
        alternative = run['alternative']
        key = os.environ.get('NIUMA_EXPERIMENT_B_KEY', '').strip()
        if not key:
            # The baseline credential may only go to the exact baseline URL.
            if alternative['endpoint'] != base['endpoint']:
                return base
            key = base['key']
        selected = dict(base, **alternative, key=key)
    run['model'] = selected['model']
    return selected


def direct_client(options):
    if not (_current.get() or {}).get('model'):
        return None
    return operations.observe_chat(ChatClient(options['key']))


def path_for(db):
    return db.execute('PRAGMA database_list').fetchone()[2]


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS model_exposures (
        id TEXT PRIMARY KEY, experiment TEXT NOT NULL, actor TEXT NOT NULL, arm TEXT NOT NULL,
        module TEXT NOT NULL, model TEXT NOT NULL, at REAL NOT NULL, duration_ms INTEGER NOT NULL,
        status TEXT NOT NULL, calls INTEGER NOT NULL, tokens INTEGER, known_calls INTEGER NOT NULL, score INTEGER CHECK (score BETWEEN 1 AND 5),
        ordinal INTEGER, prompted INTEGER NOT NULL DEFAULT 0, dimension_scores TEXT)''')
    columns = "SELECT name FROM pragma_table_info('model_exposures')"
    required = {'known_calls', 'dimension_scores'}
    if not required.issubset(row[0] for row in db.execute(columns)):
        owns_transaction = not db.in_transaction
        if owns_transaction:
            db.execute('BEGIN IMMEDIATE')
        existing = {row[0] for row in db.execute(columns)}
        if 'known_calls' not in existing:
            db.execute('ALTER TABLE model_exposures ADD COLUMN known_calls INTEGER NOT NULL DEFAULT 0')
            # The original writer supplied a total only when all reported calls had usage.
            db.execute('UPDATE model_exposures SET known_calls=calls WHERE tokens IS NOT NULL')
        if 'dimension_scores' not in existing:
            db.execute('ALTER TABLE model_exposures ADD COLUMN dimension_scores TEXT')
        if owns_transaction:
            db.commit()
    db.execute('CREATE INDEX IF NOT EXISTS model_exposure_actor ON model_exposures(experiment,actor,at)')


def persist(path, entry, status, started):
    if not entry.get('model'):
        return
    try:
        with operations.connection(path) as db:
            db.execute('BEGIN IMMEDIATE')
            initialize(db)
            supplied = db.execute('''SELECT total_tokens FROM producer_events
                WHERE request_id=? AND stage='model_call' ''', (entry['id'],)).fetchall()
            markers = db.execute('''SELECT count(*) FROM events
                WHERE request_id=? AND stage='model_call' ''', (entry['id'],)).fetchone()[0]
            calls = max(len(supplied), markers)
            if not calls:
                return
            known = [row[0] for row in supplied if row[0] is not None]
            now = time.time()
            db.execute('DELETE FROM model_exposures WHERE at<?', (now-RETENTION,))
            db.execute('''INSERT INTO model_exposures
                (id,experiment,actor,arm,module,model,at,duration_ms,status,calls,tokens,known_calls)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                       (entry['id'], entry['experiment'], entry['actor'], entry['arm'], entry['module'],
                        entry['model'], now, round((time.monotonic()-started)*1000), status, calls,
                        sum(known) if known else None, len(known)))
            return entry['id']
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).warning('model_experiment_write_failed')


def run(db, uid, module, function, *args, **kwargs):
    entry = feedback_assignment(uid)
    path = path_for(db) if entry and module in MODULES else None
    if not path:
        return function(*args, **kwargs), None
    if entry['arm'] in ('A', 'B') and os.environ.get('NIUMA_EXPERIMENT_RANDOMIZE_RESULTS') == '1':
        entry['arm'] = ('A', 'B')[secrets.randbelow(2)]
    entry.update(id=secrets.token_hex(16), module=module)
    token = _current.set(entry)
    started = time.monotonic()
    try:
        with operations.scope(path, request_id=entry['id']):
            result = function(*args, **kwargs)
    except Exception:
        persist(path, entry, 'failed', started)
        raise
    finally:
        _current.reset(token)
    return result, persist(path, entry, 'rejected', started)


def accept(db, receipt, status):
    if receipt and status in GENERATED:
        db.on_commit(_accept, path_for(db), receipt, status)


def _accept(path, receipt, status):
    try:
        with operations.connection(path) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''UPDATE model_exposures AS exposure SET status=?, ordinal=(
                SELECT coalesce(max(ordinal),0)+1 FROM model_exposures
                WHERE experiment=exposure.experiment AND actor=exposure.actor)
                WHERE id=? AND ordinal IS NULL''', (status,receipt))
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).warning('model_experiment_accept_failed')


def feedback_result(row):
    result = {key: row[key] for key in ('id', 'module', 'status', 'at', 'score', 'ordinal')}
    result['dimensions'] = json.loads(row['dimension_scores'] or '{}')
    return result


def rateable_result(db, uid, receipt, cutoff):
    row = db.execute('''SELECT id,module,status,at,score,ordinal,experiment,actor,dimension_scores
        FROM model_exposures WHERE id=? AND at>=? AND ordinal IS NOT NULL''', (receipt,cutoff)).fetchone()
    if row:
        owner = actor(uid,row['experiment'])
        if owner and hmac.compare_digest(owner,row['actor']):
            return feedback_result(row)


def prompt_scope(business_db, uid, body):
    module, identity = body.get('module'), body.get('id')
    if not isinstance(identity, str) or not identity or len(identity) > 500:
        return None
    if module == 'teaching' and set(body) == {'module', 'id'} and re.fullmatch(r'[0-9a-f]{32}', identity):
        run = business_db.execute("""
            SELECT 1 FROM source_sync_runs WHERE user_id=? AND run_id=?
            AND state IN ('succeeded','partial_success')
            AND json_extract(snapshot,'$.trigger') IN ('manual','retry')
            AND julianday(json_extract(snapshot,'$.updated_at'))>=julianday('now','-10 minutes')
        """, (uid, identity)).fetchone()
        if run:
            return module, identity
    if module == 'text' and set(body) == {'module', 'id', 'attempt'}:
        attempt = body['attempt']
        if type(attempt) is not int or not 1 <= attempt < 2**63:
            return None
        job = business_db.execute("""
            SELECT instance_id FROM text_import_jobs WHERE user_id=? AND request_id=? AND attempt=?
            AND state IN ('success','no_tasks','partial_success')
            AND julianday(updated_at)>=julianday('now','-10 minutes')
        """, (uid, identity, attempt)).fetchone()
        if job:
            return module, operations.text_job_scope(job['instance_id'], attempt)
    return None


def recognition_prompt(db, business_db, uid, experiment, identity, cutoff, module, run_id):
    rows = db.execute("""SELECT id,module,status,at,ordinal,score,prompted FROM model_exposures
        WHERE experiment=? AND actor=? AND module=? AND at>=? AND ordinal IS NOT NULL
        AND id IN (
            SELECT request_id FROM events WHERE run_id=? AND stage='model_call'
            UNION SELECT request_id FROM producer_events WHERE run_id=? AND stage='model_call'
        ) ORDER BY status='no_tasks', ordinal""", (experiment, identity, module, cutoff, run_id, run_id)).fetchall()
    if any(row['prompted'] or row['score'] is not None for row in rows):
        return None
    for row in rows:
        result = {key: row[key] for key in ('id','module','status','at','ordinal')}
        if row['status'] == 'no_tasks':
            return dict(result, preview=[], dimensions={})
        candidates = business_db.execute("""SELECT candidate,state,resolution FROM recognition_candidates
            WHERE user_id=? AND feedback_receipt=? ORDER BY rowid""", (uid, row['id'])).fetchall()
        if candidates and all(row['state']=='applied' and json.loads(row['resolution'] or '{}').get('auto_apply') is True
                              for row in candidates):
            return dict(result, preview=[
                {key: card.get(key) for key in ('title','description','deadline','course_or_project','content_type')}
                for card in (json.loads(row['candidate']) for row in candidates)
            ], dimensions={})
    return None


def admin_feedback_rows(db, cutoff):
    rows = db.execute('''
        WITH recent AS (
            SELECT * FROM model_exposures WHERE at>=?
        ), totals AS (
            SELECT experiment,arm,module,model,count(*) AS attempts,
                count(DISTINCT actor) AS accounts, count(ordinal) AS generated,
                sum(status IN ('success','no_tasks','ready_to_plan','no_split','needs_clarification')) AS usable,
                sum(calls) AS calls, sum(tokens) AS tokens, sum(known_calls) AS measuredCalls, sum(calls-known_calls) AS missingCalls,
                round(avg(duration_ms)) AS meanMs, count(score) AS feedback,
                round(avg(score),2) AS meanScore,
                sum(score=1) AS score1, sum(score=2) AS score2, sum(score=3) AS score3,
                sum(score=4) AS score4, sum(score=5) AS score5
            FROM recent GROUP BY experiment,arm,module,model
        ), dimensions AS (
            SELECT experiment,arm,module,model,d.key AS dimension,
                count(*) AS ratings, round(avg(d.value),2) AS mean
            FROM recent JOIN json_each(recent.dimension_scores) AS d
            WHERE d.type='integer' AND d.value BETWEEN 1 AND 5
            GROUP BY experiment,arm,module,model,d.key
        ), breakdown AS (
            SELECT experiment,arm,module,model,
                json_group_object(dimension, json_object('count',ratings,'mean',mean)) AS dimension_json
            FROM dimensions GROUP BY experiment,arm,module,model
        )
        SELECT totals.*,breakdown.dimension_json
        FROM totals LEFT JOIN breakdown USING (experiment,arm,module,model)
        ORDER BY experiment,module,arm
    ''', (cutoff,))
    result = []
    for row in rows:
        group = dict(row)
        scores = json.loads(group.pop('dimension_json') or '{}')
        group['dimensionStats'] = {
            definition['id']: scores.get(definition['id'], dict(count=0, mean=None))
            for definition in DIMENSION_DEFINITIONS
        }
        result.append(group)
    return result


def route(handler, business_db, uid, path, body, error):
    if path not in ('/api/usage/model-experiment', '/api/usage/model-experiment/prompt', '/api/admin/model-experiment'):
        return False
    entry = feedback_assignment(uid) or {}
    name, identity = entry.get('experiment'), entry.get('actor')
    cutoff = time.time()-RETENTION
    with operations.connection(path_for(business_db)) as db:
        initialize(db)
        if path.startswith('/api/admin/') and handler.command == 'GET':
            return handler.reply(200, {
                'rows': admin_feedback_rows(db, cutoff),
                'dimensionDefinitions': DIMENSION_DEFINITIONS,
            }) or True
        if path == '/api/usage/model-experiment' and handler.command == 'GET':
            from urllib.parse import parse_qs, urlsplit
            query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
            if 'candidate' in query:
                candidates = query['candidate']
                if len(candidates) != 1 or not re.fullmatch(r'[0-9a-f]{32}',candidates[0]):
                    raise error(400, '识别结果编号无效')
                candidate = candidates[0]
                link = business_db.execute('SELECT feedback_receipt FROM recognition_candidates WHERE id=? AND user_id=?',
                                           (candidate,uid)).fetchone()
                result = rateable_result(db,uid,link[0],cutoff) if link and link[0] else None
                return handler.reply(200, {
                    'result': result, 'dimensionDefinitions': DIMENSION_DEFINITIONS,
                }) or True
            before = query.get('before', [''])[0]
            if before and (not before.isascii() or not before.isdecimal() or len(before)>12):
                raise error(400, '反馈分页编号无效')
            rows = db.execute('''SELECT id,module,status,at,score,ordinal,dimension_scores FROM model_exposures
                WHERE experiment=? AND actor=? AND at>=? AND ordinal<?
                ORDER BY ordinal DESC LIMIT 21''', (name,identity,cutoff,int(before) if before else 10**12)).fetchall()
            return handler.reply(200, {
                'results': [feedback_result(row) for row in rows[:20]],
                'next': rows[19]['ordinal'] if len(rows) > 20 else None,
                'promptDue': False,
                'dimensionDefinitions': DIMENSION_DEFINITIONS,
            }) or True
        if path == '/api/usage/model-experiment/prompt' and handler.command == 'POST':
            scope = prompt_scope(business_db, uid, body) if identity else None
            if scope is None:
                return handler.reply(200, {'result': None, 'dimensionDefinitions': DIMENSION_DEFINITIONS}) or True
            db.execute('BEGIN IMMEDIATE')
            row = recognition_prompt(db, business_db, uid, name, identity, cutoff, *scope)
            if row:
                db.execute('UPDATE model_exposures SET prompted=1 WHERE id=?', (row['id'],))
            db.commit()
            return handler.reply(200, {
                'result': row, 'dimensionDefinitions': DIMENSION_DEFINITIONS,
            }) or True
        if path == '/api/usage/model-experiment' and handler.command == 'POST':
            receipt, score = body.get('id'), body.get('score')
            if (set(body) - {'id', 'score', 'dimensions'} or not isinstance(receipt, str)
                    or not re.fullmatch(r'[0-9a-f]{32}', receipt) or type(score) is not int or not 1 <= score <= 5):
                raise error(400, '请选择 1–5 分')
            dimensions = body.get('dimensions', {})
            if (not isinstance(dimensions, dict) or dimensions.keys() - DIMENSION_IDS
                    or any(value is not None and (type(value) is not int or not 1 <= value <= 5)
                           for value in dimensions.values())):
                raise error(400, '分项评分须为 1–5 分或不适用')
            db.execute('BEGIN IMMEDIATE')
            current = rateable_result(db, uid, receipt, cutoff)
            if current is None:
                raise error(404, '未找到这次模型结果')
            if dimensions:
                saved = current['dimensions'] | dimensions
                db.execute('UPDATE model_exposures SET score=?, dimension_scores=? WHERE id=?',
                           (score, json.dumps(saved), receipt))
            else:
                db.execute('UPDATE model_exposures SET score=? WHERE id=?', (score, receipt))
            db.commit()
            return handler.reply(200, {'saved':True}) or True
    raise error(405, '此操作不支持当前请求方式')
