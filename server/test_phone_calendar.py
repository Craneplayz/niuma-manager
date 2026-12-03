"""Exercise calendar clients against a real threaded HTTP API and an isolated SQLite workspace."""
import base64
import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from xml.etree import ElementTree as ET
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import quote, unquote
from urllib.request import ProxyHandler, Request, build_opener

import caldav
from icalendar import Calendar
from jsonschema import Draft202012Validator

import app
import phone_calendar as pc

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = json.loads((ROOT/'contracts/examples/phone-calendar-v01.json').read_text())
SCHEMA = json.loads((ROOT/'contracts/schemas/phone-calendar-v0.1.schema.json').read_text())


class PhoneCalendarTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_override = patch.object(app, 'DB', Path(tmp.name)/'tasks.sqlite3')
        db_override.start()
        self.addCleanup(db_override.stop)
        self.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        self.origin = 'http://127.0.0.1:' + str(self.server.server_port)
        env = patch.dict(os.environ, {'NIUMA_ALLOWED_ORIGINS':self.origin, 'NO_PROXY':'127.0.0.1,localhost'})
        env.start()
        self.addCleanup(env.stop)
        app.initialize()
        with app.connection() as db:
            for uid in ('alice','bob'):
                db.execute('INSERT INTO users VALUES(?,?,?,?,?)', (uid, uid+'@example.test', uid,'00'*16,'unused'))
                db.execute('INSERT INTO sessions VALUES(?,?,?)',(hashlib.sha256(uid.encode()).hexdigest(),uid,time.time()+3600))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.tasks = json.loads(json.dumps(EXAMPLE['tasks']))
        self.write_tasks(0)

    def req(self, path, method='GET', data=None, user='alice', headers=None):
        headers = dict(headers or {})
        if path.startswith(pc.BASE) and not path.startswith(pc.FEED) and '?' not in path:
            path += '?owner='+str(user)
        if user:
            headers['Cookie'] = app.runtime_environment.cookie_name()+'='+user
        if isinstance(data, dict):
            headers['Content-Type'] = 'application/json'
            data = json.dumps(data).encode()
        req = Request(self.origin + path, data=data, method=method, headers=headers)
        try: res = build_opener(ProxyHandler({})).open(req,timeout=8)
        except HTTPError as e: res=e
        with res: return res.status, res.read(), res.headers

    def json(self, *args, **kwargs):
        status,data,_ = self.req(*args, **kwargs)
        self.assertLess(status,300,data)
        return json.loads(data)

    def write_tasks(self, version):
        return self.json('/api/data/tasks','PUT',dict(version=version,value=self.tasks))

    def check_schema(self, definition, value):
        Draft202012Validator(dict(SCHEMA, **{'$ref':'#/$defs/'+definition})).validate(value)

    def issue(self, kind, user='alice', **settings):
        body = {'kind':kind, **settings}
        self.check_schema('issue', body)
        key = self.json(pc.BASE,'POST',body,user=user)
        self.check_schema('issued', key)
        return key

    def dav(self, user='alice', **settings):
        key = self.issue('dav', user=user, **settings)
        h = {'Authorization':'Basic '+base64.b64encode((key['username']+':'+key['password']).encode()).decode()}
        return key,h

    def test_subscription_snapshot_and_revocation(self):
        for name in ('state','issued','issue','deletionPolicy'):
            self.check_schema(name,EXAMPLE[name])
        self.assertEqual(self.req(pc.BASE,user=None)[0],401)
        key=self.issue('feed')
        url=key['url'].removeprefix(self.origin)
        status,data,headers=self.req(url,user=None)
        self.assertEqual(status,200)
        self.assertNotIn('仅在本站保留'.encode(),data)
        events=Calendar.from_ical(data).walk('VEVENT')
        self.assertEqual({str(e['SUMMARY']) for e in events},{'实验报告，第一章','交论文'})
        dates={e.decoded('DTSTART') for e in events}
        self.assertEqual(dates,{date(2027,1,18),datetime(2027,1,11,16,15,tzinfo=timezone.utc)})
        state=self.json(pc.BASE)
        self.check_schema('state',state)
        self.assertIsInstance(state['connections'][0]['lastRead'],int)
        self.assertEqual(self.req(url,user=None,headers={'If-None-Match':headers['ETag']})[0],304)
        self.assertEqual(self.req(url,'DELETE',user=None)[0],405)
        self.assertEqual(self.req(pc.BASE+'/export.ics')[1],data)
        self.tasks[1]['status']='completed'
        self.write_tasks(1)
        latest=Calendar.from_ical(self.req(url,user=None)[1]).walk('VEVENT')
        self.assertEqual(len(latest),1)
        self.assertIn(str(latest[0]['UID']),{str(e['UID']) for e in events})
        self.json(pc.BASE+'/revoke','POST',{'id':key['id']},user='bob')
        self.assertEqual(self.req(url,user=None)[0],200)
        self.json(pc.BASE+'/revoke','POST',{'id':key['id']})
        self.assertEqual(self.req(url,user=None)[0],404)

    def test_read_only_pairing_expires_is_single_use_and_rejects_cross_origin(self):
        claim = pc.PAIR + '/claim'
        self.assertEqual(self.req(pc.PAIR,'POST',{})[0],403)
        self.assertEqual(self.req(claim,'POST',{'code':'A'*43},None)[0],403)
        with patch.object(pc,'public_origin',return_value='https://calendar.example.test'):
            def issue():
                payload = self.json(pc.PAIR,'POST',{})
                self.check_schema('pairing',payload)
                return payload['id'],payload['url'].split('#')[1]
            _,expired = issue()
            with app.connection() as db:
                db.execute("UPDATE phone_calendar_keys SET created=created-601 WHERE kind='pair'")
            self.assertEqual(self.req(claim,'POST',{'code':expired},None)[0],404)
            _,replaced = issue()
            identity,code = issue()
            self.assertEqual(self.req(claim,'POST',{'code':replaced},None)[0],404)
            self.assertEqual(self.req(claim,'POST',{'code':'invalid'},None)[0],400)
            self.assertEqual(self.req(claim,'POST',{'code':code},None,{'Origin':'https://elsewhere.example'})[0],403)
            self.assertEqual(self.json(pc.BASE)['connections'],[])
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=2) as pool:
                claims = list(pool.map(lambda _: self.req(claim,'POST',{'code':code},None),range(2)))
            self.assertEqual(sorted(result[0] for result in claims),[201,404])
            receipt = next(json.loads(body) for status,body,_ in claims if status==201)
            self.check_schema('pairingReceipt',receipt)
            path = receipt['url'].removeprefix('https://calendar.example.test')
            self.assertEqual(len(Calendar.from_ical(self.req(path,user=None)[1]).walk('VEVENT')),2)
            connection, = self.json(pc.BASE)['connections']
            self.assertEqual((connection['id'],connection['kind']),(identity,'feed'))
            self.assertEqual(self.req(path,'PUT',data=b'',user=None)[0],405)
            self.json(pc.BASE+'/revoke','POST',{'id':identity})
            self.assertEqual(self.req(path,user=None)[0],404)

    def test_real_caldav_discovery_and_changes(self):
        key,h=self.dav()
        client=caldav.DAVClient(url=key['server'],username=key['username'],password=key['password'])
        self.addCleanup(client.close)
        book,=client.principal().calendars()
        self.assertEqual(book.get_display_name(),pc.NAME)
        events=book.search(event=True,start=datetime(2027,1,10,tzinfo=timezone.utc),end=datetime(2027,1,13,tzinfo=timezone.utc))
        self.assertEqual(len(events),1)
        path=str(events[0].url).removeprefix(self.origin)
        status,data,headers=self.req(path,user=None,headers=h)
        self.assertEqual(status,200)
        cal=Calendar.from_ical(data)
        cal.walk('VEVENT')[0]['DTSTART'].dt=date(2027,1,22)
        put=dict(h,**{'If-Match':headers['ETag'],'Content-Type':'text/calendar'})
        self.assertEqual(self.req(path,'PUT',cal.to_ical(),None,put)[0],204)
        workspace=self.json('/api/workspace')['tasks']
        self.assertEqual(workspace['version'],2)
        self.assertEqual(workspace['value'][0],dict(self.tasks[0],due={'date':'2027-01-22','precision':'date'}))
        data=self.req(path,user=None,headers=h)[1]
        self.assertEqual(Calendar.from_ical(data).walk('VEVENT')[0].decoded('DTSTART'),date(2027,1,22))
        self.assertEqual(self.req(path,'PUT',cal.to_ical(),None,put)[0],412)
        self.assertEqual(self.req(path,'PUT',cal.to_ical(),None,h)[0],428)
        self.assertEqual(self.req(path,'DELETE',user=None,headers=h)[0],405)
        self.assertEqual(self.req(path.replace('.ics','new.ics'),'PUT',cal.to_ical(),None,h)[0],409)
        self.assertEqual(self.req('/api/workspace',user=None,headers=h)[0],401)
        self.tasks=workspace['value']
        self.tasks[0]['due']={'date':'2027-02-03','precision':'datetime','time':'22:15'}
        self.write_tasks(2)
        self.assertEqual(Calendar.from_ical(self.req(path,user=None,headers=h)[1]).walk('VEVENT')[0].decoded('DTSTART'),
                         datetime(2027,2,3,14,15,tzinfo=timezone.utc))
        self.assertEqual(self.req(key['profile'])[0],403)
        self.assertEqual(self.req(key['profile'],user='bob')[0],409)
        self.json(pc.BASE+'/revoke','POST',{'id':key['id']})
        self.assertEqual(self.req(path,user=None,headers=h)[0],401)

    def test_calendar_exports_instants_all_day_and_explicit_intervals(self):
        base = EXAMPLE['tasks'][1]
        interval = dict(start='2026-12-01T23:00:00+08:00',end='2026-12-02T01:00:00+08:00',
                        precision='datetime',timezone='Asia/Shanghai')
        self.tasks = [dict(base,id='instant',title='Precise deadline',
                           due=dict(date='2026-12-01',time='23:59',precision='datetime')),
                      dict(base,id='day',title='Day only',due=dict(date='2026-12-01',precision='date')),
                      dict(base,id='span',title='Explicit interval',sourceTimeRange=interval,
                           due=dict(date='2026-12-01',time='23:00',precision='datetime'))]
        self.write_tasks(1)
        feed = self.issue('feed')['url'].removeprefix(self.origin)

        def exported(path, user=None):
            status, body, headers = self.req(path,user=user)
            self.assertEqual(status,200)
            return {str(event['SUMMARY']):event for event in Calendar.from_ical(body).walk('VEVENT')}, headers

        events, _ = exported(feed)
        self.assertEqual(exported(pc.BASE+'/export.ics', 'alice')[0], events)
        point = events['Precise deadline']
        start, end = point.decoded('DTSTART').astimezone(pc.BEIJING), point.decoded('DTEND').astimezone(pc.BEIJING)
        self.assertEqual((start.isoformat(timespec='minutes'),end.isoformat(timespec='minutes')),
                         ('2026-12-01T23:59+08:00','2026-12-01T23:59+08:00'))
        self.assertGreater(end,start)
        day = events['Day only']
        self.assertEqual((day.decoded('DTSTART'),day.decoded('DTEND')), (date(2026,12,1),date(2026,12,2)))
        span = events['Explicit interval']
        self.assertEqual(tuple(span.decoded(field).astimezone(pc.BEIJING).isoformat() for field in ('DTSTART','DTEND')),
                         (interval['start'],interval['end']))

        _,auth = self.dav()
        path = pc.principal_path('alice') + 'assignments/' + str(span['UID']).removesuffix('@tasks.niuma') + '.ics'
        status, body, headers = self.req(path,user=None,headers=auth)
        self.assertEqual(status,200)
        dav_event = Calendar.from_ical(body).walk('VEVENT')[0]
        self.assertEqual(dav_event,span)
        moved = Calendar.from_ical(body)
        shifted = moved.walk('VEVENT')[0]
        shifted['DTSTART'].dt = datetime(2026,12,3,13,tzinfo=timezone.utc)
        shifted['DTEND'].dt = datetime(2026,12,3,15,tzinfo=timezone.utc)
        self.assertEqual(self.req(path,'PUT',moved.to_ical(),None,{**auth,'If-Match':headers['ETag']})[0],204)
        saved = next(t for t in self.json('/api/workspace')['tasks']['value'] if t['id']=='span')
        self.assertEqual(saved['sourceTimeRange'],interval)
        self.assertEqual(saved['due'],dict(date='2026-12-03',time='21:00',precision='datetime'))
        updated = exported(feed)[0]['Explicit interval']
        self.assertEqual(tuple(updated.decoded(field).astimezone(pc.BEIJING).isoformat() for field in ('DTSTART','DTEND')),
                         ('2026-12-03T21:00:00+08:00','2026-12-03T23:00:00+08:00'))

    def test_existing_calendar_refreshes_event_and_feed_versions_after_time_upgrade(self):
        _, auth = self.dav()
        book = pc.principal_path('alice') + 'assignments/'
        _, root, _ = self.req(book,'PROPFIND',user=None,headers=dict(auth,Depth='1'))
        href = next(el.text for el in ET.fromstring(root).iter('{DAV:}href') if el.text.endswith('.ics'))
        _, old_event, old_event_headers = self.req(href,user=None,headers=auth)
        feed = self.issue('feed')['url'].removeprefix(self.origin)
        _, _, old_feed_headers = self.req(feed,user=None)
        with app.connection() as db:
            db.execute('ALTER TABLE phone_calendar_events DROP COLUMN ends_at')
            pc.initialize(db)
        status, new_event, new_event_headers = self.req(href,user=None,headers=auth)
        self.assertEqual(status,200)
        self.assertEqual(Calendar.from_ical(old_event).walk('VEVENT')[0]['UID'],
                         Calendar.from_ical(new_event).walk('VEVENT')[0]['UID'])
        old_etag = old_event_headers['ETag'].replace('-v2"','"')
        self.assertNotEqual(new_event_headers['ETag'],old_etag)
        status, _, new_feed_headers = self.req(feed,user=None,headers={'If-None-Match':old_feed_headers['ETag']})
        self.assertEqual(status,200)
        self.assertNotEqual(new_feed_headers['ETag'],old_feed_headers['ETag'])

    def test_date_range_prefilter_preserves_client_zone_and_timed_boundaries(self):
        _, auth = self.dav()
        book = pc.principal_path('alice') + 'assignments/'
        example = EXAMPLE['tasks'][1]
        dates = {
            'previous all-day': {'date':'2027-05-14','precision':'date'},
            'client all-day': {'date':'2027-05-15','precision':'date'},
            'exactly starts': {'date':'2027-05-15','precision':'datetime','time':'20:00'},
            'exactly ends': {'date':'2027-05-15','precision':'datetime','time':'20:30'},
            'next Beijing day': {'date':'2027-05-16','precision':'datetime','time':'00:00'},
            'outside range': {'date':'2027-06-01','precision':'date'},
        }
        self.tasks = [dict(example, id=str(i), title=title, due=due) for i,(title,due) in enumerate(dates.items())]
        self.tasks.append(dict(example,id='long',title='long all-day span',due=dict(date='2027-05-01',precision='date'),
                               sourceTimeRange=dict(start='2027-05-01',end='2027-05-20',precision='date',timezone='Asia/Shanghai')))
        self.write_tasks(1)
        client_zone = ('BEGIN:VTIMEZONE\r\nTZID:Offset Calendar\r\nBEGIN:STANDARD\r\n'
                       'DTSTART:19700101T000000\r\nTZOFFSETFROM:-1200\r\nTZOFFSETTO:-1200\r\n'
                       'END:STANDARD\r\nEND:VTIMEZONE')

        def results(start, end):
            report = (f'<C:calendar-query xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:D="DAV:">'
                      f'<D:prop><C:calendar-data/></D:prop><C:filter><C:comp-filter name="VCALENDAR">'
                      f'<C:comp-filter name="VEVENT"><C:time-range start="{start}" end="{end}"/>'
                      f'</C:comp-filter></C:comp-filter></C:filter><C:timezone>'
                      f'BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{client_zone}\r\nEND:VCALENDAR'
                      f'</C:timezone></C:calendar-query>').encode()
            with patch.object(pc,'calendar',wraps=pc.calendar) as encoded:
                status, body, _ = self.req(book,'REPORT',report,user=None,
                                           headers=dict(auth,Depth='1',**{'Content-Type':'application/xml'}))
            self.assertEqual(status,207)
            self.assertLess(encoded.call_count,len(self.tasks))
            data = ET.fromstring(body).iter('{urn:ietf:params:xml:ns:caldav}calendar-data')
            return {str(Calendar.from_ical(node.text).walk('VEVENT')[0]['SUMMARY']) for node in data}

        self.assertEqual(results('20270515T120000Z','20270515T123000Z'), {'client all-day','exactly starts','long all-day span'})
        self.assertEqual(results('20270515T155900Z','20270515T160100Z'), {'client all-day','next Beijing day','long all-day span'})

    def test_multiget_and_sync_scope(self):
        _,h=self.dav()
        book=pc.principal_path('alice')+'assignments/'
        def sync(token='', limit=None):
            requested = f'<D:limit><D:nresults>{limit}</D:nresults></D:limit>' if limit else ''
            data=f'<D:sync-collection xmlns:D="DAV:"><D:sync-token>{token}</D:sync-token><D:sync-level>1</D:sync-level>{requested}<D:prop><D:getetag/></D:prop></D:sync-collection>'.encode()
            status,body,_=self.req(book,'REPORT',data,None,dict(h,**{'Content-Type':'application/xml','Depth':'1'}))
            self.assertEqual(status,207,body)
            return ET.fromstring(body)
        initial=sync()
        hrefs=[item.text for item in initial.findall('{DAV:}response/{DAV:}href')]
        self.assertEqual(len(hrefs),2)
        self.assertEqual(len(sync(limit=100).findall('{DAV:}response')),2)
        page1=sync(limit=1)
        self.assertEqual(page1.findtext('{DAV:}response/{DAV:}status'),'HTTP/1.1 507 Insufficient Storage')
        page2=sync(page1.findtext('{DAV:}sync-token'),limit=1)
        first=page1.findall('{DAV:}response/{DAV:}href')[0].text
        second=page2.findtext('{DAV:}response/{DAV:}href')
        self.assertEqual({first,second},set(hrefs))
        token=initial.find('{DAV:}sync-token').text
        self.assertEqual(len(sync(token,100).findall('{DAV:}response')),0)
        self.assertEqual(len(sync(token).findall('{DAV:}response')),0)
        self.tasks.clear()
        self.write_tasks(1)
        changes=sync(token)
        self.assertEqual(len(changes.findall('{DAV:}response')),2)
        self.assertTrue(all('404' in e.text for e in changes.findall('{DAV:}response/{DAV:}status')))
        self.assertEqual(self.req(book,'PROPFIND',user=None)[0],401)
        self.assertEqual(self.req(pc.principal_path('bob'),'PROPFIND',user=None,headers=h)[0],404)

    def test_opt_in_deletion_moves_only_the_current_assignment_to_trash(self):
        keep, safe = self.dav()
        opted, opt_in = self.dav(syncDeletions=True)
        _, unrelated = self.dav(user='bob', syncDeletions=True)
        self.assertIs(keep['syncDeletions'], False)
        self.assertIs(opted['syncDeletions'], True)
        policy = pc.BASE + '/deletion-policy'
        self.assertEqual(self.req(policy, 'POST', {'id':opted['id'], 'syncDeletions':False, 'expectedPolicyVersion':0}, user='bob')[0],404)
        feed = self.issue('feed')
        self.assertEqual(self.req(policy, 'POST', {'id':feed['id'], 'syncDeletions':True, 'expectedPolicyVersion':0})[0],404)
        self.assertEqual(self.req(policy, 'POST', {'id':keep['id'], 'syncDeletions':'true', 'expectedPolicyVersion':0})[0],400)
        self.assertEqual(self.req(pc.BASE, 'POST', {'kind':'feed', 'syncDeletions':True})[0],400)
        book = pc.principal_path('alice') + 'assignments/'
        _, xml, _ = self.req(book, 'PROPFIND', user=None, headers=dict(safe, Depth='1'))
        href = next(el.text for el in ET.fromstring(xml).iter('{DAV:}href') if el.text.endswith('.ics'))
        _, original, headers = self.req(href, user=None, headers=safe)
        exported = Calendar.from_ical(original).walk('VEVENT')[0]
        task = next(t for t in self.tasks if t['title'] == str(exported['SUMMARY']))
        etag = headers['ETag']

        def delete(auth, match=None, path=href):
            headers = dict(auth, **({'If-Match':match} if match is not None else {}))
            return self.req(path, 'DELETE', user=None, headers=headers)[0]

        self.assertEqual(delete(safe, etag),405)
        self.assertEqual(delete(opt_in, etag, book),405)
        self.assertEqual(delete(opt_in),428)
        self.assertEqual(delete(opt_in, '"stale"'),412)
        self.assertEqual(delete(unrelated, etag),404)
        self.assertEqual(self.json('/api/workspace')['tasks']['version'],1)
        self.assertIs(self.json(policy, 'POST', {'id':opted['id'], 'syncDeletions':False, 'expectedPolicyVersion':0})['syncDeletions'], False)
        self.assertEqual(delete(opt_in, etag),405)
        outdated = {'id':opted['id'], 'syncDeletions':True, 'expectedPolicyVersion':0}
        self.assertEqual(self.req(policy, 'POST', outdated)[0],409)
        self.assertEqual(delete(opt_in, etag),405)
        enable = {'id':keep['id'], 'syncDeletions':True, 'expectedPolicyVersion':0}
        enabled = self.json(policy, 'POST', enable)
        self.assertIs(enabled['syncDeletions'], True)
        self.assertEqual(enabled['deletionPolicyVersion'],1)
        self.assertEqual(self.json(policy, 'POST', enable), enabled)
        disabled = self.json(policy, 'POST', dict(enable, syncDeletions=False, expectedPolicyVersion=1))
        self.assertEqual(disabled['deletionPolicyVersion'],2)
        self.assertEqual(self.req(policy, 'POST', enable)[0],409)
        self.assertEqual(delete(safe, etag),405)
        self.assertEqual(self.json(policy, 'POST', dict(enable, expectedPolicyVersion=2))['deletionPolicyVersion'],3)
        self.assertEqual(delete(safe, etag),204)
        self.assertEqual(delete(safe, etag),404)
        gone = self.json('/api/workspace')['tasks']
        self.assertEqual(gone['version'],2)
        trashed = next(t for t in gone['value'] if t['id'] == task['id'])
        self.assertEqual(trashed['status'],'cancelled')
        self.assertEqual(trashed['recycleBin']['status'],task['status'])
        self.assertEqual({**trashed, 'status':trashed['recycleBin']['status'], 'recycleBin':None},
                         dict(task, recycleBin=None))
        self.assertEqual(self.req(href, user=None, headers=safe)[0],404)
        snapshot = self.req(feed['url'].removeprefix(self.origin), user=None)[1]
        self.assertNotIn(str(exported['UID']), {str(event['UID']) for event in Calendar.from_ical(snapshot).walk('VEVENT')})
        self.write_tasks(2)
        self.assertEqual(self.req(href, user=None, headers=safe)[0],200)
        self.assertEqual(delete(safe, etag),412)
        self.assertEqual(self.json('/api/workspace')['tasks']['version'],3)
        _, _, current = self.req(href, user=None, headers=safe)
        from_web = [{**item, 'status':'cancelled', 'recycleBin':trashed['recycleBin']}
                    if item['id'] == task['id'] else item for item in self.tasks]
        self.json('/api/data/tasks', 'PUT', {'version':3, 'value':from_web})
        self.write_tasks(4)
        self.assertEqual(delete(safe, current['ETag']),412)
        self.assertEqual(self.json('/api/workspace')['tasks']['version'],5)
        self.assertEqual(self.req(href, user=None, headers=safe)[0],200)

    def test_expected_account_transport_and_owner_lifetime(self):
        self.assertEqual(self.req(pc.BASE+'?owner=alice','POST',{'kind':'dav'},'bob')[0],409)
        self.assertEqual(self.json(pc.BASE,user='bob')['connections'],[])
        key,h=self.dav()
        feed=self.issue('feed')['url'].removeprefix(self.origin)
        with app.connection() as db:
            db.execute('DELETE FROM users WHERE id=?', ('alice',))
        self.assertEqual(self.req(feed,user=None)[0],404)
        self.assertEqual(self.req(key['server'].removeprefix(self.origin),'PROPFIND',user=None,headers=h)[0],401)
        host='calendar.example.test'
        req=SimpleNamespace(connection=None,client_address=('127.0.0.1',1234),headers={'Host':host})
        origins=['https://'+host,'http://localhost']
        with patch.dict(os.environ,{'NIUMA_TRUST_PROXY_CLIENT_IP':'1'}):
            req.headers.update({'X-Niuma-Calendar-Scheme':'http','X-Niuma-Client-IP':'192.0.2.1'})
            self.assertIsNone(pc.public_origin(req,origins))
            req.headers['X-Niuma-Calendar-Scheme']='https'
            self.assertEqual(pc.public_origin(req,origins),origins[0])
            req.headers.update({'Host':'localhost','X-Niuma-Calendar-Scheme':'http'})
            self.assertIsNone(pc.public_origin(req,origins))

    def test_embedded_timezone_is_scoped_to_each_client_request(self):
        from icalendar import Event
        from icalendar.timezone import tzp
        _,h=self.dav()
        book=pc.principal_path('alice')+'assignments/'
        _,xml,_=self.req(book,'PROPFIND',user=None,headers=dict(h,Depth='1'))
        path=next(el.text for el in ET.fromstring(xml).iter('{DAV:}href') if el.text.endswith('.ics'))
        zone='Local Client Calendar'
        for offset,expected in [('+0800','12:00'),('-0700','03:00')]:
            _,body,headers=self.req(path,user=None,headers=h)
            original=Calendar.from_ical(body).walk('VEVENT')[0]
            item=Event()
            for prop in ('SUMMARY','UID','DTSTAMP'):
                item[prop]=original[prop]
            fragment=item.to_ical().replace(b'END:VEVENT',f'DTSTART;TZID="{zone}":20270601T120000\r\nEND:VEVENT'.encode())
            definition=f'BEGIN:VTIMEZONE\r\nTZID:{zone}\r\nBEGIN:STANDARD\r\nDTSTART:19700101T000000\r\nTZOFFSETFROM:{offset}\r\nTZOFFSETTO:{offset}\r\nEND:STANDARD\r\nEND:VTIMEZONE\r\n'.encode()
            doc=b'BEGIN:VCALENDAR\r\nVERSION:2.0\r\n'+fragment+definition+b'END:VCALENDAR\r\n'
            status,data,_=self.req(path,'PUT',doc,None,dict(h,**{'If-Match':headers['ETag'],'Content-Type':'text/calendar'}))
            self.assertEqual(status,204,data)
            date_in_book=Calendar.from_ical(self.req(path,user=None,headers=h)[1]).walk('VEVENT')[0].decoded('DTSTART')
            local=date_in_book.astimezone(pc.BEIJING)
            self.assertEqual(local.strftime('%H:%M'),expected)
            self.assertEqual(local.day,1 if offset=='+0800' else 2)
            self.assertIsNone(tzp.timezone(zone))

    def test_device_creates_edits_and_restores_its_own_href_and_uid(self):
        _, auth = self.dav(syncDeletions=True)
        book = pc.principal_path('alice') + 'assignments/'
        href = book + quote('设备 作业@1.ics')
        headers = dict(auth, **{'Content-Type': 'text/calendar', 'If-None-Match': '*'})
        def upload(title, finish):
            lines = ['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//Phone//EN','BEGIN:VEVENT','UID:class@phone.test',
                     'DTSTAMP:20270101T000000Z','SUMMARY:'+title,'DTSTART:20270122T010000Z','DTEND:'+finish,
                     'END:VEVENT','END:VCALENDAR','']
            return '\r\n'.join(lines).encode()
        first = upload('手机建的作业','20270122T023000Z')
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.req(href, 'PUT', first, None, headers)[0], range(2)))
        self.assertEqual(sorted(results), [201,412])
        self.assertEqual(self.req(book+'another.ics','PUT',first,None,headers)[0],409)
        _, props, _ = self.req(href,'PROPFIND',user=None,headers=dict(auth,Depth='0'))
        linked = ET.fromstring(props).find('.//{DAV:}href').text
        self.assertEqual(unquote(linked), unquote(href))
        status, body, meta = self.req(linked,user=None,headers=auth)
        self.assertEqual(status,200)
        event = Calendar.from_ical(body).walk('VEVENT')[0]
        self.assertEqual(str(event['UID']),'class@phone.test')
        self.assertEqual(event.decoded('DTEND'), datetime(2027,1,22,2,30,tzinfo=timezone.utc))
        put = dict(auth, **{'If-Match':meta['ETag']})
        edit = upload('延长的实验','20270122T033000Z')
        self.assertEqual(self.req(href,'PUT',edit,None,put)[0],204)
        self.assertEqual(self.req(href,'PUT',first,None,put)[0],412)
        stored = self.json('/api/workspace')['tasks']
        new, = (t for t in stored['value'] if t['title']=='延长的实验')
        self.assertEqual(new['due'],dict(date='2027-01-22',time='09:00',precision='datetime'))
        self.assertEqual(new['sourceTimeRange']['end'],'2027-01-22T11:30:00+08:00')
        self.assertTrue(self.json(pc.BASE)['connections'][0]['lastWrite'])
        new['status'] = 'completed'
        self.tasks = stored['value']
        self.write_tasks(stored['version'])
        self.assertEqual(self.req(href,user=None,headers=auth)[0],404)
        self.assertEqual(self.req(href,'PUT',first,None,headers)[0],409)
        new['status'] = 'not_started'
        self.write_tasks(stored['version']+1)
        restored = Calendar.from_ical(self.req(href,user=None,headers=auth)[1]).walk('VEVENT')[0]
        self.assertEqual(restored['UID'],event['UID'])
        self.assertEqual(restored.decoded('DTEND'),datetime(2027,1,22,3,30,tzinfo=timezone.utc))
        _, other = self.dav(user='bob')
        self.assertEqual(self.req(href,'PUT',edit,None,other)[0],403)

    def test_probe_and_private_task_changes_do_not_download_the_feed(self):
        key = self.issue('feed')
        path = key['url'].removeprefix(self.origin)
        with patch.object(pc,'event',side_effect=AssertionError('unneeded calendar serialization')):
            status, body, meta = self.req(path,'HEAD',user=None)
        self.assertEqual((status,body),(200,b''))
        self.assertIsNone(meta.get('Content-Length'))
        key, = self.json(pc.BASE)['connections']
        self.assertTrue(key['lastContact'])
        self.assertIsNone(key['lastRead'])
        _, data, _ = self.req(path+'?refresh=1',user=None)
        self.tasks[1]['description'] = '新的私有备注'
        self.write_tasks(1)
        weak = 'W/'+meta['ETag']
        with patch.object(pc,'event',side_effect=AssertionError('unneeded calendar serialization')):
            self.assertEqual(self.req(path,user=None,headers={'If-None-Match':weak})[0],304)
        self.assertEqual(self.req(path,user=None)[1],data)
        self.assertTrue(self.json(pc.BASE)['connections'][0]['lastRead'])
        _, guard = self.dav()
        event = Calendar.from_ical(data).walk('VEVENT')[0]
        href = pc.principal_path('alice')+'assignments/'+str(event['UID']).removesuffix('@tasks.niuma')+'.ics'
        _, old_event, old_headers = self.req(href,user=None,headers=guard)
        with app.connection() as db:
            db.execute('DROP INDEX phone_calendar_content_version')
            db.execute('ALTER TABLE phone_calendar_events DROP COLUMN content_revision')
            pc.initialize(db)
        self.assertEqual(self.req(path,user=None,headers={'If-None-Match':weak})[0],304)
        self.assertEqual(self.req(href,user=None,headers=guard)[1],old_event)
        self.tasks[0]['description'] = '另一条备注'
        self.write_tasks(2)
        self.tasks[1]['description'] = '又改一次备注'
        self.write_tasks(3)
        self.assertEqual(self.req(path,user=None,headers={'If-None-Match':weak})[0],304)
        self.assertEqual(self.req(path,user=None)[1],data)
        _, same_event, new_headers = self.req(href,user=None,headers=guard)
        self.assertEqual(same_event,old_event)
        self.assertNotEqual(new_headers['ETag'],old_headers['ETag'])
        self.assertEqual(self.req(href,'PUT',old_event,None,{**guard,'If-Match':old_headers['ETag']})[0],412)
        self.tasks[1]['title'] = '网站改名'
        self.write_tasks(4)
        self.assertEqual(self.req(path,user=None,headers={'If-None-Match':weak})[0],200)
        dav, auth = self.dav()
        book = pc.principal_path('alice')+'assignments/'
        self.req(book,'PROPFIND',user=None,headers=dict(auth,Depth='0'))
        record = next(k for k in self.json(pc.BASE)['connections'] if k['id']==dav['id'])
        self.assertTrue(record['lastContact'])
        self.assertIsNone(record['lastRead'])
        query = ('<C:calendar-multiget xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
                 '<D:prop><C:calendar-data/></D:prop><D:href>'+book+'missing.ics</D:href></C:calendar-multiget>').encode()
        self.assertEqual(self.req(book,'REPORT',query,None,{**auth,'Content-Type':'application/xml','Depth':'1'})[0],207)
        self.assertIsNone(next(k for k in self.json(pc.BASE)['connections'] if k['id']==dav['id'])['lastRead'])
        props = b'<D:propfind xmlns:D="DAV:"><D:prop><D:current-user-privilege-set/></D:prop></D:propfind>'
        status, response, _ = self.req(book,'PROPFIND',props,None,{**auth,'Depth':'0','Content-Type':'application/xml'})
        self.assertEqual(status,207)
        self.assertIsNotNone(ET.fromstring(response).find('.//{DAV:}bind'))
        self.assertIsNone(ET.fromstring(response).find('.//{DAV:}unbind'))
        with patch.object(pc,'public_origin',return_value='https://calendar.example.test'):
            before = self.req(path+'?profile=1',user=None)
            import plistlib
            config, = plistlib.loads(before[1])['PayloadContent']
            self.assertTrue(config['SubCalAccountUseSSL'])
            self.assertEqual(config['SubCalAccountHostName'],'https://calendar.example.test'+path)
            self.assertEqual(config['PayloadType'],'com.apple.subscribedcalendar.account')
        self.assertEqual(self.req(path+'?download=1',user=None)[2].get_filename(),'assignments.ics')
        self.json(pc.BASE+'/revoke','POST',{'id':key['id']})
        self.assertEqual(self.req(path+'?profile=1',user=None)[0],404)

    def test_strong_version_and_concurrent_updates(self):
        _,h=self.dav()
        book=pc.principal_path('alice')+'assignments/'
        _,xml,_=self.req(book,'PROPFIND',user=None,headers=dict(h,Depth='1'))
        path=next(el.text for el in ET.fromstring(xml).iter('{DAV:}href') if el.text.endswith('.ics'))
        _,body,headers=self.req(path,user=None,headers=h)
        cal=Calendar.from_ical(body)
        def save(day, match):
            obj=Calendar.from_ical(cal.to_ical())
            obj.walk('VEVENT')[0]['DTSTART'].dt=date(2027,2,day)
            return self.req(path,'PUT',obj.to_ical(),None,dict(h,**{'Content-Type':'text/calendar','If-Match':match}))[0]
        self.assertEqual(save(14,' "old", * '),428)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda day: save(day,headers['ETag']),[15,16]))
        self.assertEqual(sorted(results),[204,412])
        self.assertEqual(self.json('/api/workspace')['tasks']['version'],2)

if __name__ == '__main__':
    unittest.main()
