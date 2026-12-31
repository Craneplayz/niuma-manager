"""Persist focus rounds as disjoint running intervals in the focus write transaction."""
import time


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS focus_segments(
            user_id TEXT NOT NULL, state_version INTEGER NOT NULL, round_version INTEGER NOT NULL,
            task_id TEXT, course TEXT, started_ms INTEGER NOT NULL, ends_ms INTEGER NOT NULL,
            PRIMARY KEY(user_id, state_version), CHECK(ends_ms >= started_ms));
        CREATE INDEX IF NOT EXISTS focus_time ON focus_segments(user_id, started_ms);
    """)


def now_ms():
    return time.time_ns() // 1_000_000


def course_name(task):
    course = task.get('course')
    return (course.strip() or None) if isinstance(course, str) else None


def detach(db, uid, ids):
    # Retain time, never relink deleted work to a future task reusing its ID.
    db.executemany('UPDATE focus_segments SET task_id=NULL,course=NULL WHERE user_id=? AND task_id=?',
                   ((uid, task_id) for task_id in ids))


def record(db, uid, version, previous, state, task):
    """Called only after the focus account, version and linked tasks were checked."""
    before = previous.get('running') is True
    running = state['running'] and state['remaining'] > 0
    same = (previous.get('duration') == state['duration'] and previous.get('taskId') == state['taskId'])
    last = db.execute('SELECT * FROM focus_segments WHERE user_id=? AND state_version=?',
                      (uid, version - 1)).fetchone()
    paused = not running and state['remaining'] > 0 and state['endsAt'] > 0
    repeated = before and running and same and previous.get('endsAt') == state['endsAt']
    if repeated or (not before and not running):
        if last and (repeated or (paused and same)):
            db.execute('UPDATE focus_segments SET state_version=? WHERE user_id=? AND state_version=?',
                       (version, uid, version - 1))
        return
    now = now_ms()
    lower_bound = last['ends_ms'] if last else 0
    if before and last:
        # The UI rounds remaining time up to whole seconds. On pause or early
        # finish, credit only the progress since this particular resume.
        stop = now
        if (paused or 'elapsedSeconds' in state) and previous.get('duration') == state['duration']:
            left = state['duration'] - state['elapsedSeconds'] if 'elapsedSeconds' in state else state['remaining']
            # A refresh may have reduced previous.remaining without moving
            # the deadline. Only the recorded interval is a stable origin.
            stop = min(now, last['ends_ms'] - left * 1000)
        lower_bound = max(last['started_ms'], min(stop, last['ends_ms']))
        db.execute('UPDATE focus_segments SET ends_ms=?,state_version=? WHERE user_id=? AND state_version=?',
                   (lower_bound, version if paused else version - 1, uid, version - 1))

    if not running or state['endsAt'] <= now:
        return
    # A browser writes endsAt = Date.now() + remaining * 1000 on start/resume.
    # Allow small transport delays. Never backfill a restored legacy timer.
    length = state['remaining'] * 1000
    start = int(state['endsAt']) - length
    if not now - 60000 <= start <= now:
        start = now
    if not last:
        # A previous round can already be settled (including an early stop).
        row = db.execute('SELECT ends_ms FROM focus_segments WHERE user_id=? ORDER BY state_version DESC LIMIT 1',
                         (uid,)).fetchone()
        lower_bound = row['ends_ms'] if row else 0
    start = max(start, lower_bound)
    end = min(int(state['endsAt']), start + length)
    if end <= start:
        return
    resumed = (last and same and not before and previous.get('remaining') == state['remaining']
               and (previous.get('endsAt', 0) > 0 or state['remaining'] < state['duration']))
    round_id = last['round_version'] if resumed else version
    linked = task and task.get('content_type') != 'notice'
    task_id = task['id'] if linked else None
    course = (last['course'] if resumed else course_name(task)) if linked else None
    db.execute('INSERT INTO focus_segments VALUES(?,?,?,?,?,?,?)',
               (uid, version, round_id, task_id, course, start, end))


def intervals(db, uid, start_ms, end_ms, as_of_ms):
    """Return accounted seconds, never a planned future duration. Reading has no side effects."""
    until = min(end_ms, as_of_ms)
    if until <= start_ms:
        return
    for row in db.execute('''SELECT * FROM focus_segments
                             WHERE user_id=? AND started_ms<? AND ends_ms>?''', (uid, until, start_ms)):
        origin = row['started_ms']
        # Subtract cumulative whole seconds so adjacent weeks add up exactly.
        seconds = ((min(until, row['ends_ms']) - origin) // 1000
                   - max(0, start_ms - origin) // 1000)
        if seconds:
            yield row, seconds


def first_start(db, uid):
    return db.execute('SELECT MIN(started_ms) FROM focus_segments WHERE user_id=?', (uid,)).fetchone()[0]
