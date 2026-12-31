"""Account-scoped study planning, proposal acceptance and calendar reads."""
import json
import math
import secrets
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

if __package__:
    from . import planning, task_operations, timetable
else:
    import planning
    import task_operations
    import timetable

from server import model_experiment, model_queue
from task_planning import planning_harness, scheduling

TZ = timezone(timedelta(hours=8))
GUARD = {'owner', 'version', 'generation'}
DEFAULT = dict(startTime='19:00', endTime='22:00', weekdays=[1, 2, 3, 4, 5])


def _time(value):
    if not isinstance(value, str):
        raise ValueError('invalid time')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.utcoffset() is None:
        raise ValueError('missing UTC offset')
    return stamp.astimezone(TZ)


def plan_interval(plan):
    start = _time(plan['startAt'])
    end = _time(plan['endAt']) if plan.get('endAt') else start + timedelta(hours=1)
    if end <= start:
        raise ValueError('invalid interval')
    return start, end


def _unavailable(values, Error):
    if not isinstance(values, list) or len(values) > 366:
        raise Error(400, '本次不可用时间须为最多 366 个时段')
    result = []
    try:
        for index, item in enumerate(values):
            if not isinstance(item, dict) or set(item) != {'startAt', 'endAt'} or not item['endAt']:
                raise ValueError()
            start, end = plan_interval(item)
            result.append(dict(id=f'unavailable:{index}', taskId=f'unavailable:{index}', title='本次不可用',
                               startAt=start.isoformat(), endAt=end.isoformat(), isLocked=True, origin='manual'))
    except (ValueError, OverflowError):
        raise Error(400, '不可用时段须包含带时区且先后有效的起止时间') from None
    return result


def _planning_deadline(due, Error):
    """Normalize legacy workspace dates on the planning copy only."""
    if not isinstance(due, str) or not due:
        return due
    try:
        if len(due) == 10 and date.fromisoformat(due).isoformat() == due:
            return dict(date=due, precision='date')
        stamp = _time(task_operations.stored_deadline(due))
        return dict(date=stamp.date().isoformat(), precision='datetime',
                    time=stamp.time().isoformat(timespec='auto' if stamp.second or stamp.microsecond else 'minutes'))
    except (ValueError, OverflowError):
        raise Error(409, '已有任务的截止时间异常，请核对后再规划') from None


def _eligible(task, replan, selected):
    if task.get('recycleBin') or task_operations.is_completed(task) or task.get('status') == 'cancelled' or task.get('content_type') == 'notice':
        return False
    if selected is not None:
        if task['id'] not in selected:
            return False
        if not task.get('due'):
            # Report an explicitly chosen event without releasing its bookings.
            return bool(task.get('eventAt'))
    if task.get('planningExcluded') and not (replan and selected is not None):
        return False
    steps = task['subtasks']
    if steps and all(isinstance(s, dict) and s.get('status') == 'completed' for s in steps):
        return False
    return replan or not task['plans']


def _bookings(tasks, replaceable, now, Error):
    fixed, candidates = [], []
    for task in tasks:
        if task.get('recycleBin') or task.get('status') == 'cancelled':
            continue
        ids = set()
        for plan in task['plans']:
            try:
                if (not isinstance(plan, dict) or not isinstance(plan.get('id'), str) or not plan['id']
                        or plan['id'] in ids or type(plan.get('isLocked', False)) is not bool):
                    raise ValueError()
                ids.add(plan['id'])
                start, end = plan_interval(plan)
            except (KeyError, ValueError, OverflowError):
                raise Error(409, '已有学习安排的编号或时间异常，请核对后再规划') from None
            if task_operations.is_completed(task) and start > now:
                continue
            movable = task['id'] in replaceable and not plan.get('isLocked') and start > now
            entry = dict(plan, taskId=task['id'], startAt=start.isoformat(), endAt=end.isoformat())
            (candidates if movable else fixed).append(entry)
    return fixed, candidates


