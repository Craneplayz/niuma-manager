"""Account-scoped, additive backup restore. Previews store no files or database rows."""
import hashlib
import hmac
import json
import secrets
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone

import backup_format
import planning_api
import task_operations
import timetable
from server import event_store

REQUESTS = {f'/api/backup/{name}': backup_format.validator(name + 'Request')
            for name in ('export', 'preview', 'apply')}
TOO_LARGE = '文件太大，请选择不超过 2 MB 的备份文件。'


def read_body(handler, Error):
    size = int(handler.headers.get('Content-Length', '0'))
    # JSON.stringify escapes quotes, backslashes and line breaks in the file string.
    if not 0 < size <= 2 * backup_format.MAX_BYTES + 1024:
        handler.close_connection = True
        if size > 0:
            raise Error(413, TOO_LARGE)
        raise Error(400, backup_format.INVALID_REQUEST)
    return backup_format.parse_json(handler.rfile.read(size), Error)


def _busy(intervals):
    """Count starts before the right boundary minus ends at/before the left."""
    starts = sorted(s for s, _ in intervals)
    ends = sorted(e for _, e in intervals)
    return lambda start, end: bisect_left(starts, end) > bisect_right(ends, start)


def _bookings(task, now):
    if task.get('recycleBin') or task.get('status') in ('completed', 'cancelled'):
        return []
    slots = [planning_api.plan_interval(plan) for plan in task['plans']]
    return [(start, end) for start, end in slots if end > now]


def _classes(table):
    return [timetable.event_window(event) for event in timetable.occurrences([table])]


def _compare(kind, entry, title, saved):
    item = dict(kind=kind, id=entry['id'], title=title)
    if saved is None:
        return dict(item, status='new', reason='将新增')
    if saved == entry:
        return dict(item, status='duplicate', reason='已有相同记录，跳过')
    return dict(item, status='conflict', reason='相同编号的内容已变化，保留现有记录')


def _conflict(item, reason):
    item.update(status='conflict', reason=reason)


def _compare_tables(current, incoming, booked):
    by_id = {t['id']: t for t in current}
    items = []
    accepted = list(current)
    for table in incoming:
        title = f"课表 {table['firstMonday']} 至 {table['lastDate']}"
        item = _compare('timetable', table, title, by_id.get(table['id']))
        if item['status'] == 'new':
            if len(accepted) >= 8:
                _conflict(item, '最多保存 8 份课表，跳过此课表')
            elif any(booked(start, end) for start, end in _classes(table)):
                _conflict(item, '课表与当前账号的学习安排重叠，跳过此课表')
            else:
                accepted.append(table)
        items.append(item)
    return items, accepted


def _compare_tasks(current, portable, incoming, order, busy, now, reserved):
    saved = {row['id'] for row in current}
    by_id = {t['id']: t for t in portable}
    if len(by_id) != len(current):
        raise ValueError('ambiguous portable task IDs')
    local = {t['id']: row['id'] for t, row in zip(portable, current)}
    items, slots = {}, []
    dependencies = {}
    for task in incoming:
        key = task['id']
        item = items[key] = _compare('task', task, task['title'], by_id.get(key))
        dependencies[key] = task.get('dependsOn')
        if key in reserved:
            _conflict(item, '此任务已合并，跳过恢复。如需分开请先撤销合并')
        elif key in saved and key != local.get(key):
            _conflict(item, '编号与当前账号的其他任务冲突，跳过此任务')
        elif item['status'] == 'duplicate':
            item['localId'] = local[key]
        elif item['status'] == 'new':
            bookings = _bookings(task, now)
            if any(busy(start, end) for start, end in bookings):
                _conflict(item, '学习安排与已有安排、课程或考试重叠，跳过整个任务')
            else:
                slots.extend((start, end, key) for start, end in bookings)

    # Do not choose a winner based on input order when two new bookings overlap.
    latest = None
    for start, end, key in sorted(slots):
        if latest and start < latest[0]:
            for tid in (latest[1], key):
                _conflict(items[tid], '备份中的学习安排相互重叠，跳过整个任务')
        if not latest or latest[0] < end:
            latest = end, key
    for key in order:
        dep = dependencies[key]
        if dep and items[dep]['status'] == 'conflict' and items[key]['status'] != 'conflict':
            _conflict(items[key], '前置任务有冲突，无法安全关联')
    return list(items.values())


def _summary(guard, tasks, tables, reserved, data, order, Error):
    now = datetime.now(timezone.utc)
    try:
        booked = [interval for task in tasks for interval in _bookings(task, now)]
        table_items, accepted = _compare_tables(tables, data['timetables'], _busy(booked))
        occupied = booked + [slot for table in accepted for slot in _classes(table)]
        portable = backup_format.portable_tasks(tasks)
        task_items = _compare_tasks(tasks, portable, data['tasks'], order, _busy(occupied), now, reserved)
        items = task_items + table_items
        merged = portable + [t for t, item in zip(data['tasks'], task_items) if item['status'] == 'new']
        too_large = backup_format.exceeds_capacity(merged, accepted)
    except (KeyError, ValueError, OverflowError, TypeError):
        raise Error(409, '已有任务或课表异常，无法安全比较，请核对当前数据') from None
    counts = {status: sum(i['status'] == status for i in items) for status in ('new', 'duplicate', 'conflict')}
    warnings = ['备份不含来源证据、附件和规划提案。恢复后来源显示为“备份恢复”，无法追溯或同步原来源。',
                '不会恢复账号配置或推送订阅。新任务遵循当前账号的提醒设置。']
    if too_large:
        warnings.append('合并后将超过单份备份的 2 MB 或 5000 条任务上限，暂时无法整份导出。请先保存现有数据的备份。')
    if any('retiredStepId' in p for t in data['tasks'] for p in t['plans']):
        warnings.append('部分安排对应的旧步骤已移除。保留时段，不抵扣新步骤工时。')
    return dict(guard, counts=counts, items=items, warnings=warnings)


