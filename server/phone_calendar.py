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
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

from server import operations, task_operations
from icalendar import Calendar, Event
from icalendar.parser.ical.component import ComponentIcalParser

BASE = '/api/phone-calendar'
DAV = '/api/caldav'
FEED = BASE + '/feed/'
PAIR = BASE + '/pair'
PAIR_WINDOW = 600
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
            revision INTEGER NOT NULL, modified INTEGER NOT NULL, ends_at TEXT, PRIMARY KEY(user_id,name));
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
    if 'last_data_read' not in columns:
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN last_data_read INTEGER')
        db.execute('ALTER TABLE phone_calendar_keys ADD COLUMN last_write INTEGER')
    event_columns = {column[1] for column in db.execute('PRAGMA table_info(phone_calendar_events)')}
    if 'ends_at' not in event_columns:
        db.execute('ALTER TABLE phone_calendar_events ADD COLUMN ends_at TEXT')
        # Old clients must fetch the revised representation, including unchanged tasks.
        db.execute('UPDATE phone_calendar_state SET version=-1, epoch=lower(hex(randomblob(12)))')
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
    elif path == PAIR and handler.command == 'POST':
        issue_pair(handler, db, uid, origin, body, error)
    elif path == BASE and handler.command == 'POST':
        kind = body.get('kind')
        sync_deletions = body.get('syncDeletions', False)
        fields = {'kind', 'syncDeletions'} if kind == 'dav' else {'kind'}
        if kind not in ('dav', 'feed') or set(body) - fields or type(sync_deletions) is not bool:
            raise error(400, '请选择双向连接或只读订阅')
        if not origin:
            raise error(403, '请从本站 HTTPS 地址打开手机日历设置')
        require_capacity(db, uid, error)
        key, secret = 'nm-' + secrets.token_hex(8), secrets.token_urlsafe(32)
        now = int(time.time())
        db.execute('''INSERT INTO phone_calendar_keys(id,user_id,kind,digest,created,sync_deletions)
                      VALUES(?,?,?,?,?,?)''', (key, uid, kind, sha(secret), now, sync_deletions))
        result = dict(id=key, kind=kind, created=now, lastContact=None, lastRead=None)
        if kind == 'dav':
            result.update(lastWrite=None, server=origin + DAV + '/', username=key, password=secret,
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
    if status not in (204, 304) and data is not None:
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


def interval_end(task, day, clock):
    source = task.get('sourceTimeRange')
    if not isinstance(source, dict) or source.get('precision') != ('datetime' if clock else 'date'):
        return None
    try:
        if clock:
            first, last = (datetime.fromisoformat(source[key]) for key in ('start','end'))
            if first.utcoffset() is None or last.utcoffset() is None or last <= first:
                return None
            current = datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=BEIJING)
            return (current + (last - first)).isoformat()
        first, last = (date.fromisoformat(source[key]) for key in ('start','end'))
        if last > first:
            # Source date ranges include their end day, while iCalendar excludes DTEND.
            return (date.fromisoformat(day) + (last - first) + timedelta(days=1)).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return None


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


def assignment_name(uid, tid):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([uid, tid])))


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
    if skipped_versions:
        # Invalidate stale device edits even for a task completed and restored between reads.
        # This guard changes DAV ETags, while unchanged iCalendar bytes keep their sequence.
        db.execute('UPDATE phone_calendar_events SET revision=? WHERE user_id=? AND day IS NOT NULL', (current, uid))
    now = int(time.time())
    for task in json.loads(data[0]) if data else ():
        values = fields(task)
        if values is None:
            continue
        tid, title, day, clock = values
        ends_at = interval_end(task, day, clock)
        old = active.pop(tid, None)
        if old and (old['title'], old['day'], old['clock'], old['ends_at']) == (title, day, clock, ends_at):
            continue
        name = assignment_name(uid, tid)
        db.execute('''INSERT INTO phone_calendar_events(user_id,name,task_id,title,day,clock,revision,modified,ends_at,content_revision)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(user_id,name) DO UPDATE SET task_id=excluded.task_id,title=excluded.title,
            day=excluded.day,clock=excluded.clock,revision=excluded.revision,modified=excluded.modified,
            ends_at=excluded.ends_at,content_revision=excluded.content_revision''',
                   (uid, name, *values, current, now, ends_at, current))
    db.executemany('''UPDATE phone_calendar_events SET task_id=NULL,title=NULL,day=NULL,clock=NULL,ends_at=NULL,
                      revision=?,content_revision=?,modified=? WHERE user_id=? AND name=?''',
                   ((current,current,now,uid,row['name']) for row in active.values()))
    db.execute('''INSERT INTO phone_calendar_state VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET version=excluded.version''',
               (uid, current, secrets.token_hex(12)))
    return db.execute('SELECT * FROM phone_calendar_state WHERE user_id=?', (uid,)).fetchone()


def event(row):
    item = Event()
    item.add('uid', row['ical_uid'] or row['name'] + '@tasks.niuma')
    item.add('summary', row['title'])
    item.add('sequence', row['content_revision'])
    item.add('dtstamp', datetime.fromtimestamp(row['modified'], timezone.utc))
    ends_at = row['ends_at']
    if row['clock']:
        start = datetime.fromisoformat(row['day'] + 'T' + row['clock']).replace(tzinfo=BEIJING).astimezone(timezone.utc)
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
    # Serialize one event at a time so a whole term's component trees never coexist.
    closing = b'END:VCALENDAR\r\n'
    data = bytearray(calendar((), named=True).removesuffix(closing))
    for row in db.execute('SELECT * FROM phone_calendar_events WHERE user_id=? AND day IS NOT NULL ORDER BY name', (uid,)):
        data.extend(event(row).to_ical())
    data.extend(closing)
    return data


