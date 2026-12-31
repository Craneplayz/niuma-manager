"""Account-scoped credentials and a versioned projection of tasks and notices."""
import base64
import hashlib
import hmac
import json
import ipaddress
import os
import ssl
import plistlib
import re
import secrets
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

from server import event_store, operations, submission_runtime, task_bulk, task_operations
from icalendar import Calendar, Event, Todo
from icalendar.parser.ical.component import ComponentIcalParser

BASE = '/api/phone-calendar'
DAV = '/api/caldav'
FEED = BASE + '/feed/'
PAIR = BASE + '/pair'
PAIR_WINDOW = 600
PROJECTION_VERSION = 1
NAME = '牛马作业'
BEIJING = ZoneInfo('Asia/Shanghai')
UNSCHEDULED = '未排期 · '


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS phone_calendar_keys(
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, kind TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
            created INTEGER NOT NULL, last_read INTEGER);
        CREATE INDEX IF NOT EXISTS phone_calendar_owner ON phone_calendar_keys(user_id);
        CREATE TABLE IF NOT EXISTS phone_calendar_state(
            user_id TEXT PRIMARY KEY, version INTEGER NOT NULL, epoch TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS phone_calendar_events(
            user_id TEXT NOT NULL, name TEXT NOT NULL, task_id TEXT, title TEXT, day TEXT, clock TEXT,
            revision INTEGER NOT NULL, modified INTEGER NOT NULL, ends_at TEXT, PRIMARY KEY(user_id,name));
        CREATE INDEX IF NOT EXISTS phone_calendar_changes ON phone_calendar_events(user_id,revision);
        CREATE INDEX IF NOT EXISTS phone_calendar_days ON phone_calendar_events(user_id,day) WHERE day IS NOT NULL;
    """)
    # Account provisioning also initializes the schema, so serialize this one-time upgrade.
    db.execute('BEGIN IMMEDIATE')
    state_columns = {c[1] for c in db.execute('PRAGMA table_info(phone_calendar_state)')}
    if 'last_write_version' not in state_columns:
        db.execute('ALTER TABLE phone_calendar_state ADD COLUMN last_write_version INTEGER NOT NULL DEFAULT 0')
    if 'workspace_version' not in state_columns:
        # A NULL checkpoint reprojects each existing account on its next read. Its
        # old sync token stays valid and receives removals without a workspace edit.
        db.execute('ALTER TABLE phone_calendar_state ADD COLUMN workspace_version INTEGER')
    if 'projection_version' not in state_columns:
        # Re-read activities that still have an explicit offset, without invalidating sync tokens.
        db.execute('ALTER TABLE phone_calendar_state ADD COLUMN projection_version INTEGER NOT NULL DEFAULT 0')
    columns = {column[1] for column in db.execute('PRAGMA table_info(phone_calendar_keys)')}
    if 'sync_deletions' not in columns:
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN sync_deletions INTEGER NOT NULL DEFAULT 0')
    if 'deletion_policy_version' not in columns:
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN deletion_policy_version INTEGER NOT NULL DEFAULT 0')
    if 'last_data_read' not in columns:
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN last_data_read INTEGER')
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN last_write INTEGER')
    event_columns = {column[1] for column in db.execute('PRAGMA table_info(phone_calendar_events)')}
    if 'ends_at' not in event_columns:
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN ends_at TEXT')
        # Old clients must fetch the revised representation, including unchanged tasks.
        db.execute('UPDATE phone_calendar_state SET workspace_version=NULL, epoch=lower(hex(randomblob(12)))')
    if 'content_revision' not in event_columns:
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN content_revision INTEGER NOT NULL DEFAULT 0')
        db.execute('UPDATE phone_calendar_events SET content_revision=revision')
    db.execute("""CREATE INDEX IF NOT EXISTS phone_calendar_content_version
                  ON phone_calendar_events(user_id,content_revision)""")
    if 'href' not in event_columns:
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN href TEXT')
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN ical_uid TEXT')
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS phone_calendar_href
                  ON phone_calendar_events(user_id, coalesce(href, name || '.ics'))""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS phone_calendar_uid
                  ON phone_calendar_events(user_id, coalesce(ical_uid, name || '@tasks.niuma'))""")
    if 'uses_todos' not in columns:
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN uses_todos INTEGER NOT NULL DEFAULT 0')
    if 'time_zone' not in columns:
        db.execute("ALTER TABLE phone_calendar_keys ADD COLUMN time_zone TEXT NOT NULL DEFAULT 'Asia/Shanghai'")
    if 'write_problem' not in columns:
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN write_problem TEXT')
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN write_problem_at INTEGER')
    if 'zone' not in event_columns:
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN zone TEXT')
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN undated INTEGER NOT NULL DEFAULT 0')
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN in_todos INTEGER NOT NULL DEFAULT 0')
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN notice_read INTEGER NOT NULL DEFAULT 0')
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN first_day TEXT')
        db.execute("ALTER TABLE phone_calendar_events ADD COLUMN role TEXT NOT NULL DEFAULT 'primary'")
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN todo_href TEXT')
        db.execute("CREATE UNIQUE INDEX phone_calendar_todo_href ON phone_calendar_events(user_id,coalesce(todo_href,name || '.ics'))")
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN dated_revision INTEGER NOT NULL DEFAULT 0')
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN todo_revision INTEGER NOT NULL DEFAULT 0')
        db.execute('UPDATE phone_calendar_events SET dated_revision=revision')
        # Force existing calendars to discover newly visible items, retaining each original UID and href.
        db.execute('UPDATE phone_calendar_state SET workspace_version=NULL, epoch=lower(hex(randomblob(12)))')
    db.execute("""CREATE TABLE IF NOT EXISTS phone_calendar_seen(
        key_id TEXT NOT NULL, name TEXT NOT NULL, revision INTEGER NOT NULL, policy INTEGER NOT NULL,
        PRIMARY KEY(key_id,name))""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS phone_calendar_forget_key AFTER DELETE ON phone_calendar_keys
                  BEGIN DELETE FROM phone_calendar_seen WHERE key_id=OLD.id; END""")
    db.commit()


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def public_origin(handler, origins):
    host = handler.headers.get('Host', '').lower()
    peer = handler.client_address[0]
    scheme = 'https' if isinstance(handler.connection, ssl.SSLSocket) else 'http'
    if os.environ.get('NIUMA_TRUST_PROXY_CLIENT_IP') == '1':
        # The private API is reachable only from the configured Caddy gateway.
        scheme = handler.headers.get('X-Niuma-Calendar-Scheme', '')
        peer = handler.headers.get('X-Niuma-Client-IP', '')
    try:
        local = ipaddress.ip_address(peer).is_loopback
    except ValueError:
        local = False
    for origin in origins:
        parsed = urlsplit(origin)
        loopback_host = parsed.hostname in ('localhost', '127.0.0.1', '::1') or (parsed.hostname or '').endswith('.localhost')
        if parsed.netloc.lower() == host and parsed.scheme == scheme and (scheme == 'https' or local and loopback_host):
            return origin.rstrip('/')
    return None