def _snapshot(db, uid, body, Error):
    replan = body.get('replan', False)
    ids = body.get('taskIds')
    if type(replan) is not bool or set(body) - GUARD - {'taskIds', 'replan', 'availability', 'unavailable'}:
        raise Error(400, '规划选项不正确')
    if 'taskIds' in body and (not isinstance(ids, list) or not ids
            or any(not isinstance(tid, str) or not tid for tid in ids) or len(ids) != len(set(ids))):
        raise Error(400, '规划任务范围不正确')
    selected = set(ids) if ids else None
    unavailable = _unavailable(body.get('unavailable', []), Error)
    db.execute('BEGIN')
    snapshot = task_operations.workspace(db, uid)
    tasks = snapshot['value']
    if GUARD.intersection(body):
        task_operations.check_snapshot(db, uid, body, snapshot['version'], Error)
    by_id = {t['id']: t for t in tasks}
    if selected and any(tid not in by_id or by_id[tid].get('recycleBin')
                        or replan and (task_operations.is_completed(by_id[tid]) or by_id[tid].get('status') == 'cancelled')
                        for tid in selected):
        raise Error(400, '所选任务不存在或无法规划')
    pending = [t for t in tasks if _eligible(t, replan, selected)]
    if not pending:
        raise Error(400, '没有需要规划的任务')
    events = [t for t in pending if selected is not None and not t.get('due')]
    if events:
        pending = [t for t in pending if t.get('due')]
    now = datetime.now(TZ)
    replaceable = {t['id'] for t in pending if replan and t.get('due')}
    existing, candidates = _bookings(tasks, replaceable, now, Error)
    # The calendar and the work credited to locks must use identical intervals,
    # including the one-hour default for older bookings without an end time.
    fixed = {}
    for booking in existing:
        fixed.setdefault(booking['taskId'], []).append(booking)
    pending = [dict(t, due=_planning_deadline(t.get('due'), Error), plans=fixed.get(t['id'], []))
               for t in pending]
    for task in pending:
        if task['subtasks']:
            task.pop('estimatedMinutes', None)  # Only the unfinished steps are authoritative.
    rows = {r['name']: r for r in db.execute(
        "SELECT name,value,version FROM workspace WHERE user_id=? AND name IN ('availability','feedback')", (uid,))}
    saved = json.loads(rows['availability']['value']) if 'availability' in rows else DEFAULT
    availability = planning.validate_availability(body.get('availability', saved), Error)
    if 'availability' in body and availability != body['availability']:
        raise Error(400, '本次学习时间只接受起止时刻 HH:MM 和星期列表')
    history = json.loads(rows['feedback']['value']) if 'feedback' in rows else []
    guard = dict(owner=uid, version=snapshot['version'], generation=task_operations.generation(db, uid),
                 timetableVersion=timetable.read(db, uid)['version'],
                 availabilityVersion=rows['availability']['version'] if 'availability' in rows else 0)
    existing.extend(timetable.occupied(db, uid))
    db.commit()  # No read/write lock during model admission or execution.
    confirmed = planning_harness.confirmed_estimates(pending)
    targets = [t for t in pending if t['id'] not in confirmed]
    entries = (dict(task=task, recordedAt=f.get('recordedAt'), actualMinutes=f.get('actualMinutes'))
               for f in history if isinstance(f, dict) and isinstance(f.get('taskId'), str)
               and (task := by_id.get(f['taskId'])) and task_operations.is_completed(task)
               and not task.get('recycleBin') and task.get('content_type') != 'notice')
    payload = dict(schemaVersion='2.0', requestId=secrets.token_hex(16), requestedAt=now.isoformat(),
                   timezone='Asia/Shanghai', tasks=pending, existingPlans=existing + unavailable,
                   availability=availability,
                   completionHistory=planning_harness.completion_history(entries, targets) if targets else [])
    return payload, candidates, guard, events


def _check_settings(db, uid, guard, Error):
    if guard.get('timetableVersion', 0) != timetable.read(db, uid)['version']:
        raise Error(409, '课表已变化，请重新规划')
    row = db.execute("SELECT version FROM workspace WHERE user_id=? AND name='availability'", (uid,)).fetchone()
    if guard.get('availabilityVersion', 0) != (row['version'] if row else 0):
        raise Error(409, '学习时间已变化，请重新规划')


