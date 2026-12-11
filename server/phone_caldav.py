"""Xandikos handles DAV discovery, property selection, calendar filtering and multiget."""
import io
import logging
import re
import time
from datetime import date, datetime, timedelta
from functools import cached_property, lru_cache
from itertools import islice
from urllib.parse import parse_qs, unquote, urlsplit
from xml.etree import ElementTree as ET

from defusedxml.ElementTree import fromstring
from icalendar import Calendar, Timezone
from xandikos import access, caldav, sync, webdav
from xandikos.icalendar import CalendarFilter, ComponentFilter, ICalendarFile

import phone_calendar as pc
import submission_runtime
import task_operations
import usage

# Xandikos includes resource paths in optional-property diagnostics. Our HTTP
# metrics use fixed route names and report failures without private identifiers.
_dav_log = logging.getLogger('xandikos')
_dav_log.addHandler(logging.NullHandler())
_dav_log.propagate = False

ALLOW = 'OPTIONS, PROPFIND, REPORT, GET, HEAD, PUT'
READ_ONLY = 'OPTIONS, PROPFIND, REPORT, GET, HEAD'


@lru_cache(maxsize=32)
def collection_timezone(zone):
    calendar = Calendar()
    calendar.add('version', '2.0')
    calendar.add('prodid', '-//Niuma Manager//Calendar//ZH')
    calendar.add_component(Timezone.from_tzinfo(zone))
    return calendar.to_ical().decode('utf-8')


class Assignment(webdav.Resource):
    content_type = 'text/calendar'

    def __init__(self, row, book):
        self.row, self.book = row, book

    def get_displayname(self):
        return self.row['title']

    def get_content_type(self):
        return self.content_type

    @cached_property
    def data(self):
        return pc.calendar([self.row], todo=self.book.todo)

    @property
    def receipt_name(self):
        return self.book.component + '/' + self.row['name']

    def downloaded(self):
        self.book.received[self.receipt_name] = self.row['revision']

    async def get_body(self):
        return [self.data]

    async def get_file(self):
        return ICalendarFile([self.data], self.content_type)

    async def get_etag(self):
        return pc.etag(self.row, self.book.todo)


class CalendarData(caldav.CalendarDataProperty):
    async def get_value_ext(self, href, resource, el, environ, requested):
        await super().get_value_ext(href, resource, el, environ, requested)
        if not isinstance(resource, Assignment):
            return
        if not len(requested):
            resource.downloaded()
            return
        ns = '{urn:ietf:params:xml:ns:caldav}'
        component = requested.find(f"{ns}comp[@name='VCALENDAR']/{ns}comp[@name='{resource.book.component}']")
        if component is None:
            return
        needed = {'UID', 'SUMMARY', 'SEQUENCE'}
        if resource.book.todo:
            needed.add('STATUS')
            if not resource.row['undated']:
                needed.add('DUE')
        else:
            needed.update(('DTSTART', 'DTEND'))
        selected = {prop.get('name') for prop in component.findall(ns+'prop') if prop.get('novalue') != 'yes'}
        if component.find(ns+'allprop') is not None or needed <= selected:
            resource.downloaded()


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

    def __init__(self, path, book, todos):
        super().__init__(pc.NAME, {'assignments': book, 'todos': todos})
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
    # The projection stores the task's local date. All-day dates can be interpreted in
    # the client's time zone and last one day. Keep those boundaries for the DAV filter.
    first = max(1, start.toordinal() - 2)
    last = min(date.max.toordinal(), end.toordinal() + 2)
    return date.fromordinal(first).isoformat(), date.fromordinal(last).isoformat()