def credential(db, headers, feed=None):
    if feed is not None:
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}', feed):
            return None
        return db.execute("SELECT k.* FROM phone_calendar_keys k JOIN users u ON u.id=k.user_id WHERE k.kind='feed' AND k.digest=?", (sha(feed),)).fetchone()
    scheme, _, encoded = headers.get('Authorization', '').partition(' ')
    if scheme.lower() != 'basic' or len(encoded) > 400:
        return None
    try:
        user, password = base64.b64decode(encoded, validate=True).decode('ascii').split(':', 1)
    except (ValueError, UnicodeError):
        return None
    row = db.execute("SELECT k.* FROM phone_calendar_keys k JOIN users u ON u.id=k.user_id WHERE k.kind='dav' AND k.id=?", (user,)).fetchone()
    return row if row and hmac.compare_digest(row['digest'], sha(password)) else None


def visible_key(row):
    value = dict(id=row['id'], kind=row['kind'], created=row['created'], lastContact=row['last_read'], lastRead=row['last_data_read'])
    if row['kind'] == 'dav':
        value['lastWrite'] = row['last_write']
        value['usesTodos'] = bool(row['uses_todos'])
        value['timeZone'] = row['time_zone']
        if row['write_problem']:
            value['writeProblem'] = dict(reason=row['write_problem'], at=row['write_problem_at'])
        value['syncDeletions'] = bool(row['sync_deletions'])
        value['deletionPolicyVersion'] = row['deletion_policy_version']
    return value


def apple_profile(origin, key, uid=None, feed_url=None):
    def payload(kind, suffix):
        identifier = 'org.niuma.phone-calendar.' + key + suffix
        return dict(PayloadType=kind, PayloadVersion=1, PayloadIdentifier=identifier,
                    PayloadUUID=str(uuid.uuid5(uuid.NAMESPACE_URL, identifier)).upper(), PayloadDisplayName=NAME)
    if feed_url:
        account = dict(payload('com.apple.subscribedcalendar.account', '.subscription'),
                       SubCalAccountDescription=NAME, SubCalAccountHostName=feed_url, SubCalAccountUseSSL=True)
        return plistlib.dumps(dict(payload('Configuration', ''), PayloadContent=[account],
                                    PayloadDescription='订阅只读的牛马作业日历。'))
    parsed = urlsplit(origin)
    account = dict(payload('com.apple.caldav.account', '.account'), CalDAVAccountDescription=NAME,
                   CalDAVHostName=parsed.hostname, CalDAVUsername=key, CalDAVUseSSL=parsed.scheme == 'https',
                   CalDAVPort=parsed.port or (443 if parsed.scheme == 'https' else 80),
                   CalDAVPrincipalURL=origin + principal_path(uid))
    return plistlib.dumps(dict(payload('Configuration', ''), PayloadContent=[account],
                               PayloadDescription='添加作业日历。安装时请输入此连接的日历专用密码。'))


def principal_path(uid):
    return DAV + '/' + sha('principal:' + uid)[:32] + '/'


def require_capacity(db, uid, error):
    count = db.execute("SELECT count(*) FROM phone_calendar_keys WHERE user_id=? AND kind!='pair'", (uid,)).fetchone()[0]
    if count >= 16:
        raise error(409, '已达到 16 个连接，请先撤销不用的连接')


def issue_pair(handler, db, uid, origin, body, error):
    if body:
        raise error(400, '二维码无需其他设置')
    if not origin or not origin.startswith('https://'):
        raise error(403, '请从本站 HTTPS 地址创建订阅二维码')
    require_capacity(db, uid, error)
    key, secret = 'nm-' + secrets.token_hex(8), secrets.token_urlsafe(32)
    now = int(time.time())
    db.execute("DELETE FROM phone_calendar_keys WHERE kind='pair' AND (user_id=? OR created<=?)",
               (uid,now-PAIR_WINDOW))
    db.execute('INSERT INTO phone_calendar_keys(id,user_id,kind,digest,created) VALUES(?,?,?,?,?)',
               (key,uid,'pair',sha(secret),now))
    handler.reply(201,dict(id=key,url=origin+'/calendar-subscribe.html#'+secret,expires=now+PAIR_WINDOW))


