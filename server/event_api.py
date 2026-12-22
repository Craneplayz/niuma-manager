"""Duplicate review, affirmative user choices and undo under the workspace CAS."""
from collections import OrderedDict
import json
import re
import threading
from urllib.parse import unquote

import submission_runtime
import task_operations
from server import event_advice, event_store

PATH = re.compile(r'/api/tasks/([^/]+)/duplicates(?:/(merge|different|undo))?')
VERSION = 'same-event/0.1'
_summaries = OrderedDict()
_summary_lock = threading.Lock()


def summary(db, uid):
    generation = task_operations.generation(db, uid)
    row = db.execute("SELECT version FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    version = row[0] if row else 0
    path = db.execute('PRAGMA database_list').fetchone()[2]
    key = (path, uid, generation, version)
    with _summary_lock:
        if path and key in _summaries:
            _summaries.move_to_end(key)
            return _summaries[key]
    registry = event_store.Registry(db, uid, task_operations.workspace(db, uid)['value'])
    result = dict(contract_version=VERSION, owner=uid, generation=generation,
                  tasks_version=version, items=registry.summary())
    if path:
        with _summary_lock:
            _summaries[key] = result
            if len(_summaries) > 32:
                _summaries.popitem(last=False)
    return result


def view(db, uid, tid, current, generation, ApiError, *, pairs=None):
    registry = event_store.Registry(db, uid, current['value'])
    if tid not in registry.tasks:
        raise ApiError(404, '任务不存在')
    items = []
    if registry.available(tid):
        for item in registry.matches(tid, registry.facts[tid], pairs=pairs):
            other = registry.tasks[item['task_id']]
            items.append(dict(item, title=other['title'], course=other.get('course'), due=other.get('due'),
                              status=other.get('status'), content_type=other.get('content_type', 'task')))
    decisions = []
    snapshots = {r[0]: dict(title=r[1], source=r[2]) for r in db.execute("""
        SELECT other,json_extract(backup,'$.task.title'),json_extract(backup,'$.task.source')
        FROM event_decisions WHERE user_id=? AND keeper=? AND action IN ('merge','auto')""", (uid, tid))}
    for row in registry.decisions:
        if row['action'] == 'different':
            pair = [registry.root(row['keeper']), registry.root(row['other'])]
            if tid not in pair:
                continue
            other_id = pair[1] if tid == pair[0] else pair[0]
        elif row['keeper'] == tid:
            other_id = row['other']
        else:
            continue
        other = registry.tasks.get(other_id) or snapshots.get(other_id, {})
        decisions.append(dict(decision_id=row['id'], action=row['action'], other_id=other_id,
                              other_title=other.get('title'), other_source=other.get('source')))
    sources = [{key: fact[key] for key in ('title', 'source', 'course', 'due', 'storage_id', 'url') if key in fact}
               for fact in registry.facts[tid]]
    return dict(contract_version=VERSION, owner=uid, task_id=tid, tasks_version=current['version'],
                generation=generation, items=items, sources=sources, decisions=decisions)


def require_request(body, action, tid, uid, ApiError):
    field = 'decision_id' if action == 'undo' else 'other_id'
    if (set(body) != {'operation_id', 'owner', 'generation', 'tasks_version', field}
            or not isinstance(body[field], str) or not 1 <= len(body[field]) <= 512
            or not isinstance(body['owner'], str) or not isinstance(body['operation_id'], str)
            or not re.fullmatch('[A-Za-z0-9:_-]{1,128}', body['operation_id'])
            or any(type(body[k]) is not int or body[k] < 0 for k in ('generation', 'tasks_version'))
            or (field == 'decision_id' and not re.fullmatch('[0-9a-f]{32}', body[field]))
            or (field == 'other_id' and tid == body[field])):
        raise ApiError(400, '重复项操作格式不正确')
    if body['owner'] != uid:
        raise ApiError(409, '账号已切换，请刷新')


def undo(db, uid, tid, did, tasks, registry, ApiError):
    decision = db.execute('SELECT * FROM event_decisions WHERE user_id=? AND id=?', (uid, did)).fetchone()
    if not decision:
        raise ApiError(404, '决定不存在或已撤销')
    if decision['action'] == 'different':
        if tid not in (registry.root(decision['keeper']), registry.root(decision['other'])):
            raise ApiError(404, '决定不属于此任务')
        if decision['backup']:
            link = json.loads(decision['backup'])
            source, target = registry.root(link['source']), registry.root(link['target'])
            if registry.available(source) and registry.available(target):
                registry.tasks[source].setdefault('relatedTaskId', target)
    else:
        if decision['keeper'] != tid:
            raise ApiError(404, '决定不属于此任务')
        backup = json.loads(decision['backup'])
        keeper = registry.tasks[tid]
        if decision['other'] in registry.tasks:
            raise ApiError(409, '待恢复的编号已被占用')
        for entry in backup['appended']:
            if entry not in keeper.get('recognitionHistory', []):
                raise ApiError(409, '来源历史已变化，不能安全撤销')
            keeper['recognitionHistory'].remove(entry)
        if not backup['had_history'] and not keeper.get('recognitionHistory'):
            keeper.pop('recognitionHistory', None)
        for linked in backup.get('redirected', []):
            notice = registry.tasks.get(linked)
            if notice and notice.get('relatedTaskId') == tid:
                notice['relatedTaskId'] = decision['other']
        tasks.insert(backup['index'], backup['task'])
    db.execute('DELETE FROM event_decisions WHERE user_id=? AND id=?', (uid, did))
    return did


def decide(db, uid, tid, action, body, tasks, ApiError):
    registry = event_store.Registry(db, uid, tasks)
    if tid not in registry.tasks:
        raise ApiError(404, '任务不存在')
    if not registry.available(tid):
        raise ApiError(409, '请先恢复回收或已取消的任务')
    if action == 'undo':
        return undo(db, uid, tid, body['decision_id'], tasks, registry, ApiError)
    other = body['other_id']
    if other not in registry.tasks:
        raise ApiError(404, '另一任务不存在')
    pair = next((item for item in registry.matches(tid, registry.facts[tid]) if item['task_id'] == other), None)
    if not pair:
        raise ApiError(409, '这两项已不在待确认列表，请刷新')
    if action == 'different':
        link = None
        for source, target in ((tid, other), (other, tid)):
            if registry.tasks[source].get('relatedTaskId') == target:
                registry.tasks[source].pop('relatedTaskId')
                link = dict(source=source, target=target)
        return event_store.add_decision(db, uid, 'different', tid, other, link)
    if pair['relation'] == 'change':
        raise ApiError(409, '变更通知只关联原任务，请核对后单独编辑')
    focus = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='focus'", (uid,)).fetchone()
    if ((focus and json.loads(focus[0]).get('taskId') == other)
            or any(t.get('dependsOn') == other for t in tasks)):
        raise ApiError(409, '另一任务仍有专注或依赖关联，请先解除关联')
    return event_store.merge(db, uid, tasks, registry.tasks[tid], registry.tasks[other])


def route(handler, db, uid, path, body, ApiError):
    if path == '/api/tasks/duplicates/summary' and handler.command == 'GET':
        db.execute('BEGIN')
        handler.reply(200, summary(db, uid))
        return True
    match = PATH.fullmatch(path)
    if not match:
        return False
    tid, action = unquote(match[1]), match[2]
    if handler.command == 'GET' and not action:
        db.execute('BEGIN')
        pairs = {}
        result = view(db, uid, tid, task_operations.workspace(db, uid),
                      task_operations.generation(db, uid), ApiError, pairs=pairs)
        db.commit()
        if event_advice.annotate(result['items'], pairs):
            db.execute('BEGIN')
            current = task_operations.workspace(db, uid)
            generation = task_operations.generation(db, uid)
            if (current['version'], generation) != (result['tasks_version'], result['generation']):
                result = view(db, uid, tid, current, generation, ApiError)
        handler.reply(200, result)
        return True
    if handler.command != 'POST' or not action:
        raise ApiError(404, '重复项接口不存在')
    require_request(body, action, tid, uid, ApiError)
    db.execute('BEGIN IMMEDIATE')
    generation = task_operations.generation(db, uid)
    if generation != body['generation']:
        raise ApiError(409, '任务数据已清空，请刷新')
    fingerprint = event_store.digest([tid, action, body])
    receipt = db.execute('SELECT fingerprint,decision_id FROM event_receipts WHERE user_id=? AND operation_id=?',
                         (uid, body['operation_id'])).fetchone()
    if receipt:
        if receipt['fingerprint'] != fingerprint:
            raise ApiError(409, '操作编号已用于其他请求')
        did = receipt['decision_id']
        current = task_operations.workspace(db, uid)
    else:
        # Replay uses the latest snapshot, but a new decision consumes exactly
        # the version the student reviewed, even when only metadata changes.
        expected = dict(owner=body['owner'], generation=generation, version=body['tasks_version'])
        # Hiding a mail item is not negative sender feedback. Undo may also
        # reveal an existing task with a historical completion.
        with task_operations.task_write(db, uid, ApiError, expected=expected, advance_on_noop=True,
                                        record_usage=False) as (current, previous):
            did = decide(db, uid, tid, action, body, current['value'], ApiError)
        submission_runtime.manual_task_write(db, uid, current['value'], previous=previous)
        db.execute('INSERT INTO event_receipts VALUES(?,?,?,?)', (uid, body['operation_id'], fingerprint, did))
    handler.reply(200, dict(contract_version=VERSION, owner=uid, generation=generation, task_id=tid,
                            operation_id=body['operation_id'], decision_id=did, replayed=bool(receipt), tasks=current))
    return True