def validate_proposal(request, result, Error):
    """Validate both transport modes against the server's scheduling inputs."""
    if (not isinstance(result, dict) or not isinstance(result.get('blocks'), list)
            or not isinstance(result.get('warnings'), list) or not all(isinstance(w, str) for w in result['warnings'])):
        raise Error(502, '规划结果格式不正确')
    tasks = {t['id']: t for t in request['tasks']}
    try:
        estimates = planning_harness.validate_estimates(result, request['tasks'])
    except ValueError:
        raise Error(502, '规划未提供有效工时评估') from None
    known = planning_harness.confirmed_estimates(request['tasks'])
    if any(estimates[tid] != value for tid, value in known.items()):
        raise Error(502, '规划改变了已确认的预计工时')
    requested = _time(request['requestedAt'])
    remaining = {tid: scheduling.minutes_to_schedule(task, requested, estimates[tid]) for tid, task in tasks.items()}
    occupied = sorted(plan_interval(p) for p in request['existingPlans'])
    proposed = []
    totals = dict.fromkeys(tasks, 0)
    availability = request['availability']
    for block in result['blocks']:
        task = tasks.get(block.get('taskId')) if isinstance(block, dict) else None
        if not task or not isinstance(block.get('title'), str) or not block['title'].strip():
            raise Error(502, '规划返回未知任务')
        start, end = (datetime.fromisoformat(block[k]) for k in ('startAt', 'endAt'))
        if start.utcoffset() != TZ.utcoffset(None) or end.utcoffset() != TZ.utcoffset(None):
            raise Error(502, '规划时间格式错误')
        if (start >= end or start < requested or start.date() != end.date()
                or (start.weekday() + 1) % 7 not in availability['weekdays']
                or start.time() < time.fromisoformat(availability['startTime'])
                or end.time() > time.fromisoformat(availability['endTime'])):
            raise Error(502, '规划结果违反可用时间')
        deadline = scheduling.due_at(task, TZ)
        if not deadline or end > deadline:
            raise Error(502, '规划结果缺少截止时间或超过真实截止时间')
        proposed.append((start, end))
        totals[task['id']] += (end - start).total_seconds() / 60
        if totals[task['id']] > remaining[task['id']] + 1e-6:
            raise Error(502, '计划超过尚需安排的工时')
    # Existing bookings may overlap one another. Only a clash with a new
    # interval matters. Endpoints that merely touch are allowed.
    cursor, previous_end = 0, None
    for start, end in sorted(proposed):
        while cursor < len(occupied) and occupied[cursor][1] <= start:
            cursor += 1
        if ((previous_end is not None and start < previous_end)
                or (cursor < len(occupied) and occupied[cursor][0] < end)):
            raise Error(502, '规划结果存在时间冲突')
        previous_end = end
    gaps = []
    for tid, task in tasks.items():
        missing = remaining[tid] - totals[tid]
        if missing <= 1e-6:
            continue
        gaps.append(dict(taskId=tid, missingMinutes=math.ceil(missing - 1e-6),
                         reason='insufficient_time' if task.get('due') else 'no_deadline'))
        if task.get('due') and not any(w.startswith(task['title'] + '：') for w in result['warnings']):
            result['warnings'].append(task['title'] + '：未全部安排，请检查可用时间或截止时间')
    return gaps


def _finalize(request, result, candidates, Error):
    """Keep bookings that crossed the clock or have no replacement, then reallocate locally."""
    gaps = validate_proposal(request, result, Error)
    ready = datetime.now(TZ)
    stale = any(_time(b['startAt']) < ready + timedelta(minutes=1) for b in result['blocks'])
    movable = candidates
    by_id = {task['id']: task for task in request['tasks']}
    rebuilt = False
    # Reserving more original bookings can cause another task to lose its last new block.
    # Each pass removes at least one candidate or consumes the single clock refresh.
    while True:
        scheduled = {b['taskId'] for b in result['blocks']}
        retained = [p for p in movable if p['taskId'] not in scheduled or _time(p['startAt']) <= ready]
        if not retained and not stale:
            break
        # Compare before reserving time. A partial legacy allocation must stand on
        # its own, including the conflict check against bookings it did not replace.
        legacy = (not rebuilt and bool(retained)
                  and result['blocks'] != scheduling.build_proposal(request, result['estimates'])['blocks'])
        request['existingPlans'].extend(retained)
        movable = [p for p in movable if p['taskId'] in scheduled and _time(p['startAt']) > ready]
        if legacy:
            gaps = validate_proposal(request, result, Error)
            if not stale:
                break
        # Only the planning copy treats retained future work like a lock. This
        # credits even a non-overlapping booking without changing its saved state.
        for plan in retained:
            if _time(plan['startAt']) > ready:
                by_id[plan['taskId']]['plans'].append(dict(plan, isLocked=True))
        request['requestedAt'] = ready.isoformat()
        result = scheduling.build_proposal(request, result['estimates'])
        rebuilt = True
        stale = False
    if rebuilt:
        gaps = validate_proposal(request, result, Error)
    replacements = {}
    for plan in movable:
        replacements.setdefault(plan['taskId'], []).append(plan['id'])
    return dict(estimates=result['estimates'], warnings=result['warnings'], shortfalls=gaps,
                blocks=scheduling.link_steps(request, result['blocks']),
                priorityOrder=planning.priority_explanations(request, result['estimates']),
                replannedTaskIds=list(replacements)), replacements