def claim_pair(handler, db, body, origins, error):
    origin = public_origin(handler, origins)
    if not origin or not origin.startswith('https://'):
        raise error(403, '请从本站 HTTPS 地址打开订阅链接')
    code = body.get('code')
    if set(body) != {'code'} or not isinstance(code, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', code):
        raise error(400, '订阅二维码格式无效')
    query = """SELECT k.id,k.user_id FROM phone_calendar_keys k JOIN users u ON u.id=k.user_id
               WHERE k.kind='pair' AND k.digest=? AND k.created>?"""
    digest = sha(code)
    if not db.execute(query,(digest,int(time.time())-PAIR_WINDOW)).fetchone():
        raise error(404, '二维码已过期或已使用，请在电脑上重新生成')
    db.execute('BEGIN IMMEDIATE')
    now = int(time.time())
    row = db.execute(query,(digest,now-PAIR_WINDOW)).fetchone()
    if not row:
        raise error(404, '二维码已过期或已使用，请在电脑上重新生成')
    require_capacity(db,row['user_id'],error)
    secret = secrets.token_urlsafe(32)
    db.execute("UPDATE phone_calendar_keys SET kind='feed',digest=?,created=? WHERE id=?", (sha(secret),now,row['id']))
    handler.reply(201,dict(url=origin+FEED+secret+'.ics'))


def route(handler, db, uid, path, body, origins, error):
    if path != BASE and not path.startswith(BASE + '/'):
        return False
    expected = parse_qs(urlsplit(handler.path).query).get('owner', [])
    if expected != [uid]:
        raise error(409, '账号已切换，请刷新页面后重新打开手机日历')
    if handler.command == 'POST':
        db.execute('BEGIN IMMEDIATE')
        user, _ = handler.user(db)
        if user['id'] != uid:
            raise error(409, '账号已切换，请刷新页面')
    origin = public_origin(handler, origins)
    if path == BASE and handler.command == 'GET':
        rows = db.execute("SELECT * FROM phone_calendar_keys WHERE user_id=? AND kind!='pair' ORDER BY created DESC, id", (uid,))
        handler.reply(200, dict(connections=[visible_key(row) for row in rows], secure=bool(origin)))
    elif path == BASE + '/changes' and handler.command == 'GET':
        row = db.execute('SELECT last_write_version FROM phone_calendar_state WHERE user_id=?', (uid,)).fetchone()
        handler.reply(200, {'version':row[0] if row else 0})
    elif path == PAIR and handler.command == 'POST':
        issue_pair(handler, db, uid, origin, body, error)
    elif path == BASE and handler.command == 'POST':
        kind = body.get('kind')
        sync_deletions = body.get('syncDeletions', False)
        fields = {'kind', 'syncDeletions', 'timeZone'} if kind == 'dav' else {'kind'}
        if kind not in ('dav', 'feed') or set(body) - fields or type(sync_deletions) is not bool:
            raise error(400, '请选择双向连接或只读订阅')
        if not origin:
            raise error(403, '请从本站 HTTPS 地址打开手机日历设置')
        zone = body.get('timeZone', BEIJING.key)
        if time_zone(zone).key != zone:
            raise error(400, '设备时区无效，请重新选择连接')
        require_capacity(db, uid, error)
        key, secret = 'nm-' + secrets.token_hex(8), secrets.token_urlsafe(32)
        now = int(time.time())
        db.execute('''INSERT INTO phone_calendar_keys(id,user_id,kind,digest,created,sync_deletions,time_zone)
                      VALUES(?,?,?,?,?,?,?)''', (key, uid, kind, sha(secret), now, sync_deletions, zone))
        result = dict(id=key, kind=kind, created=now, lastContact=None, lastRead=None)
        if kind == 'dav':
            result.update(lastWrite=None, server=origin + DAV + '/', username=key, password=secret,
                          profile=BASE + '/profile/' + key + '.mobileconfig?' + urlencode({'owner':uid}),
                          syncDeletions=sync_deletions, deletionPolicyVersion=0, timeZone=zone)
        else:
            result['url'] = origin + FEED + secret + '.ics'
        handler.reply(201, result)
    elif path == BASE + '/revoke' and handler.command == 'POST':
        if not isinstance(body.get('id'), str):
            raise error(400, '请选择需要撤销的连接')
        db.execute('DELETE FROM phone_calendar_keys WHERE id=? AND user_id=?', (body['id'], uid))
        handler.reply(200, dict(revoked=True))
    elif path == BASE + '/deletion-policy' and handler.command == 'POST':
        key, choice = body.get('id'), body.get('syncDeletions')
        expected = body.get('expectedPolicyVersion')
        if (set(body) != {'id', 'syncDeletions', 'expectedPolicyVersion'} or not isinstance(key, str)
                or not re.fullmatch(r'nm-[0-9a-f]{16}', key) or type(choice) is not bool
                or type(expected) is not int or expected < 0):
            raise error(400, '请选择此连接的删除行为')
        if not origin:
            raise error(403, '请从本站 HTTPS 地址更改日历连接')
        row = db.execute("SELECT * FROM phone_calendar_keys WHERE user_id=? AND id=? AND kind='dav'",
                         (uid, key)).fetchone()
        if row is None:
            raise error(404, '此日历连接已失效，请刷新连接列表')
        current = visible_key(row)
        if current['syncDeletions'] != choice:
            if current['deletionPolicyVersion'] != expected:
                raise error(409, '此连接的删除设置已变化，请刷新状态后重新选择')
            db.execute('''UPDATE phone_calendar_keys
                          SET sync_deletions=?, deletion_policy_version=deletion_policy_version+1
                          WHERE user_id=? AND id=?''',
                       (choice, uid, key))
            current.update(syncDeletions=choice, deletionPolicyVersion=expected + 1)
        handler.reply(200, current)
    elif path == BASE + '/restore-activity' and handler.command == 'POST':
        if not isinstance(body.get('taskId'), str) or type(body.get('expectedHidden')) is not int:
            raise error(400, '请选择要恢复的活动')
        with task_operations.task_write(db, uid, error) as (workspace, _):
            task = next((t for t in workspace['value'] if t.get('id') == body.get('taskId') and visible_task(t)), None)
            if not task:
                raise error(404, '通知已移除，请重新读取')
            if task.get('calendarActivityHidden') and task['calendarActivityHidden'] != body['expectedHidden']:
                raise error(409, '活动已变化，请重新读取后再恢复')
            task.pop('calendarActivityHidden', None)
        refresh_locked(db, uid)
        handler.reply(200, {'restored':True})
    elif path == BASE + '/export.ics' and handler.command == 'GET':
        project(db, uid)
        data = export(db, uid)
        db.commit()
        raw(handler, 200, data, 'text/calendar; charset=utf-8', {'Content-Disposition': 'attachment; filename="assignments.ics"'})
    elif path.startswith(BASE + '/profile/') and handler.command == 'GET':
        key = path.rsplit('/', 1)[1].removesuffix('.mobileconfig')
        if not origin or not db.execute("SELECT 1 FROM phone_calendar_keys WHERE user_id=? AND id=? AND kind='dav'", (uid,key)).fetchone():
            raise error(404, '此连接已失效，请重新设置')
        if not origin.startswith('https://'):
            raise error(403, '请从本站 HTTPS 地址下载 Apple 日历描述文件')
        raw(handler, 200, apple_profile(origin, key, uid), 'application/x-apple-aspen-config',
            {'Content-Disposition': 'attachment; filename="niuma-calendar.mobileconfig"'})
    else:
        raise error(404, '日历接口不存在')
    return True


def raw(handler, status, data=b'', mime=None, headers=None):
    handler.ops_status = status
    if status >= 400:
        handler.ops_code = operations.http_code(status)
    handler.send_response(status)
    handler.send_header('Cache-Control', 'private, no-store')
    handler.send_header('Referrer-Policy', 'no-referrer')
    handler.send_header('X-Content-Type-Options', 'nosniff')
    if mime:
        handler.send_header('Content-Type', mime)
    for key, value in (headers or {}).items():
        handler.send_header(key, value)
    if status not in (204, 304) and data is not None:
        handler.send_header('Content-Length', str(len(data)))
    handler.end_headers()
    if data and handler.command != 'HEAD':
        handler.wfile.write(data)


def visible_task(task):
    return (isinstance(task, dict) and isinstance(task.get('id'), str) and bool(task['id'])
            and isinstance(task.get('title'), str) and not task.get('recycleBin')
            and task.get('status') != 'cancelled' and (task.get('content_type') == 'notice'
            or task.get('status') not in ('completed', 'done')))


def time_zone(value):
    try:
        return ZoneInfo(value) if isinstance(value, str) and 0 < len(value) <= 128 else BEIJING
    except (KeyError, ValueError, OSError):
        return BEIJING


def task_zone(db, uid, task, old):
    span = task.get('sourceTimeRange') or {}
    explicit = task.get('timeZone') or (span.get('timezone') if isinstance(span, dict) else None)
    if explicit:
        return time_zone(explicit)
    if old and old['zone']:
        return time_zone(old['zone'])
    # Older quick-entry tasks stored the wall clock but kept its IANA zone on the
    # original input. Resolve the task's own candidate once, without loading private text.
    if task.get('source') == '一句话添加':
        for entry in reversed(task.get('recognitionHistory') or []):
            if not isinstance(entry, dict) or entry.get('action') not in ('create','update','postpone'):
                continue
            zone = db.execute("""SELECT json_extract(record.value,'$.timezone')
                FROM recognition_candidates c JOIN recognition_batches b USING(user_id,request_id),
                     json_each(b.request,'$.records') record
                WHERE c.user_id=? AND c.id=? AND c.request_id=?
                  AND json_extract(record.value,'$.input_id')=json_extract(c.candidate,'$.input_id')""",
                (uid,entry.get('storageId'),entry.get('requestId'))).fetchone()
            if zone and zone[0]:
                return time_zone(zone[0])
    return BEIJING


def projected_clock(start):
    # Repeated local minutes need an offset on the second occurrence.
    # This is internal to the calendar projection. Task times remain HH:MM.
    if start.fold and start.utcoffset() < start.replace(fold=0).utcoffset():
        return start.isoformat(timespec='minutes').split('T')[1]
    return start.strftime('%H:%M')


def projected_start(day, clock, zone):
    local = datetime.fromisoformat(f'{day}T{clock}')
    return local.astimezone(zone) if local.tzinfo else local.replace(tzinfo=zone)


def interval_end(task, day, clock, zone=BEIJING):
    source = task.get('calendarTimeRange', task.get('sourceTimeRange'))
    if not isinstance(source, dict) or source.get('precision') != ('datetime' if clock else 'date'):
        return None
    try:
        if clock:
            first, last = (datetime.fromisoformat(source[key]) for key in ('start','end'))
            if first.utcoffset() is None or last.utcoffset() is None or last <= first:
                return None
            current = projected_start(day, clock, zone)
            duration = last.astimezone(timezone.utc) - first.astimezone(timezone.utc)
            return (current.astimezone(timezone.utc) + duration).astimezone(zone).isoformat()
        first, last = (date.fromisoformat(source[key]) for key in ('start','end'))
        if last > first:
            return (date.fromisoformat(day) + (last - first) + timedelta(days=1)).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return None


def public_interval(task, zone):
    override = task.get('calendarActivityTime')
    event = task.get('publicEvent')
    if isinstance(override, dict):
        try:
            if override['precision'] == 'date':
                day = date.fromisoformat(override['start']).isoformat()
                return day, '', interval_end({'sourceTimeRange':override}, day, '', zone)
            event = {'start_time':override['start'],'end_time':override.get('end')}
        except (ValueError, TypeError, KeyError):
            return None
    if not isinstance(event, dict):
        return None
    try:
        start = datetime.fromisoformat(event['start_time'])
        if start.utcoffset() is None:
            return None
        start = start.astimezone(zone)
        end = datetime.fromisoformat(event['end_time']) if event.get('end_time') else None
        end = end.astimezone(zone) if end and end.utcoffset() is not None and end > start else None
        return start.date().isoformat(), projected_clock(start), end.isoformat() if end else None
    except (KeyError, ValueError, TypeError, OverflowError):
        return None


def schedule(task, timing, zone):
    try:
        day = date.fromisoformat(timing['date']).isoformat()
        clock = '' if timing.get('precision') == 'date' else timing.get('time') or ''
        if clock and not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', clock):
            return None
        if clock and task.get('calendarFoldAt') == [zone.key, day, clock]:
            clock = projected_clock(projected_start(day, clock, zone).replace(fold=1))
        return day, clock, interval_end(task, day, clock, zone), False
    except (TypeError, ValueError, KeyError):
        return None


def creation_day(task, zone, fallback):
    try:
        created = datetime.fromisoformat(task['createdAt'])
        if created.tzinfo:
            created = created.astimezone(zone)
        return created.date().isoformat()
    except (TypeError, KeyError, ValueError, OverflowError):
        return fallback


def version(db, uid):
    row = db.execute("SELECT version FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    return row[0] if row else 0


def projection_current(state, workspace_version):
    return (state and state['projection_version'] == PROJECTION_VERSION
            and state['workspace_version'] == workspace_version)


def project(db, uid):
    """Refresh once per changed workspace. A downgraded read transaction is never upgraded in place."""
    if not db.in_transaction:
        db.execute('BEGIN')
    state = db.execute('SELECT * FROM phone_calendar_state WHERE user_id=?', (uid,)).fetchone()
    if projection_current(state, version(db, uid)):
        return state
    # Callers that already hold a write lock use refresh_locked directly.
    db.rollback()
    db.execute('BEGIN IMMEDIATE')
    refresh_locked(db, uid)
    db.commit()
    db.execute('BEGIN')
    return db.execute('SELECT * FROM phone_calendar_state WHERE user_id=?', (uid,)).fetchone()


def assignment_name(uid, tid):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([uid, tid])))


