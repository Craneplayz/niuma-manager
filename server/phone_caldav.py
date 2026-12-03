"""Xandikos handles DAV discovery, property selection, calendar filtering and multiget."""
import io
import logging
import re
import time
from datetime import date, datetime, timedelta
from functools import cached_property
from itertools import islice
from urllib.parse import parse_qs, unquote, urlsplit
from xml.etree import ElementTree as ET

from defusedxml.ElementTree import fromstring
from xandikos import caldav, sync, webdav
from xandikos.icalendar import CalendarFilter, ComponentFilter, ICalendarFile

import phone_calendar as pc

# Xandikos includes resource paths in optional-property diagnostics. Our HTTP
# metrics use fixed route names and report failures without private identifiers.
_dav_log = logging.getLogger('xandikos')
_dav_log.addHandler(logging.NullHandler())
_dav_log.propagate = False

ALLOW = 'OPTIONS, PROPFIND, REPORT, GET, HEAD, PUT'
ZONE = 'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VTIMEZONE\r\nTZID:Asia/Shanghai\r\nBEGIN:STANDARD\r\nDTSTART:19700101T000000\r\nTZOFFSETFROM:+0800\r\nTZOFFSETTO:+0800\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\nEND:VCALENDAR\r\n'


class Assignment(webdav.Resource):
    content_type = 'text/calendar'

    def __init__(self, row):
        self.row = row

    def get_displayname(self):
        return self.row['title']

    def get_content_type(self):
        return self.content_type

    @cached_property
    def data(self):
        return pc.calendar([self.row])

    async def get_body(self):
        return [self.data]

    async def get_file(self):
        return ICalendarFile([self.data], self.content_type)

    async def get_etag(self):
        return pc.etag(self.row)


class Folder(webdav.Collection):
    def __init__(self, name, children):
        self.name, self.children = name, children

    def get_displayname(self):
        return self.name

    def members(self):
        return self.children.items()

    def get_content_type(self):
        raise KeyError

    def get_ctag(self):
        raise KeyError

    async def get_etag(self):
        raise KeyError


class Principal(Folder):
    resource_types = [webdav.COLLECTION_RESOURCE_TYPE, webdav.PRINCIPAL_RESOURCE_TYPE]

    def __init__(self, path, book):
        super().__init__(pc.NAME, {'assignments': book})
        self.path = path

    def get_principal_url(self):
        return self.path

    def get_calendar_home_set(self):
        return [self.path]


def assignment_days(query):
    """Return a conservative date window for a plain VEVENT time-range filter."""
    if len(query.children) != 1:
        return None
    calendar = query.children[0]
    if calendar.name != 'VCALENDAR' or calendar.is_not_defined or calendar.time_range or len(calendar.children) != 1:
        return None
    event = calendar.children[0]
    if not isinstance(event, ComponentFilter) or event.name != 'VEVENT' or event.is_not_defined or event.children or not event.time_range:
        return None
    start, end = event.time_range.start, event.time_range.end
    if not isinstance(start, datetime) or not isinstance(end, datetime):
        return None
    if start.utcoffset() != timedelta(0) or end.utcoffset() != timedelta(0):
        return None
    # The projection stores a Beijing wall date. All-day dates can be interpreted in
    # the client's time zone and last one day. Keep those boundaries for the DAV filter.
    first = max(1, start.toordinal() - 2)
    last = min(date.max.toordinal(), end.toordinal() + 2)
    return date.fromordinal(first).isoformat(), date.fromordinal(last).isoformat()