def _generate(db, uid, payload, candidates, Error):
    skipped = []
    try:
        result, exposure = model_experiment.run(db, uid, 'estimation', planning.plan, payload, Error)
    except Error as error:
        # Never hide a bad model result, a conflict or a cancelled request.
        if error.status != 503 or model_queue.disconnected():
            raise
        confirmed = planning_harness.confirmed_estimates(payload['tasks'])
        if not confirmed:
            raise
        skipped = [t['id'] for t in payload['tasks'] if t['id'] not in confirmed]
        payload['tasks'] = [t for t in payload['tasks'] if t['id'] in confirmed]
        # An unestimated task keeps every booking, even when replan was requested.
        payload['existingPlans'].extend(p for p in candidates if p['taskId'] not in confirmed)
        candidates = [p for p in candidates if p['taskId'] in confirmed]
        payload['requestedAt'] = datetime.now(TZ).isoformat()
        result = scheduling.build_proposal(payload, confirmed)
        exposure = None
    response, replacements = _finalize(payload, result, candidates, Error)
    if skipped:
        response['shortfalls'].extend(dict(taskId=tid, reason='no_estimate', missingMinutes=None) for tid in skipped)
        response['warnings'].append(f'自动估时暂不可用，已跳过 {len(skipped)} 项任务。请先拆解或填写预计用时。')
    return response, replacements, exposure