def refresh_locked(db, uid):
    workspace_version = version(db, uid)
    state = db.execute('''SELECT *, coalesce(workspace_version,version) AS previous_workspace_version
                          FROM phone_calendar_state WHERE user_id=?''', (uid,)).fetchone()
    if projection_current(state, workspace_version):
        return state
    # Calendar changes can now advance independently of writes to the website.
    current = max(workspace_version, state['version'] + 1) if state else workspace_version
    # A task may have been removed and restored between two projections.
    # Expire old versions when the intermediate workspace state was not observed.
    skipped_versions = state and workspace_version > state['previous_workspace_version'] + 1
    data = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    active = {(row['task_id'],row['role']): row for row in db.execute(
        'SELECT * FROM phone_calendar_events WHERE user_id=? AND day IS NOT NULL', (uid,))}
    if skipped_versions:
        # Invalidate stale device edits even for a task completed and restored between reads.
        # This guard changes DAV ETags, while unchanged iCalendar bytes keep their sequence.
        db.execute('''UPDATE phone_calendar_events SET revision=:v,
            dated_revision=CASE WHEN in_todos=0 THEN :v ELSE dated_revision END,
            todo_revision=CASE WHEN in_todos=1 THEN :v ELSE todo_revision END
            WHERE user_id=:uid AND day IS NOT NULL''', {'v':current,'uid':uid})
    now = int(time.time())
    for task in json.loads(data[0]) if data else ():
        if not visible_task(task):
            continue
        date_value = task.get(task_bulk.date_field(task))
        notice = task.get('content_type') == 'notice'
        has_activity = not task.get('calendarActivityHidden') and (task.get('calendarActivityTime') or task.get('publicEvent'))
        if not (date_value or notice or has_activity):
            continue
        tid = task['id']
        old = active.get((tid, 'primary'))
        name = old['name'] if old else assignment_name(uid, tid)
        saved = old or active.get((tid, 'activity')) or db.execute('SELECT * FROM phone_calendar_events WHERE user_id=? AND name=?',
                                   (uid, name)).fetchone()
        zone = task_zone(db, uid, task, saved)
        fallback = saved['first_day'] if saved and saved['first_day'] else datetime.fromtimestamp(now, zone).date().isoformat()
        anchor = creation_day(task, zone, fallback)
        timing = schedule(task, date_value, zone) if date_value else None
        activity = public_interval(task, zone) if has_activity else None
        if notice and not date_value and not activity:
            timing = (anchor, '', None, True)
        entries = []
        if timing and (not activity or timing[:2] != activity[:2]):
            entries.append(('primary', name, timing))
        if activity:
            entries.append(('activity', assignment_name(uid, [tid, 'activity']), (*activity, False)))
        for role, name, timing in entries:
            old = active.get((tid, role))
            day, clock, ends_at, undated = timing
            notice_read = notice and task.get('status') in ('completed','done')
            in_todos = undated or (role == 'primary' and task.get('calendarTodo') is True)
            values = (task['title'], day, clock, ends_at, zone.key, undated, in_todos, notice_read)
            active.pop((tid, role), None)
            if old and tuple(old[k] for k in ('title','day','clock','ends_at','zone','undated','in_todos','notice_read')) == values:
                continue
            db.execute('''INSERT INTO phone_calendar_events(user_id,name,role,task_id,title,day,clock,ends_at,zone,
                undated,in_todos,notice_read,first_day,revision,modified,content_revision,dated_revision,todo_revision)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(user_id,name) DO UPDATE SET task_id=excluded.task_id,title=excluded.title,
                day=excluded.day,clock=excluded.clock,revision=excluded.revision,modified=excluded.modified,
                ends_at=excluded.ends_at,zone=excluded.zone,undated=excluded.undated,in_todos=excluded.in_todos,notice_read=excluded.notice_read,
                first_day=excluded.first_day,content_revision=excluded.content_revision,
                dated_revision=max(dated_revision,excluded.dated_revision),todo_revision=max(todo_revision,excluded.todo_revision)''',
                       (uid, name, role, tid, *values, anchor, current, now, current,
                        current if not in_todos or old and not old['in_todos'] else 0,
                        current if in_todos or old and old['in_todos'] else 0))
    db.executemany('''UPDATE phone_calendar_events SET task_id=NULL,title=NULL,day=NULL,clock=NULL,ends_at=NULL,
                      dated_revision=CASE WHEN in_todos=0 THEN ? ELSE dated_revision END,
                      todo_revision=CASE WHEN in_todos=1 THEN ? ELSE todo_revision END,
                      revision=?,content_revision=?,modified=? WHERE user_id=? AND name=?''',
                   ((current,current,current,current,now,uid,row['name']) for row in active.values()))
    db.execute('''INSERT INTO phone_calendar_state(user_id,version,epoch,workspace_version,projection_version) VALUES(?,?,?,?,?)
                  ON CONFLICT(user_id) DO UPDATE SET version=excluded.version,
                    workspace_version=excluded.workspace_version,projection_version=excluded.projection_version''',
               (uid, current, secrets.token_hex(12), workspace_version, PROJECTION_VERSION))
    return db.execute('SELECT * FROM phone_calendar_state WHERE user_id=?', (uid,)).fetchone()