class Assignments(caldav.Calendar):
    def __init__(self, db, uid, state, sync_deletions):
        self.db, self.uid = db, uid
        self.sync_deletions = sync_deletions
        self.prefix = 'urn:niuma:' + state['epoch'] + ':'
        self.version = state['version']
        self.query_zone = None

    def get_displayname(self):
        return pc.NAME

    def get_content_type(self):
        raise KeyError

    def get_calendar_timezone(self):
        return ZONE

    def get_supported_calendar_components(self):
        return ['VEVENT']

    def get_supported_calendar_data_types(self):
        return [('text/calendar', '2.0')]

    def get_sync_token(self):
        return self.prefix + str(self.version)

    get_ctag = get_sync_token

    async def get_etag(self):
        raise KeyError

    def members(self, days=None):
        statement = 'SELECT * FROM phone_calendar_events WHERE user_id=? AND day IS NOT NULL'
        args = (self.uid,)
        if days:
            first, last = days
            statement += ' AND day <= ? AND (day >= ? OR ends_at >= ?)'
            args += (last, first, first)
        for row in self.db.execute(statement, args):
            yield row['href'] or row['name'] + '.ics', Assignment(row)

    def subcollections(self):
        return ()

    def calendar_query(self, create_filter):
        query = create_filter(lambda default_zone: CalendarFilter(self.query_zone or default_zone))
        if len(query.children) == 1:
            root = query.children[0]
            if root.name == 'VCALENDAR' and not root.is_not_defined and not root.time_range and (
                    not root.children or len(root.children) == 1 and isinstance(root.children[0], ComponentFilter)
                    and root.children[0].name == 'VEVENT' and not root.children[0].children
                    and not root.children[0].is_not_defined and not root.children[0].time_range):
                # Every member is a single VEVENT, so no iCalendar parsing is needed here.
                yield from self.members()
                return
        for name, obj in self.members(assignment_days(query)):
            if query.check(name, ICalendarFile([obj.data], obj.content_type)):
                yield name, obj

    def changed_rows(self, token):
        params = [self.uid]
        where = 'day IS NOT NULL'
        if token:
            suffix = token.removeprefix(self.prefix)
            cursor = re.fullmatch(r'(\d{1,19})(?:/([a-f0-9-]{36}))?', suffix)
            if suffix == token or not cursor or int(cursor[1]) > self.version:
                raise webdav.PreconditionFailure('{DAV:}valid-sync-token', 'Invalid calendar sync token')
            if cursor[2]:
                where = '(revision,name)>(?,?)'
                params.extend([int(cursor[1]),cursor[2]])
            else:
                where = 'revision>?'
                params.append(int(cursor[1]))
        return self.db.execute('SELECT * FROM phone_calendar_events WHERE user_id=? AND ' + where +
                               ' ORDER BY revision,name', params)


class Privileges(webdav.Property):
    name = '{DAV:}current-user-privilege-set'
    in_allprops = False

    async def get_value(self, href, resource, el, environ):
        names = ['read']
        if isinstance(resource, (Assignment, Assignments)):
            names.append('write-content')
        if isinstance(resource, Assignments):
            names.append('bind')
        if isinstance(resource, Assignments) and resource.sync_deletions:
            names.append('unbind')
        for name in names:
            ET.SubElement(ET.SubElement(el, '{DAV:}privilege'), '{DAV:}' + name)


class ChangeReport(sync.SyncCollectionReporter):
    resource_type = caldav.CALENDAR_RESOURCE_TYPE

    @webdav.multistatus
    async def report(self, environ, body, resources, properties, href, book, depth, strict):
        if body.findtext('{DAV:}sync-level') != '1':
            raise webdav.BadRequestError('Expected sync-level 1')
        rows = book.changed_rows(body.findtext('{DAV:}sync-token'))
        limit = body.find('{DAV:}limit')
        max_rows = None
        if limit is not None:
            value = limit.findtext('{DAV:}nresults') or ''
            if not re.fullmatch(r'[1-9][0-9]{0,8}', value):
                raise webdav.BadRequestError('Expected a positive sync limit')
            max_rows = int(value)
            rows = islice(rows, max_rows + 1)
        props = dict(properties)
        data = caldav.CalendarDataProperty()
        props[data.name] = data
        requested = body.findall('{DAV:}prop/*')
        token = book.get_sync_token()
        for index, row in enumerate(rows):
            if index == max_rows:
                yield webdav.Status(href, '507 Insufficient Storage', error=ET.Element('{DAV:}number-of-matches-within-limits'))
                token = book.prefix + str(previous['revision']) + '/' + previous['name']
                break
            previous = row
            subhref = href.rstrip('/') + '/' + (row['href'] or row['name'] + '.ics')
            if row['day'] is None:
                yield webdav.Status(subhref, '404 Not Found')
            else:
                item = Assignment(row)
                selected = [await webdav.get_property_from_element(subhref,item,props,environ,prop) for prop in requested]
                yield webdav.Status(subhref, propstat=selected)
        yield sync.SyncToken(token)


