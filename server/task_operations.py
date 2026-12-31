"""Account-bound receipts for durable browser writes. No operation content is retained."""
import hashlib
import json
import re
import time
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime

if __package__:
    from . import usage
else:
    import usage


REVIEW_ACTIONS = ('create', 'update', 'postpone', 'cancel', 'ignore', 'reopen')
TARGET_FIELDS = ('title', 'description', 'course', 'content_type', 'due', 'status', 'completedAt')


def initialize(db):
    db.executescript('''CREATE TABLE IF NOT EXISTS task_write_receipts(
        user_id TEXT NOT NULL, operation_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        version INTEGER NOT NULL, created_at REAL NOT NULL,
        PRIMARY KEY(user_id, operation_id));
        CREATE TABLE IF NOT EXISTS task_write_epochs(user_id TEXT PRIMARY KEY, generation INTEGER NOT NULL);''')


def generation(db, uid):
    row = db.execute('SELECT generation FROM task_write_epochs WHERE user_id=?', (uid,)).fetchone()
    return row['generation'] if row else 0


def invalidate_pending(db, uid):
    db.execute('INSERT INTO task_write_epochs VALUES(?,1) ON CONFLICT(user_id) DO UPDATE SET generation=generation+1', (uid,))


def is_completed(task):
    # Legacy workspaces sometimes persisted the front-end status.
    return task.get('status') in ('completed', 'done')


def stored_deadline(value):
    """Older task deadlines without an offset use the calendar's Beijing wall clock."""
    if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?', value):
        return value + '+08:00'
    return value


def target_snapshot(task):
    return dict(title=task.get('title') or '', description=task.get('description') or '',
                course=task.get('course') or None, content_type=task.get('content_type') or 'task',
                due=task.get('due') or None, status=task.get('status') or 'not_started',
                completedAt=task.get('completedAt') or '')