def event(row, todo=False, dav=False):
    item = Todo() if todo else Event()
    item.add('uid', row['ical_uid'] or row['name'] + '@tasks.niuma')
    item.add('summary', (UNSCHEDULED if row['undated'] and not todo else '') + row['title'] + ('（活动）' if row['role'] == 'activity' else ''))
    item.add('sequence', row['revision'] if dav else row['content_revision'])
    if dav:
        item.add('x-niuma-version', etag(row, todo).strip('"'))
    item.add('dtstamp', datetime.fromtimestamp(row['modified'], timezone.utc))
    if todo:
        if not row['undated']:
            due = date.fromisoformat(row['day'])
            if row['clock']:
                due = projected_start(row['day'], row['clock'], time_zone(row['zone'])).astimezone(timezone.utc)
            item.add('due', due)
        item.add('status', 'COMPLETED' if row['notice_read'] else 'NEEDS-ACTION')
        return item
    ends_at = row['ends_at']
    if row['clock']:
        start = projected_start(row['day'], row['clock'], time_zone(row['zone'])).astimezone(timezone.utc)
        # The two timestamps display in the same minute. An explicit positive end
        # avoids clients extending a timed task to midnight when DTEND is absent.
        end = datetime.fromisoformat(ends_at).astimezone(timezone.utc) if ends_at else start + timedelta(seconds=1)
    else:
        start = date.fromisoformat(row['day'])
        end = date.fromisoformat(ends_at) if ends_at else None
        if end is None and start < date.max:
            end = start + timedelta(days=1)
    item.add('dtstart', start)
    if end is not None:
        item.add('dtend', end)
    return item