def _token(session, file, summary):
    # Bind the exact bytes and all displayed decisions to the authenticated session.
    digest = hashlib.sha256(file.encode()).digest()
    payload = json.dumps(summary, sort_keys=True, ensure_ascii=False).encode()
    return hmac.new(session.encode(), backup_format.VERSION.encode() + b'\0' + digest + payload, hashlib.sha256).hexdigest()


def _snapshot(db, uid, tasks):
    tables = timetable.read(db, uid)
    guard = dict(owner=uid, generation=task_operations.generation(db, uid),
                 version=tasks['version'], timetableVersion=tables['version'])
    return tables, guard, event_store.merged_task_ids(db, uid)


def _restore_tasks(rows, incoming, items, reserved, Error):
    # Allocate every ID before resolving references, including forward references.
    local = {i['id']: i['localId'] for i in items if i['kind'] == 'task' and i['status'] == 'duplicate'}
    used = reserved | {row['id'] for row in rows} | {row.get('backupId') for row in rows} | {t['id'] for t in incoming}
    for item in items:
        if item['kind'] == 'task' and item['status'] == 'new':
            identifier = secrets.token_hex(16)
            if identifier in used:
                raise Error(409, '任务编号分配冲突，请重新预览')
            used.add(identifier)
            local[item['id']] = item['localId'] = identifier
    for task, item in zip(incoming, items):
        if item['status'] != 'new':
            continue
        restored = dict(task, id=item['localId'], backupId=task['id'], source='备份恢复')
        if 'completionInstant' in restored:
            restored['completedAt'] = restored.pop('completionInstant')
        if task.get('dependsOn'):
            restored['dependsOn'] = local[task['dependsOn']]
        for plan in restored['plans']:
            if 'retiredStepId' in plan:
                plan['stepId'] = plan.pop('retiredStepId')
        rows.append(restored)


def _apply(db, uid, session, body, data, order, Error):
    # Historical completions are not today's actions. Recheck the preview under the write lock.
    with task_operations.task_write(db, uid, Error, record_usage=False) as (tasks, previous):
        tables, guard, reserved = _snapshot(db, uid, tasks)
        result = _summary(guard, tasks['value'], tables['value'], reserved, data, order, Error)
        if not hmac.compare_digest(body['previewToken'], _token(session, body['file'], result)):
            raise Error(409, '文件、账号或工作区已变化，请重新预览后确认')
        items = result['items']
        _restore_tasks(tasks['value'], data['tasks'], items, reserved, Error)
        imported = len(tasks['value']) - len(previous)
        if imported:
            event_store.manual_write(db, uid, previous, tasks['value'], Error)
        added = [t for t, item in zip(data['timetables'], items[len(data['tasks']):]) if item['status'] == 'new']
        if added:
            result['timetableVersion'] += 1
            timetable.write(db, uid, tables['value'] + added, result['timetableVersion'])
        result['imported'] = dict(tasks=imported, timetables=len(added))
    result['version'] = tasks['version']
    for item in items:
        if item['status'] == 'new':
            item['reason'] = '已新增'
    return result


def route(handler, db, uid, session, path, body, Error):
    if path not in REQUESTS:
        return False
    if handler.command != 'POST':
        raise Error(405, '请从设置中的“数据与备份”进行操作。')
    if isinstance(body.get('file'), str) and len(body['file'].encode()) > backup_format.MAX_BYTES:
        raise Error(413, TOO_LARGE)
    if not REQUESTS[path].is_valid(body):
        if path == '/api/backup/apply':
            raise Error(400, '无法确认这次恢复，请重新选择备份文件并预览。')
        if path == '/api/backup/preview':
            raise Error(400, backup_format.INVALID_FILE)
        raise Error(400, backup_format.INVALID_REQUEST)
    if body['owner'] != uid:
        raise Error(409, '账号已切换，请重新打开备份面板')
    if path == '/api/backup/apply':
        data, order = backup_format.parse_file(body['file'], Error)
        handler.reply(200, _apply(db, uid, session, body, data, order, Error))
        return True
    db.execute('BEGIN')
    tasks = task_operations.workspace(db, uid)
    tables, guard, reserved = _snapshot(db, uid, tasks)
    db.commit()
    if path == '/api/backup/export':
        result = backup_format.export(tasks['value'], tables['value'], Error)
    else:
        data, order = backup_format.parse_file(body['file'], Error)
        result = _summary(guard, tasks['value'], tables['value'], reserved, data, order, Error)
        result['previewToken'] = _token(session, body['file'], result)
    handler.reply(200, result)
    return True