class Assignments(caldav.Calendar):
    def __init__(self, db, uid, state, key, received, *, todo=False):
        self.db, self.uid = db, uid
        self.sync_deletions = bool(key['sync_deletions'])
        self.zone = pc.time_zone(key['time_zone'])
        self.received, self.todo = received, todo
        self.href_column = 'todo_href' if todo else 'href'
        self.dated_only = not todo and bool(key['uses_todos'])
        self.component = 'VTODO' if todo else 'VEVENT'
        self.visibility = pc.scope_filter(key['include_study_plans'], key['include_activities'])
        self.study_revision = key['study_revision']
        self.activities_revision = key['activities_revision']
        collection = 'in_todos=1' if todo else 'in_todos=0' if self.dated_only else '1'
        self.member_filter = f'{collection} AND {self.visibility}'
        self.revision_column = 'todo_revision' if todo else 'dated_revision' if self.dated_only else 'revision'
        self.prefix = 'urn:niuma:' + state['epoch'] + ':'
        if todo:
            self.prefix += 'todos:'
        elif self.dated_only:
            self.prefix += 'dated:'
        self.policy = key['deletion_policy_version']
        self.version = state['version']
        self.query_zone = None

    def get_displayname(self):
        return '牛马待办' if self.todo else pc.NAME

    def get_owner(self):
        return pc.principal_path(self.uid)

    def get_content_type(self):
        raise KeyError

    def get_calendar_timezone(self):
        return collection_timezone(self.zone)

    def get_supported_calendar_components(self):
        return [self.component]

    def get_supported_calendar_data_types(self):
        return [('text/calendar', '2.0')]

    def get_sync_token(self):
        return self.prefix + str(self.version)

    def get_ctag(self):
        return self.get_sync_token() + '/p' + str(self.policy)

    async def get_etag(self):
        raise KeyError

    def members(self, days=None):
        statement = 'SELECT * FROM phone_calendar_events WHERE user_id=? AND day IS NOT NULL AND ' + self.member_filter
        args = (self.uid,)
        if days:
            first, last = days
            statement += ' AND day <= ? AND (day >= ? OR ends_at >= ?)'
            args += (last, first, first)
        for row in self.db.execute(statement, args):
            yield row[self.href_column] or row['name'] + '.ics', Assignment(row, self)

    def subcollections(self):
        return ()

    def calendar_query(self, create_filter):
        query = create_filter(lambda default_zone: CalendarFilter(self.query_zone or default_zone))
        if len(query.children) == 1:
            root = query.children[0]
            if root.name == 'VCALENDAR' and not root.is_not_defined and not root.time_range and (
                    not root.children or len(root.children) == 1 and isinstance(root.children[0], ComponentFilter)
                    and root.children[0].name == self.component and not root.children[0].children
                    and not root.children[0].is_not_defined and not root.children[0].time_range):
                # All members have the collection's component type.
                yield from self.members()
                return
        for name, obj in self.members(assignment_days(query)):
            if query.check(name, ICalendarFile([obj.data], obj.content_type)):
                yield name, obj

    def changed_rows(self, token):
        # A scope switch is a per-key change, independent of the shared task revision.
        # A resource becoming hidden is delivered as a tombstone exactly once per cursor.
        selected = f'''SELECT *, ({self.member_filter}) AS visible,
            max(CASE WHEN {self.visibility} THEN {self.revision_column} ELSE visibility_revision END,
                CASE visibility WHEN 'study' THEN ? WHEN 'activities' THEN ?
                     WHEN 'basic' THEN ? ELSE 0 END) AS change_revision
            FROM phone_calendar_events WHERE user_id=? AND {self.revision_column}>0'''
        params = [self.study_revision, self.activities_revision, self.activities_revision, self.uid]
        where = 'day IS NOT NULL AND visible'
        if token:
            suffix = token.removeprefix(self.prefix)
            cursor = re.fullmatch(r'(\d{1,19})(?:/([a-f0-9-]{36}))?', suffix)
            if suffix == token or not cursor or int(cursor[1]) > self.version:
                raise webdav.PreconditionFailure('{DAV:}valid-sync-token', 'Invalid calendar sync token')
            if cursor[2]:
                where = '(change_revision,name)>(?,?)'
                params.extend([int(cursor[1]),cursor[2]])
            else:
                where = 'change_revision>?'
                params.append(int(cursor[1]))
        return self.db.execute(f'SELECT * FROM ({selected}) WHERE {where} ORDER BY change_revision,name', params)