class Token(sync.SyncTokenProperty):
    resource_type = caldav.CALENDAR_RESOURCE_TYPE


class Backend(webdav.Backend):
    def __init__(self, db, uid, state, sync_deletions=False):
        self.db, self.uid = db, uid
        self.book = Assignments(db, uid, state, sync_deletions)
        self.path = pc.principal_path(uid)
        self.collection = self.path + 'assignments/'
        self.principal = Principal(self.path, self.book)
        self.root = Folder(pc.NAME, {self.path.split('/')[-2]: self.principal})

    def assignment_filename(self, path):
        if not path.startswith(self.collection):
            return None
        filename = path[len(self.collection):]
        # Individual resources are direct children. Accept common client-generated names
        # including UUIDs, domain-qualified UIDs and encoded Unicode names.
        if (not filename.lower().endswith('.ics') or not 4 < len(filename.encode('utf-8')) <= 255
                or filename.startswith('.') or any(c in '/\\%?#:' or ord(c) < 32 or ord(c) == 127 for c in filename)):
            return None
        return filename

    def get_resource(self, path):
        slash = path.rstrip('/') + '/'
        if slash == pc.DAV + '/':
            return self.root
        if slash == self.path:
            return self.principal
        if slash == self.collection:
            return self.book
        filename = self.assignment_filename(path)
        if filename is None:
            return None
        row = self.db.execute("""SELECT * FROM phone_calendar_events WHERE user_id=?
            AND coalesce(href, name || '.ics')=? AND day IS NOT NULL""", (self.uid, filename)).fetchone()
        return Assignment(row) if row else None


class CalendarDAVApp(webdav.WebDAVApp):
    def _get_resource_from_environ(self, request, environ):
        # Xandikos quotes DAV hrefs when emitting XML. Give it the same decoded
        # path used for lookup so an already-escaped filename is quoted just once.
        _, path, resource = super()._get_resource_from_environ(request, environ)
        return path, path, resource


def discovery(backend, handler, path, origin, content):
    app = CalendarDAVApp(backend)
    app.register_reporters([caldav.CalendarMultiGetReporter(), caldav.CalendarQueryReporter(), ChangeReport()])
    app.register_properties([
        webdav.ResourceTypeProperty(), webdav.DisplayNameProperty(), webdav.PrincipalURLProperty(),
        webdav.CurrentUserPrincipalProperty(lambda _: backend.path), webdav.GetETagProperty(),
        webdav.GetContentTypeProperty(), webdav.SupportedReportSetProperty(app.reporters),
        webdav.AppleGetCTagProperty(), Token(), Privileges(), caldav.CalendarHomeSetProperty(),
        caldav.SupportedCalendarComponentSetProperty(), caldav.SupportedCalendarDataProperty(),
    ])
    parsed = urlsplit(origin)
    env = dict(REQUEST_METHOD=handler.command, SCRIPT_NAME='', PATH_INFO=path,
               SERVER_NAME=parsed.hostname, SERVER_PORT=str(parsed.port or (443 if parsed.scheme=='https' else 80)),
               HTTP_HOST=parsed.netloc, HTTP_DEPTH=handler.headers.get('Depth', '0' if handler.command=='REPORT' else '1'),
               CONTENT_LENGTH=str(len(content)))
    if content:
        env['CONTENT_TYPE'] = handler.headers.get('Content-Type', 'application/xml')
    env.update({'wsgi.url_scheme': parsed.scheme, 'wsgi.input': io.BytesIO(content)})
    result = {}
    def start(status, headers):
        result.update(status=int(status.split()[0]), headers=dict(headers))
    data = b''.join(app.handle_wsgi_request(env, start))
    return result['status'], data, result['headers'].get('Content-Type', 'application/xml')