def calendar(rows, named=False, todo=False):
    cal = Calendar()
    cal.add('prodid', '-//Niuma Manager//Assignments//ZH')
    cal.add('version', '2.0')
    if named:
        cal.add('x-wr-calname', NAME)
    for row in rows:
        cal.add_component(event(row, todo, dav=True))
    return cal.to_ical()


def export(db, uid):
    # Serialize one event at a time so a whole term's component trees never coexist.
    closing = b'END:VCALENDAR\r\n'
    data = bytearray(calendar((), named=True).removesuffix(closing))
    for row in db.execute('SELECT * FROM phone_calendar_events WHERE user_id=? AND day IS NOT NULL ORDER BY name', (uid,)):
        data.extend(event(row).to_ical())
    data.extend(closing)
    return data


def etag(row, todo=False):
    representation = 'todo-v3' if todo else 'v3'
    return f'"{row["name"]}-{row["revision"]}-{representation}"'


class RequestCalendarParser(ComponentIcalParser):
    """Keep incoming VTIMEZONE definitions local to this HTTP request."""

    def handle_property(self, name, params, vals, line):
        super().handle_property(name, params, vals, line)
        if name == 'DURATION' and self.component.name == 'VEVENT':
            # icalendar normalizes both P1D and PT24H to the same timedelta.
            # Only the former advances a local calendar day (RFC 5545 §3.3.6).
            nominal = re.match(r'\+?P(\d+)([WD])', vals, re.I)
            self.component.nominal_days = 0
            if nominal:
                self.component.nominal_days = int(nominal[1]) * (7 if nominal[2].upper() == 'W' else 1)

    def handle_end_component(self, name):
        component = self.component
        if component is None or component.name != name.upper():
            raise ValueError('Unbalanced calendar component')
        # icalendar registers a finished VTIMEZONE globally when it has a TZID.
        # Keep the ID on the parsed result, without publishing it to that cache.
        tzid = component.pop('TZID', None) if component.name == 'VTIMEZONE' else None
        try:
            super().handle_end_component(name)
        finally:
            if tzid is not None:
                component['TZID'] = tzid