def etag(row):
    return f'"{row["name"]}-{row["revision"]}-v2"'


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


def calendar_interval(cal, item, start):
    if 'DTEND' not in item and 'DURATION' not in item:
        return None
    if 'DTEND' in item and 'DURATION' in item:
        raise ValueError()
    timed = isinstance(start, datetime)
    if 'DURATION' in item:
        duration = item.decoded('DURATION')
        if not isinstance(duration, timedelta) or not timed and duration.seconds:
            raise ValueError()
        end = start + duration
    else:
        end = item['DTEND'].dt
        if not isinstance(end, date) or isinstance(end, datetime) != timed:
            raise ValueError()
        if timed:
            end = deadline_datetime(cal, item['DTEND']).astimezone(BEIJING)
    if end < start:
        raise ValueError()
    if timed:
        if end - start <= timedelta(seconds=1):
            return None
        if end.second or end.microsecond:
            raise ValueError()
    else:
        if end - start <= timedelta(days=1):
            return None
        end -= timedelta(days=1)
    return dict(start=start.isoformat(), end=end.isoformat(), precision='datetime' if timed else 'date',
                timezone='Asia/Shanghai')


def read_assignment(content, row, error):
    try:
        cal = parse_request_calendar(content)
        item, = (part for part in cal.subcomponents if part.name != 'VTIMEZONE')
        if (item.name != 'VEVENT' or item.errors or cal.get('METHOD')
                or any(key in item for key in ('RRULE', 'EXRULE', 'RDATE', 'EXDATE', 'RECURRENCE-ID', 'ATTENDEE', 'ORGANIZER'))
                or str(item.get('STATUS', '')).upper() == 'CANCELLED'):
            raise ValueError()
        title, event_uid = item['SUMMARY'], item['UID']
        if not isinstance(title, str) or not isinstance(event_uid, str) or not 0 < len(event_uid) <= 512:
            raise ValueError()
        if not row or title != row['title']:
            title = title.strip()
            if not 0 < len(title) <= 200 or any(ord(c) < 32 for c in title):
                raise ValueError()
        if any(ord(c) < 32 for c in event_uid) or row and event_uid != (row['ical_uid'] or row['name'] + '@tasks.niuma'):
            raise ValueError()
        start = item['DTSTART'].dt
        if isinstance(start, datetime):
            start = deadline_datetime(cal, item['DTSTART']).astimezone(BEIJING)
            if start.second or start.microsecond:
                raise ValueError()
            due = dict(date=start.date().isoformat(), precision='datetime', time=start.strftime('%H:%M'))
        elif isinstance(start, date):
            due = dict(date=start.isoformat(), precision='date')
        else:
            raise ValueError()
        # Source assignments keep their original duration as evidence when rescheduled.
        check_source_end = (row and not row['ical_uid'] and row['title'] == title
                            and (row['day'], row['clock']) == (due['date'], due.get('time', '')))
        span = calendar_interval(cal, item, start) if not row or row['ical_uid'] or check_source_end else None
        if check_source_end and ('DTEND' in item or 'DURATION' in item):
            if interval_end({'sourceTimeRange': span}, row['day'], row['clock']) != row['ends_at']:
                raise error(409, '来源作业保留原时长，可以移动开始时间')
        return str(event_uid), str(title), due, span, 'DTEND' in item or 'DURATION' in item
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise error(409, '请使用有标题和日期的单次日程，时刻精确到分钟') from None


def put_assignment(db, uid, row, filename, content, error):
    event_uid, title, due, span, has_end = read_assignment(content, row, error)
    workspace = task_operations.workspace(db, uid)
    tasks = workspace['value']
    if row is None:
        collision = db.execute("""SELECT 1 FROM phone_calendar_events WHERE user_id=? AND
            (coalesce(href, name || '.ics')=? OR coalesce(ical_uid, name || '@tasks.niuma')=?)""",
                               (uid, filename, event_uid)).fetchone()
        if collision:
            raise error(409, '此日程标识已使用，请重新同步')
        tid = str(uuid.uuid4())
        name = assignment_name(uid, tid)
        # The internal name survives completion and restore; the client owns its href and UID.
        db.execute("""INSERT INTO phone_calendar_events(user_id,name,href,ical_uid,revision,modified)
                      VALUES(?,?,?,?,?,?)""", (uid, name, filename, event_uid, workspace['version'] + 1, int(time.time())))
        task = dict(id=tid, title=title, due=due, status='not_started', plans=[], subtasks=[],
                    createdAt=datetime.now(timezone.utc).isoformat())
        if span:
            task['sourceTimeRange'] = span
        tasks.append(task)
    else:
        task = next((task for task in tasks if task.get('id') == row['task_id']), None)
        if fields(task) is None:
            raise error(409, '作业已变化，请重新同步')
        day, clock = due['date'], due.get('time', '')
        resize = bool(row['ical_uid'] and has_end and interval_end(task, day, clock) !=
                      interval_end({'sourceTimeRange': span}, day, clock))
        if (row['title'], row['day'], row['clock']) == (title, day, clock) and not resize:
            return False
        task.update(title=title, due=due)
        if resize:
            if span:
                task['sourceTimeRange'] = span
            else:
                task.pop('sourceTimeRange', None)
    task_operations.write_tasks(db, uid, tasks, workspace['version'] + 1)
    refresh_locked(db, uid)
    return True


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