class Privileges(webdav.Property):
    name = '{DAV:}current-user-privilege-set'
    in_allprops = False

    async def get_value(self, href, resource, el, environ):
        names = ['read']
        if isinstance(resource, Assignments) or isinstance(resource, Assignment) and resource.row['role'] != 'study':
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
        data = CalendarData()
        props[data.name] = data
        requested = body.findall('{DAV:}prop/*')
        token = book.get_sync_token()
        for index, row in enumerate(rows):
            if index == max_rows:
                yield webdav.Status(href, '507 Insufficient Storage', error=ET.Element('{DAV:}number-of-matches-within-limits'))
                token = book.prefix + str(previous['change_revision']) + '/' + previous['name']
                break
            previous = row
            subhref = href.rstrip('/') + '/' + (row[book.href_column] or row['name'] + '.ics')
            if row['day'] is None or not row['visible']:
                yield webdav.Status(subhref, '404 Not Found')
            else:
                item = Assignment(row, book)
                selected = [await webdav.get_property_from_element(subhref,item,props,environ,prop) for prop in requested]
                yield webdav.Status(subhref, propstat=selected)
        yield sync.SyncToken(token)


class CalendarOwner(access.OwnerProperty):
    resource_type = caldav.CALENDAR_RESOURCE_TYPE


class Token(sync.SyncTokenProperty):
    resource_type = caldav.CALENDAR_RESOURCE_TYPE


class Backend(webdav.Backend):
    def __init__(self, db, uid, state, key):
        self.db, self.uid = db, uid
        self.received = {}
        self.book = Assignments(db, uid, state, key, self.received)
        self.todos = Assignments(db, uid, state, key, self.received, todo=True)
        self.path = pc.principal_path(uid)
        self.collection = self.path + 'assignments/'
        self.todo_collection = self.path + 'todos/'
        self.principal = Principal(self.path, self.book, self.todos)
        self.root = Folder(pc.NAME, {self.path.split('/')[-2]: self.principal})

    def calendar_for(self, path):
        return self.todos if path.startswith(self.todo_collection) else self.book

    def assignment_filename(self, path):
        collection = self.todo_collection if path.startswith(self.todo_collection) else self.collection
        if not path.startswith(collection):
            return None
        filename = path[len(collection):]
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
        if slash == self.todo_collection:
            return self.todos
        if slash == self.collection:
            return self.book
        filename = self.assignment_filename(path)
        if filename is None:
            return None
        book = self.calendar_for(path)
        row = self.db.execute(f"""SELECT * FROM phone_calendar_events WHERE user_id=?
            AND coalesce({book.href_column}, name || '.ics')=? AND day IS NOT NULL AND """ + book.member_filter, (self.uid, filename)).fetchone()
        return Assignment(row, book) if row else None


class CalendarDAVApp(webdav.WebDAVApp):
    def _get_resource_from_environ(self, request, environ):
        # Xandikos quotes DAV hrefs when emitting XML. Give it the same decoded
        # path used for lookup so an already-escaped filename is quoted just once.
        _, path, resource = super()._get_resource_from_environ(request, environ)
        return path, path, resource