def parse_request_calendar(content):
    parser = RequestCalendarParser(content, Calendar._get_component_factory(), Calendar.types_factory)
    cal, = parser.parse()
    if cal.name != 'VCALENDAR':
        raise ValueError('Expected a calendar')
    return cal


def deadline_datetime(cal, prop, zone=BEIJING):
    start = prop.dt
    tzid = prop.params.get('TZID')
    if not tzid:
        return start if start.tzinfo else start.replace(tzinfo=zone)
    zones = [zone for zone in cal.walk('VTIMEZONE') if str(zone.get('TZID')) == tzid]
    if zones:
        zone, = zones
        timezone_info = zone.to_tz(lookup_tzid=False)
    else:
        timezone_info = ZoneInfo(tzid)
    # A custom TZID is meaningful only with the rules embedded by this client.
    return start.replace(tzinfo=timezone_info)


def calendar_interval(cal, item, start, zone=BEIJING):
    if 'DTEND' not in item and 'DURATION' not in item:
        return None
    if 'DTEND' in item and 'DURATION' in item:
        raise ValueError()
    timed = isinstance(start, datetime)
    if 'DURATION' in item:
        duration = item.decoded('DURATION')
        if not isinstance(duration, timedelta) or not timed and duration.seconds:
            raise ValueError()
        if timed:
            # Adding even a zero timedelta to a local datetime resets fold.
            days = timedelta(days=item.nominal_days)
            anchor = start + days if days else start
            end = (anchor.astimezone(timezone.utc) + (duration - days)).astimezone(zone)
        else:
            end = start + duration
    else:
        end = item['DTEND'].dt
        if not isinstance(end, date) or isinstance(end, datetime) != timed:
            raise ValueError()
        if timed:
            end = deadline_datetime(cal, item['DTEND'], zone).astimezone(zone)
    elapsed = (end.astimezone(timezone.utc) - start.astimezone(timezone.utc)) if timed else end - start
    if elapsed < timedelta(0):
        raise ValueError()
    if timed:
        if elapsed <= timedelta(seconds=1):
            return None
        if end.second or end.microsecond:
            raise ValueError()
    else:
        if end - start <= timedelta(days=1):
            return None
        end -= timedelta(days=1)
    return dict(start=start.isoformat(), end=end.isoformat(), precision='datetime' if timed else 'date',
                timezone=zone.key)


def read_assignment(content, row, error, todo=False, require_marker=False, default_zone=BEIJING):
    try:
        cal = parse_request_calendar(content)
        item, = (part for part in cal.subcomponents if part.name != 'VTIMEZONE')
        if require_marker:
            marker = item.get('X-NIUMA-VERSION')
            if marker is None:
                # Clients can increment SEQUENCE locally. Even a numerically equal
                # sequence cannot distinguish a queued edit from the version just read.
                raise error(428, '设备未回传服务端版本，请重新读取事项')
            if str(marker) != etag(row, todo).strip('"'):
                raise error(412, '日历事项已变化，请重新读取')
            sequence = item.get('SEQUENCE')
            # Editors may increment SEQUENCE on save. In that case only an echoed
            # server version pins the edit to the representation actually read.
            valid_sequences = {str(row['revision']), str(row['revision'] + 1)}
            if sequence is not None and str(sequence) not in valid_sequences:
                raise error(412, '日历事项已变化，请重新读取')
        if (item.name != ('VTODO' if todo else 'VEVENT') or item.errors or cal.get('METHOD')
                or any(key in item for key in ('RRULE', 'EXRULE', 'RDATE', 'EXDATE', 'RECURRENCE-ID', 'ATTENDEE', 'ORGANIZER'))
                or str(item.get('STATUS', '')).upper() == 'CANCELLED'):
            raise ValueError()
        title, event_uid = item['SUMMARY'], item['UID']
        if not isinstance(title, str) or not isinstance(event_uid, str) or not 0 < len(event_uid) <= 512:
            raise ValueError()
        if row and row['role'] == 'activity':
            title = title.removesuffix('（活动）')
        if row and row['undated'] and not todo:
            title = title.removeprefix(UNSCHEDULED)
        if not row or title != row['title']:
            title = title.strip()
            if not 0 < len(title) <= 200 or any(ord(c) < 32 for c in title):
                raise ValueError()
        if any(ord(c) < 32 for c in event_uid) or row and event_uid != (row['ical_uid'] or row['name'] + '@tasks.niuma'):
            raise ValueError()
        prop = (item.get('DUE') or item.get('DTSTART')) if todo else item['DTSTART']
        zone = time_zone(row['zone']) if row else default_zone
        if not row and prop is not None:
            hint = prop.params.get('TZID') or cal.get('X-WR-TIMEZONE')
            if hint and time_zone(hint).key == hint:
                zone = time_zone(hint)
        due = span = None
        clock = ''
        if prop is not None:
            start = prop.dt
            if isinstance(start, datetime):
                start = deadline_datetime(cal, prop, zone).astimezone(zone)
                if start.second or start.microsecond:
                    raise ValueError()
                clock = projected_clock(start)
                due = dict(date=start.date().isoformat(), precision='datetime', time=start.strftime('%H:%M'))
            elif isinstance(start, date):
                due = dict(date=start.isoformat(), precision='date')
            else:
                raise ValueError()
            if not todo:
                # Target calendars sometimes send their own default DTEND when a point event moves.
                # A source item's duration always comes from its explicit time range.
                check_point = row and not row['ical_uid'] and not row['ends_at'] and row['title'] == title and (
                    row['day'], row['clock']) == (due['date'], clock)
                if not row or row['ical_uid'] or row['ends_at'] or check_point:
                    span = calendar_interval(cal, item, start, zone)
                if check_point and span:
                    raise error(409, '此事项只有一个时刻，请移动开始时间')
                if row and row['undated'] and (due['date'], due.get('time')) == (row['day'], None):
                    due = None
        completed = todo and str(item.get('STATUS', '')).upper() == 'COMPLETED'
        return str(event_uid), str(title), due, clock, span, 'DTEND' in item or 'DURATION' in item, zone, completed
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise error(409, '请使用有标题和日期的单次日程，时刻精确到分钟') from None