def validate_review(intent, ApiError):
    allowed = {'kind', 'candidateId', 'action', 'expectedCandidateVersion', 'draft', 'targetId',
               'expectedTarget', 'newTaskId', 'complete', 'createdAt', 'completedAt',
               'previewSource', 'workspaceGeneration'}
    if set(intent) - allowed or not isinstance(intent.get('candidateId'), str) or not 1 <= len(intent['candidateId']) <= 500:
        raise ApiError(400, '候选操作标识格式不正确')
    action = intent.get('action')
    if action not in REVIEW_ACTIONS or type(intent.get('expectedCandidateVersion')) is not int or intent['expectedCandidateVersion'] < 1:
        raise ApiError(400, '候选操作版本或处理方式无效')
    if type(intent.get('complete', False)) is not bool or intent.get('complete') and action != 'create':
        raise ApiError(400, '完成操作需要用户主动确认新增任务')
    if action in ('create', 'update', 'postpone') and not isinstance(intent.get('draft'), dict):
        raise ApiError(400, '候选操作缺少确认内容')
    if action not in ('create', 'update', 'postpone') and intent.get('draft') is not None:
        raise ApiError(400, '此候选操作不能包含编辑内容')
    if action in ('update', 'postpone', 'cancel'):
        expected = intent.get('expectedTarget')
        if not isinstance(intent.get('targetId'), str) or not intent['targetId'] or not isinstance(expected, dict) or set(expected) != set(TARGET_FIELDS):
            raise ApiError(400, '候选变更缺少目标任务或编辑前值')
    elif intent.get('targetId') is not None or intent.get('expectedTarget') is not None:
        raise ApiError(400, '此候选操作不能指定已有目标任务')
    if action == 'create':
        if not isinstance(intent.get('newTaskId'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', intent['newTaskId']):
            raise ApiError(400, '新增任务编号无效')
    elif intent.get('newTaskId') is not None or intent.get('createdAt') is not None:
        raise ApiError(400, '只有新增候选可以指定任务编号或创建时间')
    if intent.get('createdAt') is not None:
        try:
            value = intent['createdAt']
            if not isinstance(value, str) or len(value) > 100 or datetime.fromisoformat(value.replace('Z', '+00:00')).utcoffset() is None:
                raise ValueError()
        except (TypeError, ValueError):
            raise ApiError(400, '候选创建时间无效') from None
    if intent.get('complete'):
        try:
            if not isinstance(intent.get('completedAt'), str) or date.fromisoformat(intent['completedAt']).isoformat() != intent['completedAt']:
                raise ValueError()
        except (TypeError, ValueError):
            raise ApiError(400, '候选完成日期无效') from None
    elif intent.get('completedAt') is not None:
        raise ApiError(400, '未完成操作不能指定完成日期')
    if 'previewSource' in intent and (not isinstance(intent['previewSource'], str) or len(intent['previewSource']) > 200):
        raise ApiError(400, '候选来源预览无效')


def identity(operation, uid, ApiError):
    if not isinstance(operation, dict) or set(operation) != {'id', 'owner', 'intent'}:
        raise ApiError(400, '任务保存操作标识格式不正确')
    if operation['owner'] != uid:
        raise ApiError(409, '账号已切换，请重新登录原账号恢复待保存操作')
    if not isinstance(operation['id'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', operation['id']):
        raise ApiError(400, '任务保存操作编号无效')
    intent = operation['intent']
    if not isinstance(intent, dict) or intent.get('kind') not in ('save', 'status', 'deadline', 'trash', 'restore', 'review', 'bulk'):
        raise ApiError(400, '任务保存操作类型无效')
    if type(intent.get('workspaceGeneration', 0)) is not int or intent.get('workspaceGeneration', 0) < 0:
        raise ApiError(400, '任务保存代次无效')
    if intent['kind'] == 'review':
        validate_review(intent, ApiError)
    if intent['kind'] == 'bulk':
        from contracts.task_bulk import check
        from jsonschema import ValidationError
        try: check('intent', intent)
        except (ValueError, TypeError, ValidationError): raise ApiError(400, '批量操作格式不正确') from None
    encoded = json.dumps(intent, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    if len(encoded.encode()) > 100000:
        raise ApiError(400, '单条待保存操作过大')
    return operation['id'], hashlib.sha256(encoded.encode()).hexdigest()


def review_request(operation, uid, cid, body, ApiError):
    identity(operation, uid, ApiError)
    intent = operation['intent']
    if intent['kind'] != 'review' or intent['candidateId'] != cid:
        raise ApiError(400, '候选操作与请求目标不一致')
    allowed = {'operation', 'action', 'version', 'tasks_version', 'target_id', 'reviewed', 'draft', 'complete'}
    if (set(body) - allowed or body.get('action') != intent['action'] or
            type(body.get('version')) is not int or body['version'] != intent['expectedCandidateVersion'] or
            type(body.get('complete', False)) is not bool):
        raise ApiError(400, '候选操作与请求内容不一致')
    if (json.dumps(body.get('draft'),sort_keys=True) != json.dumps(intent.get('draft'),sort_keys=True) or
            body.get('target_id') != intent.get('targetId') or
            body.get('complete', False) != intent.get('complete', False)):
        raise ApiError(400, '候选操作与请求内容不一致')
    if intent['action'] not in ('ignore', 'reopen'):
        if body.get('reviewed') is not True:
            raise ApiError(400, '请先核对证据与变更')
        if type(body.get('tasks_version')) is not int or body['tasks_version'] < 0:
            raise ApiError(400, '候选操作任务版本无效')
    return intent


def acknowledged(db, uid, operation, ApiError):
    oid, fingerprint = identity(operation, uid, ApiError)
    row = db.execute('SELECT fingerprint FROM task_write_receipts WHERE user_id=? AND operation_id=?', (uid, oid)).fetchone()
    if row and row['fingerprint'] != fingerprint:
        raise ApiError(409, '操作编号已用于不同内容，请重新读取后核对')
    if not row and operation['intent'].get('workspaceGeneration', 0) != generation(db, uid):
        raise ApiError(409, '账号数据已清空，不能恢复清空前的操作；请重新读取')
    return bool(row)


def record(db, uid, operation, version, ApiError):
    oid, fingerprint = identity(operation, uid, ApiError)
    db.execute('INSERT INTO task_write_receipts VALUES(?,?,?,?,?)', (uid, oid, fingerprint, version, time.time()))


def workspace(db, uid):
    row = db.execute('SELECT value,version FROM workspace WHERE user_id=? AND name="tasks"', (uid,)).fetchone()
    return dict(value=json.loads(row['value']) if row else [], version=row['version'] if row else 0)


def check_snapshot(db, uid, expected, version, ApiError):
    """Bind a browser action to its account, reset generation and task version."""
    if (not isinstance(expected.get('owner'), str) or not expected['owner']
            or any(type(expected.get(k)) is not int or expected[k] < 0 for k in ('version', 'generation'))):
        raise ApiError(400, '缺少账号、任务版本或清空代次')
    if expected['owner'] != uid:
        raise ApiError(409, '账号已切换，请重新读取任务')
    if expected['version'] != version or expected['generation'] != generation(db, uid):
        raise ApiError(409, '任务已经变化，请刷新后重试')


@contextmanager
def task_write(db, uid, ApiError, *, expected=None, advance_on_noop=False, record_usage=True):
    """Edit one task snapshot under the caller's write lock, taking it here if needed.

    The caller commits or rolls back tasks together with proposals, evidence,
    decisions and receipts. A metadata-only change can also invalidate previews.
    """
    if not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    snapshot = workspace(db, uid)
    if expected is not None:
        check_snapshot(db, uid, expected, snapshot['version'], ApiError)
    original = deepcopy(snapshot['value'])
    yield snapshot, original
    if advance_on_noop or snapshot['value'] != original:
        validate_task_rows(snapshot['value'], ApiError)
        snapshot['version'] += 1
        write_tasks(db, uid, snapshot['value'], snapshot['version'])
        if record_usage:
            usage.workspace_changes(db, uid, original, snapshot['value'])


def claim_proposal(db, uid, request_id, version, ApiError, *, task_id=None):
    """Called inside task_write. Any later error also rolls back the applied flag."""
    if not isinstance(request_id, str) or not request_id.strip():
        raise ApiError(400, '方案编号不正确')
    table = 'decomposition_proposals' if task_id is not None else 'proposals'
    row = db.execute(f'SELECT * FROM {table} WHERE id=? AND user_id=?', (request_id, uid)).fetchone()
    if not row:
        raise ApiError(404, '方案不存在')
    if task_id is not None and row['task_id'] != task_id:
        raise ApiError(409, '拆解方案与当前任务不匹配')
    if row['applied']:
        raise ApiError(409, '方案已经应用，请刷新')
    if row['version'] != version:
        raise ApiError(409, '任务已经变化，请重新生成方案')
    db.execute(f'UPDATE {table} SET applied=1 WHERE id=? AND user_id=?', (request_id, uid))
    return json.loads(row['result'])


def workspace_json(db, uid):
    """Encode the task rows and generation within the caller's workspace snapshot."""
    epoch = generation(db, uid)
    return db.execute("""
        SELECT CAST(json_set(
            json_group_object(name, json_object('value', json(value), 'version', version)),
            '$.taskWriteOwner', ?, '$.taskWriteGeneration', ?,
            '$.taskWriteDelta', json('true'), '$.taskUpdates', json('true')
        ) AS BLOB) FROM workspace WHERE user_id=?
    """, (uid, epoch, uid)).fetchone()[0]


def conditional_task_json(db, uid, query):
    """Within the caller's read snapshot, omit task JSON only for the same generation and version."""
    epoch = generation(db, uid)
    known = query.get('version', [''])[0] if query.get('generation') == [str(epoch)] else ''
    row = db.execute("""SELECT version, CASE WHEN CAST(version AS TEXT)=? THEN NULL ELSE value END AS value
                       FROM workspace WHERE user_id=? AND name='tasks'""", (known, uid)).fetchone()
    if row is None:
        return epoch, 0, None if known == '0' else '[]'
    return epoch, row['version'], row['value']


def update_json(db, metadata, tasks):
    """Use JSON functions to embed only a complete, validated array under the tasks key."""
    if tasks is None:
        return json.dumps(metadata, ensure_ascii=False, separators=(',', ':')).encode()
    return db.execute("SELECT CAST(json_set(?, '$.tasks', json(?)) AS BLOB)",
                      (json.dumps(metadata, ensure_ascii=False), tasks)).fetchone()[0]


def validate_task_rows(tasks, ApiError):
    ids = set()
    for task in tasks:
        if (not isinstance(task, dict) or not isinstance(task.get('id'), str)
                or not isinstance(task.get('title'), str) or not isinstance(task.get('plans'), list)
                or not isinstance(task.get('subtasks'), list)):
            raise ApiError(400, '任务格式不正确')
        if task.get('content_type', 'task') not in ('task', 'notice'):
            raise ApiError(400, '内容类型必须是任务或通知')
        if task['id'] in ids:
            raise ApiError(400, '任务编号重复')
        ids.add(task['id'])
    return ids


def write_tasks(db, uid, tasks, version):
    db.execute('''INSERT INTO workspace VALUES(?,'tasks',?,?)
        ON CONFLICT(user_id,name) DO UPDATE SET value=excluded.value,version=excluded.version''',
        (uid, json.dumps(tasks, ensure_ascii=False, separators=(',', ':')), version))


def delta_targets(intent, ApiError):
    kind = intent['kind']
    if kind == 'save':
        draft = intent.get('draft')
        targets = [draft.get('id')] if isinstance(draft, dict) else []
        if 'expected' not in intent:
            raise ApiError(400, '缺少任务编辑前值')
    elif kind in ('status', 'deadline'):
        targets = [intent.get('id')]
    elif kind in ('trash', 'restore'):
        targets = intent.get('ids')
    else:
        raise ApiError(400, '此操作必须使用专用入口')
    if not isinstance(targets, list) or not targets or any(not isinstance(item, str) for item in targets):
        raise ApiError(400, '任务变更范围不正确')
    return set(targets)


def _single_target(db, uid, tid):
    """Locate one existing row under the write lock. Fall back on ambiguous or legacy data."""
    matches = db.execute("""
        SELECT item.key, item.value FROM workspace AS w,
            json_each(CASE WHEN json_valid(w.value) THEN w.value END) AS item
        WHERE w.user_id=? AND w.name='tasks' AND json_extract(item.value,'$.id')=?
        LIMIT 2
    """, (uid, tid)).fetchall()
    if len(matches) == 1:
        index, raw = matches[0]
        task = json.loads(raw)
        if type(index) is int and task['id'] == tid:
            return index, task
    return None


@contextmanager
def delta_write(db, uid, body, ApiError):
    """Keep submission controls, event evidence, task data and the receipt in one transaction."""
    if set(body) != {'version', 'operation', 'changes'} or type(body['version']) is not int or body['version'] < 0:
        raise ApiError(400, '任务变更请求格式不正确')
    changes, operation = body['changes'], body['operation']
    identity(operation, uid, ApiError)
    intent = operation['intent']
    targets = delta_targets(intent, ApiError)
    if not isinstance(changes, list) or validate_task_rows(changes, ApiError) != targets:
        raise ApiError(400, '修改的任务与操作范围不一致')

    db.execute('BEGIN IMMEDIATE')
    if acknowledged(db, uid, operation, ApiError):
        yield dict(workspace(db, uid), replayed=True, operationId=operation['id']), None
        return
    row = db.execute("SELECT version FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    version = row['version'] if row else 0
    if body['version'] != version:
        raise ApiError(409, '数据已在其他窗口修改，请刷新后重试')

    creating = intent['kind'] == 'save' and intent['expected'] is None
    target = _single_target(db, uid, changes[0]['id']) if not creating and len(changes) == 1 else None
    if target:
        previous = [target[1]]
    else:
        tasks = workspace(db, uid)['value']
        previous = [task for task in tasks if task['id'] in targets]
        if creating and previous:
            raise ApiError(409, '任务已存在，请重新读取后核对')
        if not creating and len(previous) != len(targets):
            raise ApiError(409, '任务不存在，请重新读取后核对')

    yield dict(version=version + 1, operationId=operation['id']), previous
    if target:
        # SQLite still rewrites the document, but only the changed task crosses the Python boundary.
        replacement = json.dumps(changes[0], ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        saved = db.execute("""
            UPDATE workspace SET value=json_replace(value, ?, json(?)), version=version+1
            WHERE user_id=? AND name='tasks' AND version=?
        """, (f'$[{target[0]}]', replacement, uid, version))
        if saved.rowcount != 1:
            raise ApiError(409, '数据已在其他窗口修改，请刷新后重试')
    else:
        by_id = {task['id']: task for task in changes}
        updated = tasks + changes if creating else [by_id.get(task['id'], task) for task in tasks]
        write_tasks(db, uid, updated, version + 1)
    record(db, uid, operation, version + 1, ApiError)
    usage.workspace_changes(db, uid, previous, changes)


def candidate_states(db, uid, operations, tasks):
    ids = dict.fromkeys(operation['intent']['candidateId'] for operation in operations if operation['intent']['kind'] == 'review')
    for operation in operations:
        intent = operation['intent']
        if intent['kind'] != 'bulk': continue
        if intent['action'] == 'undo':
            row = db.execute('SELECT inverse FROM task_bulk_undo WHERE user_id=? AND operation_id=?', (uid, intent['undoOf'])).fetchone()
            if row:
                for entry in json.loads(row['inverse'])['candidates']: ids[entry['id']] = None
        else:
            for entry in intent['candidates']: ids[entry['id']] = None
    if not ids:
        return []
    task_ids = {event.get('storageId'): task['id'] for task in tasks
                for event in task.get('recognitionHistory', []) if isinstance(event, dict)}
    result = []
    for cid in ids:
        row = db.execute('SELECT state,version FROM recognition_candidates WHERE id=? AND user_id=?', (cid, uid)).fetchone()
        item = dict(id=cid, state=row['state'] if row else 'missing', version=row['version'] if row else 0)
        if row and row['state'] == 'applied' and cid in task_ids:
            item['taskId'] = task_ids[cid]
        result.append(item)
    return result


def snapshot(db, uid, operations):
    tasks = workspace(db, uid)
    return dict(tasks=tasks, candidates=candidate_states(db, uid, operations, tasks['value']), generation=generation(db, uid))


def bulk_results(db, uid, operations, applied):
    current_generation = generation(db, uid)
    applied = set(applied)
    result = []
    for operation in operations:
        intent = operation['intent']
        if intent['kind'] != 'bulk' or operation['id'] not in applied: continue
        row = db.execute('SELECT generation FROM task_bulk_undo WHERE user_id=? AND operation_id=?', (uid, operation['id'])).fetchone()
        undo = (dict(kind='bulk', action='undo', undoOf=operation['id'], workspaceGeneration=current_generation)
                if intent['action'] != 'undo' and row and row['generation'] == current_generation else None)
        result.append(dict(operationId=operation['id'], undo=undo))
    return result


def reconcile(handler, db, uid, body, ApiError):
    if set(body) != {'owner', 'operations'}:
        raise ApiError(400, '待恢复操作请求格式不正确')
    if body.get('owner') != uid:
        raise ApiError(409, '账号已切换，请重新登录原账号恢复待保存操作')
    operations = body.get('operations')
    if not isinstance(operations, list) or len(operations) > 500:
        raise ApiError(400, '待恢复操作列表无效')
    # One read transaction pairs receipts with task and candidate versions.
    db.execute('BEGIN')
    applied = [operation['id'] for operation in operations if acknowledged(db, uid, operation, ApiError)]
    return handler.reply(200, dict(applied=applied, bulkResults=bulk_results(db, uid, operations, applied),
                                 **snapshot(db, uid, operations)))


def remove_feedback(db, uid, deleted):
    """Discard per-task answers only when the tasks can no longer be restored."""
    row = db.execute("SELECT value,version FROM workspace WHERE user_id=? AND name='feedback'", (uid,)).fetchone()
    if not row:
        return None, None
    entries = json.loads(row['value'])
    remaining = [entry for entry in entries if entry.get('taskId') not in deleted]
    version = row['version']
    if len(remaining) != len(entries):
        version += 1
        db.execute("UPDATE workspace SET value=?,version=? WHERE user_id=? AND name='feedback'",
                   (json.dumps(remaining), version, uid))
    return remaining, version
