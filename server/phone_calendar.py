"""Account-scoped credentials and a versioned projection of dated assignments."""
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
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

from server import operations
from icalendar import Calendar, Event
from icalendar.parser.ical.component import ComponentIcalParser

BASE = '/api/phone-calendar'
DAV = '/api/caldav'
FEED = BASE + '/feed/'
NAME = '牛马作业'
BEIJING = ZoneInfo('Asia/Shanghai')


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
            revision INTEGER NOT NULL, modified INTEGER NOT NULL, PRIMARY KEY(user_id,name));
        CREATE INDEX IF NOT EXISTS phone_calendar_changes ON phone_calendar_events(user_id,revision);
        CREATE INDEX IF NOT EXISTS phone_calendar_days ON phone_calendar_events(user_id,day) WHERE day IS NOT NULL;
    """)
    # Account provisioning also initializes the schema, so serialize this one-time upgrade.
    db.execute('BEGIN IMMEDIATE')
    columns = {column[1] for column in db.execute('PRAGMA table_info(phone_calendar_keys)')}
    if 'sync_deletions' not in columns:
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN sync_deletions INTEGER NOT NULL DEFAULT 0')
    if 'deletion_policy_version' not in columns:
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN deletion_policy_version INTEGER NOT NULL DEFAULT 0')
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
    value = dict(id=row['id'], kind=row['kind'], created=row['created'], lastRead=row['last_read'])
    if row['kind'] == 'dav':
        value['syncDeletions'] = bool(row['sync_deletions'])
        value['deletionPolicyVersion'] = row['deletion_policy_version']
    return value


def apple_profile(origin, key, uid):
    parsed = urlsplit(origin)
    def payload(kind, suffix):
        identifier = 'org.niuma.phone-calendar.' + key + suffix
        return dict(PayloadType=kind, PayloadVersion=1, PayloadIdentifier=identifier,
                    PayloadUUID=str(uuid.uuid5(uuid.NAMESPACE_URL, identifier)).upper(), PayloadDisplayName=NAME)
    account = dict(payload('com.apple.caldav.account', '.account'), CalDAVAccountDescription=NAME,
                   CalDAVHostName=parsed.hostname, CalDAVUsername=key, CalDAVUseSSL=parsed.scheme == 'https',
                   CalDAVPort=parsed.port or (443 if parsed.scheme == 'https' else 80),
                   CalDAVPrincipalURL=origin + principal_path(uid))
    return plistlib.dumps(dict(payload('Configuration', ''), PayloadContent=[account],
                               PayloadDescription='添加作业日历。安装时请输入此连接的日历专用密码。'))


def principal_path(uid):
    return DAV + '/' + sha('principal:' + uid)[:32] + '/'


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
        rows = db.execute('SELECT * FROM phone_calendar_keys WHERE user_id=? ORDER BY created DESC, id', (uid,))
        handler.reply(200, dict(connections=[visible_key(row) for row in rows], secure=bool(origin)))
    elif path == BASE and handler.command == 'POST':
        kind = body.get('kind')
        sync_deletions = body.get('syncDeletions', False)
        fields = {'kind', 'syncDeletions'} if kind == 'dav' else {'kind'}
        if kind not in ('dav', 'feed') or set(body) - fields or type(sync_deletions) is not bool:
            raise error(400, '请选择双向连接或只读订阅')
        if not origin:
            raise error(403, '请从本站 HTTPS 地址打开手机日历设置')
        if db.execute('SELECT count(*) FROM phone_calendar_keys WHERE user_id=?', (uid,)).fetchone()[0] >= 16:
            raise error(409, '已达到 16 个连接，请先撤销不用的连接')
        key, secret = 'nm-' + secrets.token_hex(8), secrets.token_urlsafe(32)
        now = int(time.time())
        db.execute('''INSERT INTO phone_calendar_keys(id,user_id,kind,digest,created,sync_deletions)
                      VALUES(?,?,?,?,?,?)''', (key, uid, kind, sha(secret), now, sync_deletions))
        result = dict(id=key, kind=kind, created=now, lastRead=None)
        if kind == 'dav':
            result.update(server=origin + DAV + '/', username=key, password=secret,
                          profile=BASE + '/profile/' + key + '.mobileconfig?' + urlencode({'owner':uid}),
                          syncDeletions=sync_deletions, deletionPolicyVersion=0)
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
    if status not in (204, 304):
        handler.send_header('Content-Length', str(len(data)))
    handler.end_headers()
    if data and handler.command != 'HEAD':
        handler.wfile.write(data)


def fields(task):
    if (not isinstance(task, dict) or not isinstance(task.get('id'), str) or not task['id']
            or task.get('content_type', 'task') != 'task' or task.get('status') in ('cancelled', 'completed', 'done')
            or task.get('recycleBin') or not isinstance(task.get('title'), str)):
        return None
    due = task.get('due')
    if not isinstance(due, dict):
        return None
    try:
        day = date.fromisoformat(due['date']).isoformat()
        clock = due.get('time') or ''
        if clock:
            datetime.strptime(clock, '%H:%M')
            if not re.fullmatch(r'\d\d:\d\d', clock):
                return None
    except (KeyError, TypeError, ValueError):
        return None
    return (task['id'], task['title'], day, clock)


def version(db, uid):
    row = db.execute("SELECT version FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    return row[0] if row else 0


def project(db, uid):
    """Refresh once per changed workspace. A downgraded read transaction is never upgraded in place."""
    if not db.in_transaction:
        db.execute('BEGIN')
    state = db.execute('SELECT * FROM phone_calendar_state WHERE user_id=?', (uid,)).fetchone()
    if state and state['version'] == version(db, uid):
        return state
    # Callers that already hold a write lock use refresh_locked directly.
    db.rollback()
    db.execute('BEGIN IMMEDIATE')
    refresh_locked(db, uid)
    db.commit()
    db.execute('BEGIN')
    return db.execute('SELECT * FROM phone_calendar_state WHERE user_id=?', (uid,)).fetchone()


def refresh_locked(db, uid):
    current = version(db, uid)
    state = db.execute('SELECT * FROM phone_calendar_state WHERE user_id=?', (uid,)).fetchone()
    if state and state['version'] == current:
        return state
    # A task may have been removed and restored between two projections.
    # Expire old versions when the intermediate workspace state was not observed.
    skipped_versions = state and current > state['version'] + 1
    data = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    active = {row['task_id']: row for row in db.execute(
        'SELECT * FROM phone_calendar_events WHERE user_id=? AND day IS NOT NULL', (uid,))}
    now = int(time.time())
    for task in json.loads(data[0]) if data else ():
        values = fields(task)
        if values is None:
            continue
        tid, title, day, clock = values
        old = active.pop(tid, None)
        if old and not skipped_versions and (old['title'], old['day'], old['clock']) == (title, day, clock):
            continue
        name = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([uid, tid])))
        db.execute('''INSERT INTO phone_calendar_events VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(user_id,name) DO UPDATE SET task_id=excluded.task_id,title=excluded.title,
            day=excluded.day,clock=excluded.clock,revision=excluded.revision,modified=excluded.modified''',
                   (uid, name, *values, current, now))
    db.executemany('''UPDATE phone_calendar_events SET task_id=NULL,title=NULL,day=NULL,clock=NULL,
                      revision=?,modified=? WHERE user_id=? AND name=?''',
                   ((current,now,uid,row['name']) for row in active.values()))
    db.execute('''INSERT INTO phone_calendar_state VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET version=excluded.version''',
               (uid, current, secrets.token_hex(12)))
    return db.execute('SELECT * FROM phone_calendar_state WHERE user_id=?', (uid,)).fetchone()


def event(row):
    item = Event()
    item.add('uid', row['name'] + '@tasks.niuma')
    item.add('summary', row['title'])
    item.add('sequence', row['revision'])
    item.add('dtstamp', datetime.fromtimestamp(row['modified'], timezone.utc))
    start = date.fromisoformat(row['day'])
    if row['clock']:
        start = datetime.fromisoformat(row['day'] + 'T' + row['clock']).replace(tzinfo=BEIJING).astimezone(timezone.utc)
    item.add('dtstart', start)
    return item


def calendar(rows, named=False):
    cal = Calendar()
    cal.add('prodid', '-//Niuma Manager//Assignments//ZH')
    cal.add('version', '2.0')
    if named:
        cal.add('x-wr-calname', NAME)
    for row in rows:
        cal.add_component(event(row))
    return cal.to_ical()


def export(db, uid):
    return calendar(db.execute('SELECT * FROM phone_calendar_events WHERE user_id=? AND day IS NOT NULL ORDER BY name', (uid,)), named=True)


def etag(row):
    return f'"{row["name"]}-{row["revision"]}"'


class RequestCalendarParser(ComponentIcalParser):
    """Keep incoming VTIMEZONE definitions local to this HTTP request."""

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


def deadline_datetime(cal, prop):
    start = prop.dt
    tzid = prop.params.get('TZID')
    if not tzid:
        return start if start.tzinfo else start.replace(tzinfo=BEIJING)
    zones = [zone for zone in cal.walk('VTIMEZONE') if str(zone.get('TZID')) == tzid]
    if zones:
        zone, = zones
        timezone_info = zone.to_tz(lookup_tzid=False)
    else:
        timezone_info = ZoneInfo(tzid)
    # A custom TZID is meaningful only with the rules embedded by this client.
    return start.replace(tzinfo=timezone_info)


def reschedule(db, uid, row, content, error):
    try:
        cal = parse_request_calendar(content)
        items = [x for x in cal.subcomponents if x.name != 'VTIMEZONE']
        if cal.name != 'VCALENDAR' or len(items) != 1 or items[0].name != 'VEVENT' or cal.get('METHOD'):
            raise ValueError()
        item = items[0]
        if (item.errors or str(item.get('UID')) != row['name'] + '@tasks.niuma'
                or str(item.get('SUMMARY')) != row['title'] or
                any(key in item for key in ('RRULE', 'RDATE', 'EXDATE', 'RECURRENCE-ID', 'ATTENDEE', 'ORGANIZER'))
                or str(item.get('STATUS', '')).upper() == 'CANCELLED'):
            raise ValueError()
        start = item['DTSTART'].dt
        if isinstance(start, datetime):
            if start.second or start.microsecond:
                raise ValueError()
            local = deadline_datetime(cal, item['DTSTART']).astimezone(BEIJING)
            due = dict(date=local.date().isoformat(), precision='datetime', time=local.strftime('%H:%M'))
        elif isinstance(start, date):
            due = dict(date=start.isoformat(), precision='date')
        else:
            raise ValueError()
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise error(409, '仅支持修改现有作业的开始日期或时刻（精确到分钟）') from None
    if (row['day'], row['clock']) == (due['date'], due.get('time','')):
        return
    saved = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    tasks = json.loads(saved[0])
    for task in tasks:
        if task.get('id') == row['task_id']:
            task['due'] = due
            break
    else:
        raise error(409, '作业已变化，请重新同步')
    db.execute("UPDATE workspace SET value=?,version=version+1 WHERE user_id=? AND name='tasks'", (json.dumps(tasks,ensure_ascii=False),uid))
    refresh_locked(db, uid)


def trash_assignment(db, uid, row, error):
    saved = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    tasks = json.loads(saved['value']) if saved else []
    task = next((item for item in tasks if isinstance(item, dict) and item.get('id') == row['task_id']), None)
    if fields(task) is None:
        raise error(409, '作业已变化，请重新同步')
    task['recycleBin'] = dict(deletedAt=datetime.now(timezone.utc).isoformat(), status=task.get('status', 'not_started'))
    task['status'] = 'cancelled'
    db.execute("UPDATE workspace SET value=?,version=version+1 WHERE user_id=? AND name='tasks'",
               (json.dumps(tasks, ensure_ascii=False), uid))
    refresh_locked(db, uid)