def require_current_version(match, resource, error):
    if not re.fullmatch(r' *"[^":, ]+"(?: *, *"[^":, ]+")* *', match):
        raise error(428, '请先读取此作业的当前版本')
    if not webdav.etag_matches(match, pc.etag(resource.row)):
        raise error(412, '作业已变化，请重新同步')


def cache_matches(condition, tag):
    return any(part == '*' or part.removeprefix('W/') == tag for part in
               (entry.strip() for entry in condition.split(',')))


def record_activity(db, key, *, read=False, written=False):
    now = int(time.time())
    columns = ['last_read']  # Historical column records contact, including discovery.
    if read:
        columns.append('last_data_read')
    if written:
        columns.append('last_write')
    due = [column for column in columns if key[column] is None or key[column] <= now - 60]
    if due:
        assignments = ', '.join(f'{column}=max(coalesce({column}, 0), ?)' for column in due)
        db.execute('UPDATE phone_calendar_keys SET ' + assignments + ' WHERE id=?',
                   (*[now for _ in due], key['id']))


def handle(handler, path, connection, origins, error):
    is_dav = path == pc.DAV or path.startswith(pc.DAV + '/')
    is_feed = path.startswith(pc.FEED)
    if not is_dav and not is_feed and path != '/.well-known/caldav':
        return False
    if path == '/.well-known/caldav':
        pc.raw(handler, 301, headers={'Location': pc.DAV + '/'})
        return True
    method = handler.command
    feed_options = parse_qs(urlsplit(handler.path).query) if is_feed else {}
    origin = pc.public_origin(handler, origins)
    if not origin:
        raise error(403, '日历连接需要本站 HTTPS 地址')
    if method == 'OPTIONS' and is_dav:
        allow = ALLOW
        if path.endswith('.ics') and handler.headers.get('Authorization'):
            with connection() as db:
                key = pc.credential(db, handler.headers)
                if key and key['sync_deletions'] and path.startswith(pc.principal_path(key['user_id']) + 'assignments/'):
                    allow += ', DELETE'
        pc.raw(handler, 200, headers={'Allow': allow, 'DAV': '1, calendar-access, sync-collection'})
        return True
    feed = path[len(pc.FEED):].removesuffix('.ics') if is_feed else None

    def authorized(db):
        key = pc.credential(db, handler.headers, feed)
        if not key:
            pc.raw(handler, 404 if is_feed else 401, headers={} if is_feed else {'WWW-Authenticate': 'Basic realm="Niuma Calendar", charset="UTF-8"'})
        return key

    with connection() as db:
        key = authorized(db)
        if not key:
            return True
        if (is_feed and method not in ('GET','HEAD')) or (is_dav and method not in (*ALLOW.split(', '), 'DELETE')):
            pc.raw(handler, 405, headers={'Allow': 'GET, HEAD' if is_feed else ALLOW})
            return True
        length = int(handler.headers.get('Content-Length', '0'))
        if handler.headers.get('Transfer-Encoding') or not 0 <= length <= 262144:
            handler.close_connection = True
            raise error(413, '日历请求体过大或缺少确定长度')
        content = handler.rfile.read(length)
        if method in ('PROPFIND','REPORT') and content:
            try:
                root = fromstring(content)
                if sum(1 for _ in root.iter()) > 2048:
                    raise ValueError()
            except (ET.ParseError, ValueError):
                raise error(400, '日历查询格式无效') from None
        uid = key['user_id']
        if is_feed and feed_options.get('profile') == ['1']:
            if not origin.startswith('https://'):
                raise error(403, '只读描述文件需要 HTTPS 地址')
            data = pc.apple_profile(origin, key['id'], feed_url=origin + path) if method == 'GET' else None
            pc.raw(handler, 200, data, 'application/x-apple-aspen-config',
                   {'Content-Disposition': 'attachment; filename="niuma-subscription.mobileconfig"'})
            return True
        if method in ('PUT', 'DELETE'):
            db.execute('BEGIN IMMEDIATE')
            state = pc.refresh_locked(db, uid)
        else:
            state = pc.project(db, uid)
        key = authorized(db)
        if not key:
            return True
        backend = Backend(db, uid, state, bool(key['sync_deletions']))
        decoded_path = unquote(path)
        resource = backend.get_resource(decoded_path) if is_dav else None
        headers = {}
        read = written = False
        downloading = is_feed and feed_options.get('download') == ['1']
        if method == 'REPORT' and content and root.tag == '{urn:ietf:params:xml:ns:caldav}calendar-query':
            zone = root.find('{urn:ietf:params:xml:ns:caldav}timezone')
            if zone is not None:
                try:
                    definition, = pc.parse_request_calendar(zone.text or '').walk('VTIMEZONE')
                    backend.book.query_zone = definition.to_tz(lookup_tzid=False)
                except (AttributeError, ValueError, TypeError, KeyError, OverflowError):
                    raise error(400, '日历查询的时区定义无效') from None
                root.remove(zone)
                content = ET.tostring(root, encoding='utf-8')
        if is_feed:
            latest = db.execute('SELECT max(content_revision) FROM phone_calendar_events WHERE user_id=?', (uid,)).fetchone()[0]
            tag = f'"{backend.book.prefix}{latest or 0}"'
            headers['ETag'] = tag
            if downloading:
                headers['Content-Disposition'] = 'attachment; filename="assignments.ics"'
            cached = cache_matches(handler.headers.get('If-None-Match', ''), tag)
            status, mime = (304, None) if cached else (200, 'text/calendar; charset=utf-8')
            read = method == 'GET' and not downloading and (not cached or key['last_data_read'] is not None)
            data = pc.export(db, uid) if method == 'GET' and not cached else None
        elif method == 'PUT':
            filename = backend.assignment_filename(decoded_path)
            if not filename:
                raise error(403, '只能在本账号的作业日历内新增或修改日程')
            if resource:
                if cache_matches(handler.headers.get('If-None-Match', ''), pc.etag(resource.row)):
                    raise error(412, '此日程已存在，请重新同步')
                require_current_version(handler.headers.get('If-Match', ''), resource, error)
            elif handler.headers.get('If-Match'):
                raise error(412, '此作业已移除，请重新同步')
            written = pc.put_assignment(db, uid, resource.row if resource else None, filename, content, error)
            status, data, mime = 204 if resource else 201, b'', None
        elif method == 'DELETE':
            if not key['sync_deletions'] or resource is not None and not isinstance(resource, Assignment):
                pc.raw(handler, 405, headers={'Allow': ALLOW})
                return True
            if resource is None:
                pc.raw(handler, 404)
                return True
            require_current_version(handler.headers.get('If-Match', ''), resource, error)
            pc.trash_assignment(db, uid, resource.row, error)
            written = True
            status, data, mime = 204, b'', None
        elif resource is None:
            status, data, mime = 404, b'', None
        elif method in ('GET','HEAD'):
            if not isinstance(resource, Assignment):
                status, data, mime = 405, b'', None
            else:
                tag = pc.etag(resource.row)
                headers['ETag'] = tag
                cached = cache_matches(handler.headers.get('If-None-Match', ''), tag)
                status, mime = (304, None) if cached else (200, 'text/calendar; charset=utf-8')
                read = method == 'GET' and (not cached or key['last_data_read'] is not None)
                data = resource.data if method == 'GET' and not cached else None
        else:
            if handler.headers.get('Depth','1') not in ('0','1','infinity'):
                raise error(400, '无效的日历查询深度')
            status, data, mime = discovery(backend, handler, path, origin, content)
            if method == 'REPORT' and status == 207 and resource is backend.book and content:
                # A property-only discovery or sync never establishes that an event was downloaded.
                read = (root.find('{DAV:}prop/{urn:ietf:params:xml:ns:caldav}calendar-data') is not None
                        and b'BEGIN:VCALENDAR' in data)
        if written:
            record_activity(db, key, written=True)
        db.commit()
        if status < 400 and not written and not downloading:
            record_activity(db, key, read=read)
            db.commit()
    pc.raw(handler, status, data, mime, headers)
    return True
