"""Read one Beijing calendar week of the current user's saved work and focus history."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
from urllib.parse import parse_qs, urlsplit

import completion_minutes
import focus_history
import task_operations

TZ = timezone(timedelta(hours=8))


def _date(value):
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError('not a calendar date')
    return day


def week_bounds(path, today, ApiError):
    query = parse_qs(urlsplit(path).query, keep_blank_values=True)
    try:
        if query and (set(query) != {'week'} or len(query['week']) != 1):
            raise ValueError()
        day = _date(query['week'][0]) if query else today
        monday = day - timedelta(days=day.weekday())
        return monday, monday + timedelta(days=7)
    except (ValueError, OverflowError):
        raise ApiError(400, '请用 YYYY-MM-DD 指定本周任意一天') from None


def _completion(value):
    """Date-only completions must not turn into fictional midnight submissions."""
    try:
        if len(value) == 10:
            return _date(value), None
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.utcoffset() is None:
            return None, None
        local = stamp.astimezone(TZ)
        return local.date(), local
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None, None


def _deadline(due):
    if isinstance(due, str):
        return _completion(due)
    if not isinstance(due, dict):
        return None, None
    try:
        day = _date(due['date'])
        if due.get('precision') == 'date' or (not due.get('time') and due.get('precision') != 'datetime'):
            return day, None
        clock = time.fromisoformat(due['time'])
        if clock.tzinfo is None:
            return day, datetime.combine(day, clock, TZ)
    except (TypeError, KeyError, ValueError):
        pass
    return None, None


def _late(day, completed, due_day, deadline):
    if due_day is None:
        return None
    if day != due_day or deadline is None:
        return day > due_day
    return completed > deadline if completed else None


def _counts():
    return dict(completed=0, lateCompleted=0, stillOverdue=0, actualCount=0, actualMinutes=Decimal(0), focusSeconds=0)


def _stamp(ms):
    return datetime.fromtimestamp(ms / 1000, TZ).isoformat(timespec='milliseconds')


def weekly(db, uid, path, ApiError):
    db.execute('BEGIN')
    snapshot = task_operations.workspace(db, uid)
    now_ms = focus_history.now_ms()
    now = datetime.fromtimestamp(now_ms / 1000, TZ)
    start, end = week_bounds(path, now.date(), ApiError)
    return period(db, uid, snapshot, start, end, now_ms)


def period(db, uid, snapshot, start, end, now_ms, *, task_ids=None, course_names=None, rounds=None):
    """Use identical time, completion and feedback semantics for any [start, end) in Beijing."""
    now = datetime.fromtimestamp(now_ms / 1000, TZ)
    left, right = (int(datetime.combine(day, time(), TZ).timestamp()) * 1000 for day in (start, end))
    first = focus_history.first_start(db, uid)
    coverage = ('none' if first is None or first >= min(right, now_ms) else
                'partial' if first > left else 'full')
    row = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='feedback'", (uid,)).fetchone()
    feedback = {}
    for item in json.loads(row['value']) if row else ():
        # Match the focus panel's first entry, including old snapshots with duplicates.
        if completion_minutes.valid_minutes(item.get('actualMinutes')):
            feedback.setdefault(item['taskId'], item['actualMinutes'])

    courses = defaultdict(_counts)
    completed, overdue = [], []
    undated = 0
    for task in snapshot['value']:
        if task_ids is not None and task['id'] not in task_ids:
            continue
        if course_names is not None and focus_history.course_name(task) not in course_names:
            continue
        if task.get('content_type') == 'notice' or task.get('recycleBin') or task.get('status') == 'cancelled':
            continue
        done = task.get('status') == 'completed'
        if done:
            day, stamp = _completion(task.get('completedAt'))
            if not day:
                undated += 1
                continue
            if not start <= day < end or day > now.date() or (stamp and stamp > now):
                continue
        due_day, deadline = _deadline(task.get('due'))
        if not done and not (due_day and start <= due_day < end and
                             (now > deadline if deadline else now.date() > due_day)):
            continue
        # Only materialize details and course buckets for rows in this week's report.
        course = focus_history.course_name(task)
        bucket = courses[course]
        detail = dict(taskId=task['id'], title=task['title'], course=course,
                      due=deadline.isoformat() if deadline else due_day.isoformat() if due_day else None)
        if done:
            late = _late(day, stamp, due_day, deadline)
            minutes = feedback.get(task['id'])
            completed.append(dict(detail, completedAt=stamp.isoformat() if stamp else day.isoformat(),
                                  late=late, actualMinutes=minutes))
            bucket['completed'] += 1
            bucket['lateCompleted'] += int(late is True)
            if minutes is not None:
                bucket['actualCount'] += 1
                bucket['actualMinutes'] += Decimal(str(minutes))
        else:
            overdue.append(detail)
            bucket['stillOverdue'] += 1

    unlinked = 0
    for segment, seconds in focus_history.intervals(db, uid, left, right, now_ms):
        if task_ids is not None and segment['task_id'] not in task_ids:
            continue
        if course_names is not None and segment['course'] not in course_names:
            continue
        if rounds is not None:
            rounds.add(segment['round_version'])
        if segment['task_id'] is None:
            unlinked += seconds
        else:
            courses[segment['course']]['focusSeconds'] += seconds

    totals = _counts()
    totals['focusSeconds'] = unlinked
    distribution = []
    for name in sorted(courses, key=lambda n: (n is None, n)):
        bucket = courses[name]
        for key, number in bucket.items():
            totals[key] += number
        distribution.append(dict(bucket, course=name, actualMinutes=float(bucket['actualMinutes'])))
    totals['actualMinutes'] = float(totals['actualMinutes'])
    completed.sort(key=lambda t: (t['completedAt'], t['taskId']))
    overdue.sort(key=lambda t: (t['due'], t['taskId']))
    return dict(owner=uid, generation=task_operations.generation(db, uid), weekStart=start.isoformat(),
                weekEnd=end.isoformat(), asOf=_stamp(now_ms), completionBasis='current_tasks',
                undatedCompleted=undated, focusHistoryStart=_stamp(first) if first is not None else None,
                focusCoverage=coverage, totals=totals, unlinkedFocusSeconds=unlinked, courses=distribution,
                completed=completed, stillOverdue=overdue)
