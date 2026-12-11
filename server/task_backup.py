"""Account-scoped, additive backup restore. Previews store no files or database rows."""
import hashlib
import hmac
import json
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone

import backup_format
import planning_api
import task_operations
import timetable

REQUESTS = {f'/api/backup/{name}': backup_format.validator(name + 'Request')
            for name in ('export', 'preview', 'apply')}


def read_body(handler, Error):
    size = int(handler.headers.get('Content-Length', '0'))
    # JSON.stringify escapes quotes, backslashes and line breaks in the file string.
    if not 0 < size <= 2 * backup_format.MAX_BYTES + 1024:
        handler.close_connection = True
        raise Error(413 if size > 0 else 400, '备份请求大小无效，文件上限为 2 MB')
    return backup_format.parse_json(handler.rfile.read(size).decode('utf-8'), Error)


def _busy(intervals):
    """Count starts before the right boundary minus ends at/before the left."""
    starts = sorted(s for s, _ in intervals)
    ends = sorted(e for _, e in intervals)
    return lambda start, end: bisect_left(starts, end) > bisect_right(ends, start)


def _bookings(task, now):
    if task.get('recycleBin') or task['status'] in ('completed', 'cancelled'):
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


def _compare_tasks(current, incoming, order, busy, now):
    saved = {row['id'] for row in current}
    portable = backup_format.portable_tasks(current)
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
        if key in saved and key != local.get(key):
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


def _summary(guard, tasks, tables, data, order, Error):
    now = datetime.now(timezone.utc)
    try:
        booked = [interval for task in tasks for interval in _bookings(task, now)]
        table_items, accepted = _compare_tables(tables, data['timetables'], _busy(booked))
        occupied = booked + [slot for table in accepted for slot in _classes(table)]
        items = _compare_tasks(tasks, data['tasks'], order, _busy(occupied), now) + table_items
    except (KeyError, ValueError, OverflowError, TypeError):
        raise Error(409, '已有任务或课表异常，无法安全比较，请核对当前数据') from None
    counts = {status: sum(i['status'] == status for i in items) for status in ('new', 'duplicate', 'conflict')}
    warnings = ['备份不含来源证据、附件和规划提案。恢复后来源显示为“备份恢复”，无法追溯或同步原来源。',
                '不会恢复账号配置或推送订阅。新任务遵循当前账号的提醒设置。']
    if any('retiredStepId' in p for t in data['tasks'] for p in t['plans']):
        warnings.append('部分安排对应的旧步骤已移除。保留时段，不抵扣新步骤工时。')
    return dict(guard, counts=counts, items=items, warnings=warnings)


def _token(session, file, summary):
    # Bind the exact bytes and all displayed decisions to the authenticated session.
    digest = hashlib.sha256(file.encode()).digest()
    payload = json.dumps(summary, sort_keys=True, ensure_ascii=False).encode()
    return hmac.new(session.encode(), b'task-backup/0.1\0' + digest + payload, hashlib.sha256).hexdigest()


def _snapshot(db, uid, tasks):
    tables = timetable.read(db, uid)
    guard = dict(owner=uid, generation=task_operations.generation(db, uid),
                 version=tasks['version'], timetableVersion=tables['version'])
    return tables, guard


def route(handler, db, uid, session, path, body, Error):
    if path not in REQUESTS or path == '/api/backup/apply':
        return False
    if handler.command != 'POST':
        raise Error(405, '备份操作请使用 POST')
    if isinstance(body.get('file'), str) and len(body['file'].encode()) > backup_format.MAX_BYTES:
        raise Error(413, '备份文件超过 2 MB')
    if not REQUESTS[path].is_valid(body):
        raise Error(400, '备份请求字段不正确，请重新选择文件')
    if body['owner'] != uid:
        raise Error(409, '账号已切换，请重新打开备份面板')
    db.execute('BEGIN')
    tasks = task_operations.workspace(db, uid)
    tables, guard = _snapshot(db, uid, tasks)
    db.commit()
    if path == '/api/backup/export':
        result = backup_format.export(tasks['value'], tables['value'], Error)
    else:
        data, order = backup_format.parse_file(body['file'], Error)
        result = _summary(guard, tasks['value'], tables['value'], data, order, Error)
        result['previewToken'] = _token(session, body['file'], result)
    handler.reply(200, result)
    return True