def discovery(backend, handler, path, origin, content):
    app = CalendarDAVApp(backend)
    multiget, query = caldav.CalendarMultiGetReporter(), caldav.CalendarQueryReporter()
    multiget.data_property = query.data_property = CalendarData()
    app.register_reporters([multiget, query, ChangeReport()])
    app.register_properties([
        webdav.ResourceTypeProperty(), webdav.DisplayNameProperty(), webdav.PrincipalURLProperty(),
        webdav.CurrentUserPrincipalProperty(lambda _: backend.path), webdav.GetETagProperty(),
        webdav.GetContentTypeProperty(), webdav.SupportedReportSetProperty(app.reporters),
        webdav.AppleGetCTagProperty(), Token(), Privileges(), CalendarOwner(), caldav.CalendarTimezoneProperty(), caldav.CalendarHomeSetProperty(),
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
    if not webdav.etag_matches(match, pc.etag(resource.row, resource.book.todo)):
        raise error(412, '作业已变化，请重新同步')


def matches_target(tag, target):
    try:
        expected, actual = urlsplit(target), urlsplit(tag)
        if actual.netloc or actual.scheme:
            if (actual.scheme != expected.scheme or actual.hostname != expected.hostname or actual.username is not None
                    or (actual.port or (443 if actual.scheme == 'https' else 80)) !=
                       (expected.port or (443 if expected.scheme == 'https' else 80))):
                return False
        return not actual.query and not actual.fragment and unquote(actual.path) == unquote(expected.path)
    except ValueError:
        return False


def check_device_version(db, key, resource, headers, error, target, *, deleting=False):
    match = headers.get('If-Match')
    dav_if = headers.get('If')
    if dav_if is not None:
        # Accept one positive entity-tag condition for the resource being written (RFC 4918).
        condition = re.fullmatch(r'\s*(?:<([^>]+)>\s*)?\(\s*\[("[^"\[\]]+")\]\s*\)\s*', dav_if)
        if not condition:
            raise error(412, '请重新读取事项后再修改')
        if condition[1] and not matches_target(condition[1], target):
            raise error(412, '条件中的事项与请求不符')
        require_current_version(condition[2], resource, error)
    if match is not None or dav_if is not None:
        if match is not None:
            require_current_version(match, resource, error)
        return False
    seen = db.execute('SELECT revision FROM phone_calendar_seen WHERE key_id=? AND name=? AND policy=?',
                      (key['id'],resource.receipt_name,key['deletion_policy_version'])).fetchone()
    if seen:
        if seen[0] != resource.row['revision']:
            raise error(412, '事项已变化，请重新读取')
        return not deleting  # An untagged edit must echo the server version in the iCalendar content.
    raise error(428, '请先读取此事项的当前版本')


def remember_downloads(db, key, received):
    # A late read can neither re-create a revoked credential nor replace a newer receipt.
    db.executemany('''INSERT INTO phone_calendar_seen(key_id,name,revision,policy)
        SELECT id,?,?,deletion_policy_version FROM phone_calendar_keys
        WHERE id=? AND deletion_policy_version=?
        ON CONFLICT(key_id,name) DO UPDATE SET revision=excluded.revision,policy=excluded.policy
        WHERE excluded.policy>policy OR (excluded.policy=policy AND excluded.revision>revision)''',
        ((name,revision,key['id'],key['deletion_policy_version']) for name,revision in received.items()))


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
    try:
        return route_request(handler, path, connection, origins, error)
    except error as exc:
        reasons = {409:'unsupported', 412:'changed', 422:'dateRequired', 428:'versionRequired'}
        if (handler.command in ('PUT','DELETE') and path.startswith(pc.DAV + '/')
                and exc.status in reasons and pc.public_origin(handler, origins)):
            with connection() as db:
                key = pc.credential(db, handler.headers)
                if key:
                    write_problem(db, key, reasons[exc.status])
        raise


def write_problem(db, key, reason):
    now = int(time.time())
    db.execute('''UPDATE phone_calendar_keys SET write_problem=?,write_problem_at=?
                  WHERE id=? AND (write_problem IS NOT ? OR write_problem_at<=?)''',
               (reason,now,key['id'],reason,now-60))


def write_request(handler, db, key, guard, path, origin, content, error):
    """Read the current DAV resource and mutate its task under the same P2 write lock."""
    uid = key['user_id']
    method = handler.command
    def write_error(status, message):
        # DAV clients recover from a failed conditional write by fetching the new ETag.
        return error(412 if status == 409 else status, message)

    with task_operations.task_write(handler, db, uid, write_error, expected=guard) as workspace:
        key = pc.credential(db, handler.headers)
        if not key or key['user_id'] != uid:
            return 401, {'WWW-Authenticate': 'Basic realm="Niuma Calendar", charset="UTF-8"'}
        backend = Backend(db, uid, pc.refresh_locked(db, uid), key)
        decoded_path = unquote(path)
        resource = backend.get_resource(decoded_path)
        book = backend.calendar_for(decoded_path)
        if isinstance(resource, Assignment) and resource.row['role'] == 'study':
            write_problem(db, key, 'readOnlyStudy')
            return 405, {'Allow': READ_ONLY}
        if method == 'PUT':
            filename = backend.assignment_filename(decoded_path)
            if not filename:
                raise error(403, '只能在本账号的作业日历内新增或修改日程')
            require_marker = False
            if resource:
                if cache_matches(handler.headers.get('If-None-Match', ''), pc.etag(resource.row, book.todo)):
                    raise error(412, '此日程已存在，请重新同步')
                require_marker = check_device_version(db, key, resource, handler.headers, error, origin + path)
            elif handler.headers.get('If-Match') is not None or handler.headers.get('If') is not None:
                raise error(412, '此作业已移除，请重新同步')
            pc.put_assignment(db, uid, workspace, resource.row if resource else None, filename, content,
                              error, book.todo, require_marker, book.zone)
        else:
            if not key['sync_deletions'] or resource is not None and not isinstance(resource, Assignment):
                if not key['sync_deletions'] and isinstance(resource, Assignment):
                    write_problem(db, key, 'deleteDisabled')
                return 405, {'Allow': ALLOW}
            if resource is None:
                return 404, {}
            check_device_version(db, key, resource, handler.headers, error, origin + path, deleting=True)
            pc.trash_assignment(workspace, resource.row, error)

    written = workspace['version'] != guard['version']
    if written:
        # Binary DAV replies bypass Handler.reply. Keep browser write side effects atomic too.
        before = {task['id']: task for task in handler.usage_tasks}
        changed = [task for task in workspace['value'] if task != before.get(task['id'])]
        submission_runtime.manual_task_write(db, uid, changed, previous=handler.usage_tasks)
        usage.workspace_changes(db, uid, handler.usage_tasks, workspace['value'])
        handler.usage_tasks = None
        pc.refresh_locked(db, uid)
        db.execute('UPDATE phone_calendar_state SET last_write_version=? WHERE user_id=?', (workspace['version'], uid))
        if book.todo and not key['uses_todos']:
            db.execute('UPDATE phone_calendar_keys SET uses_todos=1 WHERE id=?', (key['id'],))
    record_activity(db, key, written=written)
    if key['write_problem']:
        db.execute('UPDATE phone_calendar_keys SET write_problem=NULL,write_problem_at=NULL WHERE id=?', (key['id'],))
    return (204 if resource else 201), {}


def route_request(handler, path, connection, origins, error):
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
                if key and path.startswith(pc.principal_path(key['user_id'])):
                    uid = key['user_id']
                    resource = Backend(db, uid, pc.project(db, uid), key).get_resource(unquote(path))
                    if isinstance(resource, Assignment) and resource.row['role'] == 'study':
                        allow = READ_ONLY
                    elif key['sync_deletions']:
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
        uid = key['user_id']
        if method in ('PUT', 'DELETE'):
            guard = dict(owner=uid, generation=task_operations.generation(db, uid), version=pc.version(db, uid))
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
        if is_feed and feed_options.get('profile') == ['1']:
            if not origin.startswith('https://'):
                raise error(403, '只读描述文件需要 HTTPS 地址')
            data = pc.apple_profile(origin, key['id'], feed_url=origin + path) if method == 'GET' else None
            pc.raw(handler, 200, data, 'application/x-apple-aspen-config',
                   {'Content-Disposition': 'attachment; filename="niuma-subscription.mobileconfig"'})
            return True
        if method in ('PUT', 'DELETE'):
            status, headers = write_request(handler, db, key, guard, path, origin, content, error)
            db.commit()
            pc.raw(handler, status, headers=headers)
            return True
        state = pc.project(db, uid)
        key = authorized(db)
        if not key:
            return True
        backend = Backend(db, uid, state, key)
        decoded_path = unquote(path)
        resource = backend.get_resource(decoded_path) if is_dav else None
        book = backend.calendar_for(decoded_path)
        headers = {}
        read = False
        downloading = is_feed and feed_options.get('download') == ['1']
        if method == 'REPORT' and content and root.tag == '{urn:ietf:params:xml:ns:caldav}calendar-query':
            zone = root.find('{urn:ietf:params:xml:ns:caldav}timezone')
            if zone is not None:
                try:
                    definition, = pc.parse_request_calendar(zone.text or '').walk('VTIMEZONE')
                    book.query_zone = definition.to_tz(lookup_tzid=False)
                except (AttributeError, ValueError, TypeError, KeyError, OverflowError):
                    raise error(400, '日历查询的时区定义无效') from None
                root.remove(zone)
                content = ET.tostring(root, encoding='utf-8')
        if is_feed:
            tag = pc.feed_tag(db, uid, book.visibility, backend.book.prefix)
            headers['ETag'] = tag
            if downloading:
                headers['Content-Disposition'] = 'attachment; filename="assignments.ics"'
            cached = cache_matches(handler.headers.get('If-None-Match', ''), tag)
            status, mime = (304, None) if cached else (200, 'text/calendar; charset=utf-8')
            read = method == 'GET' and not downloading and (not cached or key['last_data_read'] is not None)
            data = pc.export(db, uid, book.visibility) if method == 'GET' and not cached else None
        elif resource is None:
            status, data, mime = 404, b'', None
        elif method in ('GET','HEAD'):
            if not isinstance(resource, Assignment):
                status, data, mime = 405, b'', None
            else:
                tag = pc.etag(resource.row, book.todo)
                headers['ETag'] = tag
                cached = cache_matches(handler.headers.get('If-None-Match', ''), tag)
                status, mime = (304, None) if cached else (200, 'text/calendar; charset=utf-8')
                read = method == 'GET' and (not cached or key['last_data_read'] is not None)
                data = resource.data if method == 'GET' and not cached else None
                if data:
                    resource.downloaded()
        else:
            if handler.headers.get('Depth','1') not in ('0','1','infinity'):
                raise error(400, '无效的日历查询深度')
            status, data, mime = discovery(backend, handler, path, origin, content)
            if method == 'REPORT' and status == 207 and resource is book and content:
                # A property-only discovery or sync never establishes that an event was downloaded.
                read = (root.find('{DAV:}prop/{urn:ietf:params:xml:ns:caldav}calendar-data') is not None
                        and b'BEGIN:VCALENDAR' in data)
        db.commit()
        if is_dav and status < 400:
            if backend.received:
                remember_downloads(db, key, backend.received)
            # Mere collection discovery does not demonstrate that the device displays tasks.
            # Switch this credential only after explicit VTODO use, leaving other devices alone.
            if book.todo and not key['uses_todos'] and (backend.received or
                    (method == 'REPORT' and content and root.tag == '{urn:ietf:params:xml:ns:caldav}calendar-query'
                     and any(el.get('name') == 'VTODO' for el in root.iter('{urn:ietf:params:xml:ns:caldav}comp-filter')))):
                db.execute('UPDATE phone_calendar_keys SET uses_todos=1 WHERE id=?', (key['id'],))
        if status < 400 and not downloading:
            record_activity(db, key, read=read)
        db.commit()
    pc.raw(handler, status, data, mime, headers)
    return True