def _preview(db, uid, body, Error):
    payload, candidates, guard, events = _snapshot(db, uid, body, Error)
    try:
        if payload['tasks']:
            response, replacements, exposure = _generate(db, uid, payload, candidates, Error)
        else:
            empty = dict(estimates={}, blocks=[], warnings=[])
            response, replacements = _finalize(payload, empty, candidates, Error)
            exposure = None
        known = planning_harness.confirmed_estimates(events)
        response['estimates'].update(known)
        for task in events:
            response['shortfalls'].append(dict(taskId=task['id'], reason='no_deadline',
                                               missingMinutes=known.get(task['id'])))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        raise Error(502, '规划结果无效，任务未修改') from None
    response.update(guard, requestId=payload['requestId'])
    db.execute('BEGIN IMMEDIATE')
    row = db.execute("SELECT version FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    task_operations.check_snapshot(db, uid, guard, row['version'] if row else 0, Error)
    _check_settings(db, uid, guard, Error)
    db.execute('INSERT INTO proposals VALUES(?,?,?,?,0)', (response['requestId'], uid, guard['version'],
               json.dumps(dict(response, replacePlanIds=replacements))))
    model_experiment.accept(db, exposure, 'success')
    return response


def _apply(db, uid, body, Error):
    if set(body) - GUARD - {'requestId'}:
        raise Error(400, '请仅提交确认编号和任务版本')
    expected = body if GUARD.intersection(body) else None
    # Preserve legacy apply receipts, including an empty preview advancing its version once.
    with task_operations.task_write(db, uid, Error, expected=expected, advance_on_noop=True) as (snapshot, _):
        result = task_operations.claim_proposal(db, uid, body.get('requestId'), snapshot['version'], Error)
        _check_settings(db, uid, result, Error)
        timetable.assert_no_conflicts(result['blocks'], db, uid, Error)
        now = datetime.now(TZ)
        tasks = {task['id']: task for task in snapshot['value']}
        scheduled = {b['taskId'] for b in result['blocks']}
        for tid, ids in result.get('replacePlanIds', {}).items():
            if tid not in scheduled or tid not in tasks:
                raise Error(409, '原安排没有对应的新时段，请重新规划')
            plans = tasks[tid]['plans']
            old = [p for p in plans if p['id'] in ids]
            if len(old) != len(ids) or any(p.get('isLocked') or _time(p['startAt']) <= now for p in old):
                raise Error(409, '原安排已锁定、变化或已经开始，请重新生成提案')
            tasks[tid]['plans'] = [p for p in plans if p['id'] not in ids]
        for block in result['blocks']:
            if _time(block['startAt']) <= now:
                raise Error(409, '规划时段已过期，请重新规划')
            task = tasks[block['taskId']]
            task['plans'].append(dict(id=secrets.token_hex(16), title=block['title'], startAt=block['startAt'],
                                      endAt=block['endAt'], origin='ai', isLocked=False,
                                      proposalId=body['requestId'], stepId=block.get('stepId')))
    return snapshot


def _blocks(db, uid, url, Error):
    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    try:
        if set(query) != {'from', 'to'} or any(len(v) != 1 for v in query.values()):
            raise ValueError()
        bounds = [query[key][0] for key in ('from', 'to')]
        left, right = [datetime.combine(date.fromisoformat(v), time.min, TZ) for v in bounds]
        if left >= right or [left.date().isoformat(), right.date().isoformat()] != bounds:
            raise ValueError()
    except ValueError:
        raise Error(400, '请提供有效的北京时间起止日期，格式为 YYYY-MM-DD，结束日不含在内') from None
    db.execute('BEGIN')
    snapshot = task_operations.workspace(db, uid)
    generation = task_operations.generation(db, uid)
    db.commit()
    blocks, warnings = [], []
    for task in snapshot['value']:
        if task.get('recycleBin') or task.get('status') == 'cancelled':
            continue
        for plan in task['plans']:
            try:
                if not isinstance(plan, dict) or not isinstance(plan.get('id'), str) or not plan['id']:
                    raise ValueError()
                start, end = plan_interval(plan)
            except (KeyError, ValueError, OverflowError):
                warnings.append(f"{task['title']} 有无法读取的历史安排，请核对任务")
                continue
            if start < right and left < end:
                blocks.append(dict(id=plan['id'], title=plan.get('title') or task['title'], taskId=task['id'],
                                   taskStatus=task.get('status'), stepId=plan.get('stepId'),
                                   proposalId=plan.get('proposalId'), startAt=start.isoformat(), endAt=end.isoformat(),
                                   isLocked=plan.get('isLocked') is True, origin=plan.get('origin')))
    blocks.sort(key=lambda b: (b['startAt'], b['taskId'], b['id']))
    return dict(owner=uid, version=snapshot['version'], generation=generation, blocks=blocks, warnings=warnings)


def _lock(db, uid, body, Error):
    if (set(body) != GUARD | {'taskId', 'blockId', 'isLocked'} or type(body['isLocked']) is not bool
            or any(not isinstance(body[k], str) or not body[k] for k in ('taskId', 'blockId'))):
        raise Error(400, '请提供任务、学习时段和锁定状态')
    with task_operations.task_write(db, uid, Error, expected=body) as (snapshot, _):
        task = next((t for t in snapshot['value'] if t['id'] == body['taskId'] and not t.get('recycleBin')
                     and t.get('status') != 'cancelled'), None)
        plans = [p for p in task['plans'] if isinstance(p, dict) and p.get('id') == body['blockId']] if task else []
        if not plans:
            raise Error(404, '学习时段不存在')
        if len(plans) != 1:
            raise Error(409, '学习时段编号不唯一，未修改安排')
        if plans[0].get('isLocked', False) != body['isLocked']:
            plans[0]['isLocked'] = body['isLocked']
    return snapshot


def route(handler, db, uid, path, body, Error):
    if path == '/api/planning/blocks' and handler.command == 'GET':
        result = _blocks(db, uid, handler.path, Error)
    elif path == '/api/planning/blocks/lock' and handler.command == 'POST':
        result = _lock(db, uid, body, Error)
    elif path == '/api/planning/proposals' and handler.command == 'POST':
        result = _preview(db, uid, body, Error)
    elif path == '/api/planning/apply' and handler.command == 'POST':
        result = _apply(db, uid, body, Error)
    else:
        return False
    handler.reply(200, result)
    return True