def projected_range(day, clock, end, zone):
    start = projected_start(day, clock, zone).isoformat() if clock else day
    value = dict(start=start, precision='datetime' if clock else 'date', timezone=zone.key)
    if end:
        value['end'] = end if clock else (date.fromisoformat(end) - timedelta(days=1)).isoformat()
    return value


@contextmanager
def device_write(db, uid, error):
    """Apply the same manual-edit side effects as the website under the DAV write lock."""
    with task_operations.task_write(db, uid, error) as (workspace, previous):
        yield workspace
        tasks = workspace['value']
        if tasks != previous:
            submission_runtime.manual_task_write(db, uid, tasks, previous=previous)
            event_store.manual_write(db, uid, previous, tasks, error)
    refresh_locked(db, uid)


def put_assignment(db, uid, workspace, row, filename, content, error, todo=False, require_marker=False, default_zone=BEIJING):
    event_uid, title, due, clock, span, has_end, zone, completed = read_assignment(content, row, error, todo, require_marker, default_zone)
    if todo and row is None and due is None:
        raise error(422, '请给设备上的新待办填写日期后再同步')
    tasks = workspace['value']
    if row is None:
        if completed:
            raise error(409, '请先创建未完成的待办')
        href_column = 'todo_href' if todo else 'href'
        collision = db.execute(f"""SELECT 1 FROM phone_calendar_events WHERE user_id=? AND
            (coalesce({href_column}, name || '.ics')=? OR coalesce(ical_uid, name || '@tasks.niuma')=?)""",
                               (uid, filename, event_uid)).fetchone()
        if collision:
            raise error(409, '此日程标识已使用，请重新同步')
        tid = str(uuid.uuid4())
        name = assignment_name(uid, tid)
        # The internal name survives completion and restore; the client owns its href and UID.
        db.execute(f"""INSERT INTO phone_calendar_events(user_id,name,{href_column},ical_uid,revision,modified)
                      VALUES(?,?,?,?,?,?)""", (uid, name, filename, event_uid, workspace['version'] + 1, int(time.time())))
        task = dict(id=tid, title=title, due=due, status='not_started', plans=[], subtasks=[],
                    timeZone=zone.key, createdAt=datetime.now(timezone.utc).isoformat())
        if span:
            task['sourceTimeRange'] = span
        tasks.append(task)
    else:
        task = next((task for task in tasks if task.get('id') == row['task_id']), None)
        if not visible_task(task):
            raise error(409, '作业已变化，请重新同步')
        day = due['date'] if due else row['day']
        previous = projected_range(row['day'], row['clock'], row['ends_at'], zone)
        moved_end = interval_end({'sourceTimeRange':previous}, day, clock, zone)
        requested_end = interval_end({'sourceTimeRange':span}, day, clock, zone)
        resize = bool(due and has_end and (row['ical_uid'] or row['ends_at']) and moved_end != requested_end)
        changed_time = (row['day'], row['clock'], bool(row['undated'])) != (day, clock, due is None)
        if row['title'] == title and not changed_time and not resize and (not todo or bool(row['notice_read']) == completed):
            return False
        task['title'] = title
        if row['role'] == 'activity' and (changed_time or resize):
            task['calendarActivityTime'] = projected_range(day, clock, requested_end if has_end else moved_end, zone)
        elif changed_time:
            task[task_bulk.date_field(task)] = due
            if zone != BEIJING or 'timeZone' in task:
                task['timeZone'] = zone.key
        if resize and row['role'] != 'activity':
            if row['ical_uid']:
                if span:
                    task['sourceTimeRange'] = span
                else:
                    task.pop('sourceTimeRange', None)
            else:
                task['calendarTimeRange'] = span
    if row is None or row['role'] != 'activity':
        # Pin the occurrence to this exact wall time, so moving to another
        # date in the web UI cannot transfer the fold to an unrelated day.
        if due and clock and clock != due['time']:
            task['calendarFoldAt'] = [zone.key, due['date'], due['time']]
        else:
            task.pop('calendarFoldAt', None)
    if todo and (row is None or due):
        task['calendarTodo'] = True
    if completed:
        task.update(status='completed', completedAt=datetime.now(zone).date().isoformat())
    elif todo and row and row['notice_read']:
        task.update(status='not_started', completedAt='')
    return True


def trash_assignment(workspace, row, error):
    tasks = workspace['value']
    task = next((item for item in tasks if isinstance(item, dict) and item.get('id') == row['task_id']), None)
    if not visible_task(task):
        raise error(409, '作业已变化，请重新同步')
    if row['role'] == 'activity' and task.get(task_bulk.date_field(task)):
        task['calendarActivityHidden'] = workspace['version'] + 1
    else:
        task['recycleBin'] = dict(deletedAt=datetime.now(timezone.utc).isoformat(), status=task.get('status', 'not_started'))
        task['status'] = 'cancelled'
