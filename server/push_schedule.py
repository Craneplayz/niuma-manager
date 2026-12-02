"""Account reminder preferences and non-overlapping delivery windows (Beijing time)."""
import json
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import NamedTuple

TZ = timezone(timedelta(hours=8))
DEFAULT_SCHEDULE = dict(timedMinutes=[60], dateDays=[0], dateTime='09:00')


def read(db, uid):
    row = db.execute("SELECT value,version FROM workspace WHERE user_id=? AND name='pushSchedule'", (uid,)).fetchone()
    return dict(json.loads(row['value']), version=row['version']) if row else dict(DEFAULT_SCHEDULE, version=0)


def offsets(value, minimum, maximum, ApiError):
    if (not isinstance(value, list) or len(value) > 5
            or any(type(item) is not int or not minimum <= item <= maximum for item in value)
            or len(set(value)) != len(value)):
        raise ApiError(400, '每类最多设置 5 次不同的提醒，提前量须为 30 天以内的有效整数')
    return sorted(value, reverse=True)


def save(db, uid, body, ApiError):
    clock = body.get('dateTime')
    if not isinstance(clock, str) or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', clock):
        raise ApiError(400, '请选择有效的北京时间')
    version = body.get('version')
    if type(version) is not int or version < 0:
        raise ApiError(400, '缺少有效的提醒设置版本')
    value = dict(timedMinutes=offsets(body.get('timedMinutes'), 1, 30*1440, ApiError),
                 dateDays=offsets(body.get('dateDays'), 0, 30, ApiError), dateTime=clock)
    current = read(db, uid)
    if all(current[key] == val for key, val in value.items()):
        return current
    if current['version'] != version:
        raise ApiError(412, '提醒时间已在另一窗口修改，请返回查看最新设置后再编辑。')
    db.execute("INSERT INTO workspace VALUES(?,'pushSchedule',?,?) ON CONFLICT(user_id,name) "
               "DO UPDATE SET value=excluded.value,version=excluded.version", (uid, json.dumps(value), version+1))
    return dict(value, version=version+1)


class Window(NamedTuple):
    start: float
    end: float
    key: str


def windows(task, rules):
    """Use only the most recent threshold when binding, restarting or catching up late."""
    if (not isinstance(task, dict) or not isinstance(task.get('id'), str) or not task['id']
            or task.get('content_type', 'task') != 'task' or task.get('recycleBin')
            or task.get('status') not in ('not_started', 'in_progress', 'todo', 'doing')):
        return []
    due = task.get('due')
    if not isinstance(due, dict):
        return []
    try:
        day = date.fromisoformat(due['date'])
        if due.get('time'):
            clock = time.fromisoformat(due['time'])
            if clock.tzinfo is not None:
                return []
            deadline = datetime.combine(day, clock, TZ)
            end, identity = deadline.timestamp(), deadline.isoformat()
            # Default keys match receipts created before multiple reminders were supported.
            starts = [(end - minutes*60, identity if minutes == 60 else f'{identity}|{minutes}m')
                      for minutes in rules['timedMinutes']]
        else:
            clock = rules['dateTime']
            anchor = datetime.combine(day, time.fromisoformat(clock), TZ)
            end = datetime.combine(day + timedelta(days=1), time(), TZ).timestamp()
            identity = day.isoformat()
            starts = [((anchor - timedelta(days=days)).timestamp(),
                       identity if (days, clock) == (0, '09:00') else f'{identity}|{days}d@{clock}')
                      for days in rules['dateDays']]
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return []
    return [Window(start, starts[i+1][0] if i+1 < len(starts) else end, key)
            for i, (start, key) in enumerate(starts)]
