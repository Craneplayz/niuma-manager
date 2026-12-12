"""Small, account-bound views of the existing preferences and feedback collections."""
import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import task_operations


def preferences(db, uid):
    row = db.execute("SELECT value,version FROM workspace WHERE user_id=? AND name='preferences'", (uid,)).fetchone()
    record = (dict(value=json.loads(row['value']), version=row['version']) if row else
              dict(value=dict(askCompletionMinutes=False), version=0))
    return dict(taskWriteOwner=uid, preferences=record)


def remove_tasks(db, uid, deleted):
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


def can_record(task):
    return (task.get('status') == 'completed' and not task.get('recycleBin')
            and task.get('content_type') != 'notice')


def valid_minutes(minutes):
    return type(minutes) in (int, float) and 0 < minutes <= 100000


def route(handler, db, uid, path, body, ApiError):
    if path != '/api/completion-minutes' or handler.command not in ('GET', 'PUT'):
        return False
    writing = handler.command == 'PUT'
    if writing:
        if (set(body) != {'taskId', 'actualMinutes', 'owner', 'generation', 'version', 'feedbackVersion'}
                or not valid_minutes(body['actualMinutes'])
                or type(body['feedbackVersion']) is not int or body['feedbackVersion'] < 0):
            raise ApiError(400, '实际用时或版本格式不正确')
        task_id = body['taskId']
    else:
        query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
        if set(query) != {'taskId'} or len(query['taskId']) != 1:
            raise ApiError(400, '请指定一个任务')
        task_id = query['taskId'][0]
    if not isinstance(task_id, str) or not task_id.strip():
        raise ApiError(400, '任务编号不正确')

    if writing:
        # Pin eligibility and feedback to one task snapshot. A minutes-only
        # edit changes feedbackVersion, never the task or proposal version.
        with task_operations.task_write(db, uid, ApiError, expected=body) as (tasks, _):
            result = _minutes(db, uid, task_id, tasks, body, ApiError)
    else:
        db.execute('BEGIN')
        result = _minutes(db, uid, task_id, task_operations.workspace(db, uid), None, ApiError)
    handler.reply(200, result)
    return True


def _minutes(db, uid, task_id, tasks, body, ApiError):
    task = next((t for t in tasks['value'] if t['id'] == task_id), None)
    if not task or task.get('recycleBin'):
        raise ApiError(404, '找不到该任务')
    if not can_record(task):
        raise ApiError(409, '仅可填写已完成作业的实际用时')
    row = db.execute("SELECT value,version FROM workspace WHERE user_id=? AND name='feedback'", (uid,)).fetchone()
    version = row['version'] if row else 0
    entries = json.loads(row['value']) if row else []
    if body is not None:
        if version != body['feedbackVersion']:
            raise ApiError(409, '实际用时已在其他窗口修改，请重新读取')
        minutes = body['actualMinutes']
        entries = [entry for entry in entries if entry['taskId'] != task_id]
        entries.append(dict(taskId=task_id, actualMinutes=minutes, recordedAt=datetime.now(timezone.utc).isoformat()))
        version += 1
        db.execute("""INSERT INTO workspace VALUES(?,'feedback',?,?)
                      ON CONFLICT(user_id,name) DO UPDATE SET value=excluded.value,version=excluded.version""",
                   (uid, json.dumps(entries), version))
    else:
        minutes = next((entry['actualMinutes'] for entry in entries if entry['taskId'] == task_id), None)
    return dict(taskId=task_id, actualMinutes=minutes, feedbackVersion=version, owner=uid,
                generation=task_operations.generation(db, uid), version=tasks['version'])
