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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import quote, unquote
from urllib.request import ProxyHandler, Request, build_opener

import caldav
from icalendar import Calendar, Event, Todo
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

    def sync_report(self, book, auth, token='', limit=None):
        limit_xml = f'<D:limit><D:nresults>{limit}</D:nresults></D:limit>' if limit else ''
        report = (f'<D:sync-collection xmlns:D="DAV:"><D:sync-token>{token}</D:sync-token>'
                  f'<D:sync-level>1</D:sync-level>{limit_xml}<D:prop><D:getetag/></D:prop></D:sync-collection>')
        status, body, _ = self.req(book,'REPORT',report.encode(),None,{**auth,'Content-Type':'application/xml','Depth':'1'})
        self.assertEqual(status,207,body)
        return ET.fromstring(body)

    def set_scope(self, key, **changes):
        body = dict(id=key['id'], expectedScopeVersion=key['scopeVersion'], includeStudyPlans=key['includeStudyPlans'],
                    includeActivities=key['includeActivities'])
        body.update(changes)
        self.check_schema('scopeUpdate', body)
        result = self.json(pc.BASE+'/scope', 'POST', body)
        self.check_schema('publicConnection', result)
        return result

    def test_study_blocks_are_opt_in_per_credential_and_read_only_in_dav(self):
        self.tasks[0]['plans'] = EXAMPLE['studyPlans']
        self.tasks[3]['plans'] = EXAMPLE['studyPlans']  # completed
        self.tasks[-1]['plans'] = EXAMPLE['studyPlans']  # notice
        self.write_tasks(1)
        key, auth = self.dav(syncDeletions=True)
        _, other = self.dav()
        self.assertFalse(key['includeStudyPlans'])
        self.assertFalse(key['includeActivities'])
        book = pc.principal_path('alice')+'assignments/'
        todo = pc.principal_path('alice')+'todos/'
        initial = self.sync_report(book, auth)
        token = initial.findtext('{DAV:}sync-token')
        self.assertEqual(len(initial.findall('{DAV:}response')), 3)
        key = self.set_scope(key, includeStudyPlans=True)
        self.assertEqual(key['scopeVersion'], 1)
        self.assertTrue(next(row for row in self.json(pc.BASE)['connections'] if row['id']==key['id'])['includeStudyPlans'])
        self.assertFalse(self.sync_report(book, other, token).findall('{DAV:}response'))
        self.assertFalse(self.sync_report(todo, auth).findall('{DAV:}response'))
        pages = []
        for _ in range(2):
            report = self.sync_report(book, auth, token, 1)
            token = report.findtext('{DAV:}sync-token')
            pages.append(report.findtext('{DAV:}response/{DAV:}href'))
        self.assertEqual(len(set(pages)), 2)
        self.assertFalse(self.sync_report(book, auth, token).findall('{DAV:}response'))
        for path in pages:
            self.assertEqual(self.req(path, user=None, headers=other)[0], 404)
            self.assertEqual(self.req(path, user=None, headers=auth)[0], 200)
        prop = (f'<C:calendar-multiget xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
                f'<D:prop><C:calendar-data/></D:prop><D:href>{pages[0]}</D:href></C:calendar-multiget>').encode()
        status, hidden, _ = self.req(book,'REPORT',prop,None,{**other,'Content-Type':'application/xml'})
        self.assertEqual(status,207)
        self.assertNotIn(b'BEGIN:VEVENT', hidden)
        self.assertIn(b'404',hidden)
        for path in pages:
            _, raw, meta = self.req(path, user=None, headers=auth)
            self.assertNotIn(b'private',raw)
            item, = Calendar.from_ical(raw).walk('VEVENT')
            self.assertIn(str(item['SUMMARY']), {'学习 · 实验初稿','学习 · 实验复核'})
            if str(item['SUMMARY']) == '学习 · 实验初稿':
                self.assertEqual(item.decoded('DTSTART'),datetime(2027,1,8,15,45,tzinfo=timezone.utc))
                self.assertEqual(item.decoded('DTEND'),datetime(2027,1,8,16,15,tzinfo=timezone.utc))
            self.assertNotIn('PUT', self.req(path,'OPTIONS',user=None,headers=auth)[2]['Allow'])
            props = b'<D:propfind xmlns:D="DAV:"><D:prop><D:current-user-privilege-set/></D:prop></D:propfind>'
            _, response, _ = self.req(path,'PROPFIND',props,None,{**auth,'Depth':'0','Content-Type':'application/xml'})
            self.assertIsNone(ET.fromstring(response).find('.//{DAV:}write-content'))
            match = {**auth,'If-Match':meta['ETag']}
            self.assertEqual(self.req(path,'PUT',raw,None,match)[0],405)
            self.assertEqual(self.req(path,'DELETE',user=None,headers=match)[0],405)
        state = self.json(pc.BASE)
        self.check_schema('state',state)
        self.assertEqual(next(k for k in state['connections'] if k['id']==key['id'])['writeProblem']['reason'], 'readOnlyStudy')
        key = self.set_scope(key, includeStudyPlans=False)
        delta = self.sync_report(book, auth, token)
        self.assertCountEqual([el.text for el in delta.findall('{DAV:}response/{DAV:}href')], pages)
        self.assertTrue(all('404' in el.text for el in delta.findall('{DAV:}response/{DAV:}status')))
        self.assertEqual(self.req(pages[0], user=None,headers=auth)[0],404)
        self.assertFalse(self.sync_report(book,auth,delta.findtext('{DAV:}sync-token')).findall('{DAV:}response'))
        self.assertEqual(self.json('/api/workspace')['tasks'],dict(version=2, value=self.tasks))
        self.assertEqual(self.json(pc.BASE+'/changes')['version'],0)

    def test_feed_export_scope_and_stable_plan_identity_across_replanning(self):
        plans = self.tasks[0]['plans'] = [dict(p) for p in EXAMPLE['studyPlans']]
        plans.extend([None, {}, dict(id='bad',startAt='2027-01-01T11:00:00'),
                      dict(plans[0],id='reverse',endAt=plans[0]['startAt']),
                      dict(plans[1],id='duplicate'),dict(plans[0],id='duplicate')])
        self.write_tasks(1)
        basic, full = self.issue('feed'), self.issue('feed', includeStudyPlans=True)
        default = basic['url'].removeprefix(self.origin)
        url = full['url'].removeprefix(self.origin)
        _, original, meta = self.req(default,user=None)
        self.assertEqual(original,self.req(pc.BASE+'/export.ics')[1])
        _, expanded, tags = self.req(url,user=None)
        snapshot = pc.BASE+'/export.ics?owner=alice&includeStudyPlans=1'
        self.assertEqual(expanded,self.req(snapshot)[1])
        self.assertEqual(self.req(snapshot)[2]['X-Niuma-Skipped-Study-Plans'], '6')
        self.assertEqual(self.json(pc.BASE)['skippedStudyPlans'], 6)
        self.assertEqual(original,self.req(default+'?includeStudyPlans=1',user=None)[1])
        self.assertEqual(expanded,self.req(url+'?download=1',user=None)[1])
        self.assertNotIn(b'private',expanded)
        def studies(raw):
            return {str(e['SUMMARY']):e for e in Calendar.from_ical(raw).walk('VEVENT') if str(e['SUMMARY']).startswith('学习 · ')}
        self.assertFalse(studies(original))
        old = studies(expanded)
        self.assertEqual(set(old),{'学习 · 实验初稿','学习 · 实验复核'})
        plans[0].update(title='改期',startAt='2027-01-09T00:05:00+08:00')
        del plans[1]
        self.write_tasks(2)
        self.assertEqual(self.req(default,user=None,headers={'If-None-Match':meta['ETag']})[0],304)
        status, latest, new = self.req(url,user=None,headers={'If-None-Match':tags['ETag']})
        self.assertEqual(status,200)
        item, = studies(latest).values()
        self.assertEqual(item['UID'],old['学习 · 实验初稿']['UID'])
        self.assertEqual(item.decoded('DTSTART'),datetime(2027,1,8,16,5,tzinfo=timezone.utc))
        self.set_scope(full,includeStudyPlans=False)
        self.assertEqual(self.json(pc.BASE)['skippedStudyPlans'],0)
        status, reduced, _ = self.req(url,user=None,headers={'If-None-Match':new['ETag']})
        self.assertEqual((status,reduced),(200,original))
        with patch.object(pc,'public_origin',return_value='https://calendar.example.test'):
            pair = self.json(pc.PAIR,'POST',EXAMPLE['pairRequest'])
            claim = self.json(pc.PAIR+'/claim','POST',dict(code=pair['url'].split('#')[1]), user=None)
            self.assertEqual(self.req(claim['url'].removeprefix('https://calendar.example.test'),user=None)[1],latest)

    def test_scope_validation_account_isolation_and_activity_overlap(self):
        self.tasks = [dict(self.tasks[-1],due=dict(date='2027-01-10',time='00:00',precision='datetime'),
                           publicEvent={'start_time':'2027-01-10T00:00:00+08:00'}),
                      dict(self.tasks[-1],id='undated',due=None)]
        self.write_tasks(1)
        path = pc.BASE+'/scope'
        key, auth = self.dav()
        body = dict(EXAMPLE['scopeUpdate'],id=key['id'])
        self.assertEqual(self.req(path,'POST',body,user='bob')[0],404)
        self.assertEqual(self.req(path+'?owner=alice','POST',body,user='bob')[0],409)
        for bad in (dict(includeStudyPlans=1),dict(includeActivities='false'),dict(expectedScopeVersion=True),dict(extra=False)):
            self.assertEqual(self.req(path,'POST',dict(body,**bad))[0],400)
        self.assertEqual(self.req(pc.BASE,'POST',dict(kind='feed',includeStudyPlans='false'))[0],400)
        self.assertEqual(self.req(pc.BASE+'/export.ics?owner=alice&includeStudyPlans=1&includeStudyPlans=0')[0],400)
        primary = pc.assignment_name('alice','notice') + '.ics'
        book = pc.principal_path('alice')+'assignments/'
        initial = self.sync_report(book,auth)
        self.assertEqual([el.text for el in initial.findall('{DAV:}response/{DAV:}href')],[book+primary])
        key = self.set_scope(key,includeActivities=True)
        self.assertEqual(self.req(path,'POST',body)[0],409)
        self.assertEqual(self.req(book+primary,user=None,headers=auth)[0],404)
        delta = self.sync_report(book,auth,initial.findtext('{DAV:}sync-token'))
        self.assertEqual(len(delta.findall('{DAV:}response')),3)
        self.assertEqual(len(self.sync_report(book,auth).findall('{DAV:}response')),2)
        self.set_scope(key,includeActivities=False)
        self.assertEqual(self.req(book+primary,user=None,headers=auth)[0],200)
        self.assertEqual(len(self.sync_report(book,auth).findall('{DAV:}response')),1)

    def test_legacy_keys_keep_activities_without_inheriting_study_access(self):
        self.tasks[0]['plans'] = EXAMPLE['studyPlans']
        self.tasks[-1]['due'] = None
        self.write_tasks(1)
        key, auth = self.dav(includeActivities=True)
        book = pc.principal_path('alice')+'assignments/'
        token = self.sync_report(book,auth).findtext('{DAV:}sync-token')
        feed = self.issue('feed',includeActivities=True)['url'].removeprefix(self.origin)
        _, original, _ = self.req(feed,user=None)
        with app.connection() as db:
            # Recreate the pre-scope tables in this disposable database.
            db.execute("DELETE FROM phone_calendar_events WHERE role='study'")
            for field in ('include_activities','include_study_plans','scope_version','study_revision','activities_revision'):
                db.execute('ALTER TABLE phone_calendar_keys DROP COLUMN '+field)
            for field in ('task_fingerprint','visibility','visibility_revision'):
                db.execute('ALTER TABLE phone_calendar_events DROP COLUMN '+field)
            db.execute('ALTER TABLE phone_calendar_state DROP COLUMN skipped_study_plans')
            db.commit()
            pc.initialize(db)
            pc.initialize(db)
        self.assertEqual(self.req(feed,user=None)[1],original)
        self.assertIn('未排期'.encode(), original)
        self.assertNotIn('学习 ·'.encode(),original)
        self.assertEqual(len(self.sync_report(book,auth,token).findall('{DAV:}response')),3)
        state = self.json(pc.BASE)
        for row in state['connections']:
            self.assertTrue(row['includeActivities'])
            self.assertFalse(row['includeStudyPlans'])
        self.set_scope(key,includeStudyPlans=True)
        self.assertEqual(len(self.sync_report(book,auth).findall('{DAV:}response')),5)
        self.assertEqual(self.req(feed,user=None)[1],original)
        self.assertFalse(self.issue('feed')['includeActivities'])

    def test_device_edit_rechecks_workspace_and_revocation_after_reading_body(self):
        key, auth = self.dav()
        href = pc.principal_path('alice')+'assignments/'+pc.assignment_name('alice','essay')+'.ics'
        _, raw, meta = self.req(href,user=None,headers=auth)
        cal = Calendar.from_ical(raw)
        cal.walk('VEVENT')[0]['SUMMARY'] = '迟到的设备更新'
        original = app.task_operations.task_write
        def interleave(*args, **kwargs):
            concurrent_write()
            return original(*args, **kwargs)
        with patch.object(app.task_operations,'task_write',side_effect=interleave):
            self.tasks[0]['title'] = '网页修改了另一条作业'
            concurrent_write = lambda: self.write_tasks(1)
            match = {**auth,'If-Match':meta['ETag']}
            self.assertEqual(self.req(href,'PUT',cal.to_ical(),None,match)[0],412)
            concurrent_write = lambda: self.json(pc.BASE+'/revoke','POST',dict(id=key['id']))
            self.assertEqual(self.req(href,'PUT',cal.to_ical(),None,match)[0],401)
        self.assertEqual(self.json('/api/workspace')['tasks'],dict(value=self.tasks,version=2))

    def test_subscription_snapshot_and_revocation(self):
        for name in ('state','issued','issue','deletionPolicy','restoreActivity','restored','changes','revoke','revoked','pairRequest','scopeUpdate'):
            self.check_schema(name,EXAMPLE[name])
        self.assertEqual(self.req(pc.BASE,user=None)[0],401)
        key=self.issue('feed')
        url=key['url'].removeprefix(self.origin)
        status,data,headers=self.req(url,user=None)
        self.assertEqual(status,200)
        self.assertNotIn('仅在本站保留'.encode(),data)
        events=Calendar.from_ical(data).walk('VEVENT')
        self.assertEqual({str(e['SUMMARY']) for e in events},{'实验报告，第一章','交论文','课程通知'})
        dates={e.decoded('DTSTART') for e in events}
        self.assertEqual(dates,{date(2027,1,18),date(2027,1,10),datetime(2027,1,11,16,15,tzinfo=timezone.utc)})
        state=self.json(pc.BASE)
        self.check_schema('state',state)
        self.assertIsInstance(state['connections'][0]['lastRead'],int)
        self.assertEqual(self.req(url,user=None,headers={'If-None-Match':headers['ETag']})[0],304)
        self.assertEqual(self.req(url,'DELETE',user=None)[0],405)
        self.assertEqual(self.req(pc.BASE+'/export.ics')[1],data)
        self.tasks[1]['status']='completed'
        self.write_tasks(1)
        latest=Calendar.from_ical(self.req(url,user=None)[1]).walk('VEVENT')
        self.assertEqual(len(latest),2)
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
            self.assertEqual(len(Calendar.from_ical(self.req(path,user=None)[1]).walk('VEVENT')),3)
            connection, = self.json(pc.BASE)['connections']
            self.assertEqual((connection['id'],connection['kind']),(identity,'feed'))
            self.assertEqual(self.req(path,'PUT',data=b'',user=None)[0],405)
            self.json(pc.BASE+'/revoke','POST',{'id':identity})
            self.assertEqual(self.req(path,user=None)[0],404)

    def test_real_caldav_discovery_and_changes(self):
        key,h=self.dav()
        client=caldav.DAVClient(url=key['server'],username=key['username'],password=key['password'])
        self.addCleanup(client.close)
        books = {book.get_display_name():book for book in client.principal().calendars()}
        self.assertEqual(set(books),{pc.NAME,'牛马待办'})
        book = books[pc.NAME]
        self.assertEqual(book.get_display_name(),pc.NAME)
        events=book.search(event=True,start=datetime(2027,1,11,tzinfo=timezone.utc),end=datetime(2027,1,13,tzinfo=timezone.utc))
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
        self.assertEqual(self.req(path,'PUT',cal.to_ical(),None,h)[0],412)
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
        self.assertTrue(dav_event.pop('X-NIUMA-VERSION'))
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
        _, raw, meta = self.req(path,user=None,headers=auth)
        resized = Calendar.from_ical(raw)
        resized.walk('VEVENT')[0]['DTEND'].dt += timedelta(minutes=20)
        self.assertEqual(self.req(path,'PUT',resized.to_ical(),None,{**auth,'If-Match':meta['ETag']})[0],204)
        saved = next(t for t in self.json('/api/workspace')['tasks']['value'] if t['id']=='span')
        self.assertEqual(saved['sourceTimeRange'],interval)
        self.assertEqual(saved['calendarTimeRange']['end'],'2026-12-03T23:20:00+08:00')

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
        old_etag = old_event_headers['ETag'].rsplit('-v',1)[0] + '"'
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
            return self.sync_report(book,h,token,limit)
        initial=sync()
        hrefs=[item.text for item in initial.findall('{DAV:}response/{DAV:}href')]
        self.assertEqual(len(hrefs),3)
        self.assertEqual(len(sync(limit=100).findall('{DAV:}response')),3)
        pages, cursor = [], ''
        for number in range(len(hrefs)):
            page = sync(cursor, limit=1)
            if number < len(hrefs) - 1:
                self.assertIn('507',page.findtext('{DAV:}response/{DAV:}status'))
            pages.append(page.findtext('{DAV:}response/{DAV:}href'))
            cursor = page.findtext('{DAV:}sync-token')
        self.assertCountEqual(pages,hrefs)
        token=initial.find('{DAV:}sync-token').text
        self.assertEqual(len(sync(token,100).findall('{DAV:}response')),0)
        self.assertEqual(len(sync(token).findall('{DAV:}response')),0)
        self.tasks.clear()
        self.write_tasks(1)
        changes=sync(token)
        self.assertEqual(len(changes.findall('{DAV:}response')),3)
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
        href = book + pc.assignment_name('alice', 'lab') + '.ics'
        self.assertIn(href, [el.text for el in ET.fromstring(xml).iter('{DAV:}href')])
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
        with app.connection() as db:
            facts = {row['task_id']: json.loads(row['fact']) for row in db.execute(
                "SELECT task_id,fact FROM event_sources WHERE user_id='alice'")}
        self.assertEqual(facts[new['id']]['title'], '手机建的作业')
        self.assertIn('essay', facts)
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
        old_item = Calendar.from_ical(old_event).walk('VEVENT')[0]
        current_item = Calendar.from_ical(same_event).walk('VEVENT')[0]
        self.assertGreater(int(current_item['SEQUENCE']), int(old_item['SEQUENCE']))
        self.assertEqual(current_item['UID'],old_item['UID'])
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

    def test_guarded_device_writes_keep_planning_data_and_publish_one_incremental_update(self):
        _, auth = self.dav(syncDeletions=True)
        book = pc.principal_path('alice') + 'assignments/'
        href = book + pc.assignment_name('alice', 'essay') + '.ics'
        _, raw, old = self.req(href, user=None, headers=auth)
        token = self.sync_report(book, auth).findtext('{DAV:}sync-token')
        self.tasks[1].update(
            subtasks=[dict(id='draft', title='初稿', status='completed', deliverable='文档')],
            plans=[dict(id='slot', title='定稿', isLocked=True, stepId='draft', origin='ai',
                        startAt='2027-01-16T19:00:00+08:00',endAt='2027-01-16T19:30:00+08:00')])
        self.write_tasks(1)
        stale = {**auth, 'If-Match':old['ETag']}
        self.assertEqual(self.req(href, 'PUT', raw, None, stale)[0], 412)
        self.assertEqual(self.req(href, 'DELETE', user=None, headers=stale)[0], 412)
        self.assertEqual([el.text for el in self.sync_report(book, auth, token).findall('{DAV:}response/{DAV:}href')], [href])
        _, current, meta = self.req(href, user=None, headers=auth)
        guard = {**auth, 'If-Match':meta['ETag']}
        self.assertEqual(self.req(href, 'PUT', current, None, guard)[0], 204)
        updates = '/api/workspace/task-updates?generation=0&version='
        self.assertNotIn('tasks', self.json(updates+'2'))
        self.assertEqual(self.json(pc.BASE+'/changes')['version'], 0)
        cal = Calendar.from_ical(current)
        cal.walk('VEVENT')[0]['DTSTART'].dt = date(2027, 1, 23)
        with (patch.object(app.task_operations, 'task_write', wraps=app.task_operations.task_write) as write,
              patch.object(app.usage, 'workspace_changes', wraps=app.usage.workspace_changes) as usage):
            self.assertEqual(self.req(href, 'PUT', cal.to_ical(), None, guard)[0], 204)
            usage.assert_called_once()
            write.assert_called_once()
            self.assertEqual(write.call_args.kwargs['expected'], dict(owner='alice',generation=0,version=2))
        result = self.json(updates+'2')
        self.assertEqual(result['version'], 3)
        self.assertEqual(result['tasks'][1], dict(self.tasks[1], due=dict(date='2027-01-23',precision='date')))
        self.assertNotIn('tasks', self.json(updates+'3'))
        self.assertEqual(self.json(pc.BASE+'/changes'), dict(owner='alice',generation=0,version=3))
        self.assertEqual(self.req('/api/data/tasks', 'PUT', dict(version=2, value=self.tasks))[0], 409)
        self.assertEqual(self.json('/api/workspace')['tasks']['value'], result['tasks'])

    def test_failed_calendar_commit_rolls_back_identity_tasks_and_receipts(self):
        _, auth = self.dav()
        href = pc.principal_path('alice') + 'assignments/new.ics'
        cal = Calendar()
        item = Event()
        item.add('uid', 'synthetic@example.test')
        item.add('summary', '合成设备条目')
        item.add('dtstart', date(2027,1,22))
        cal.add_component(item)
        headers = {**auth, 'If-None-Match':'*'}
        with patch.object(app.usage, 'workspace_changes', side_effect=RuntimeError('rollback')):
            self.assertEqual(self.req(href, 'PUT', cal.to_ical(), None, headers)[0], 502)
        self.assertEqual(self.json('/api/workspace')['tasks'],dict(value=self.tasks,version=1))
        with app.connection() as db:
            self.assertEqual({r[0] for r in db.execute("SELECT task_id FROM event_sources WHERE user_id='alice'")},
                             {t['id'] for t in self.tasks})
        self.assertEqual(self.req(href,user=None,headers=auth)[0],404)
        self.assertEqual(self.json(pc.BASE+'/changes')['version'],0)
        self.assertIsNone(self.json(pc.BASE)['connections'][0]['lastWrite'])
        self.assertEqual(self.req(href,'PUT',cal.to_ical(),None,headers)[0],201)
        self.assertEqual(self.json(pc.BASE+'/changes')['version'],2)

    def test_historical_quick_entry_timezone_and_stable_point_on_repeated_refresh(self):
        due = dict(date='2026-12-04', time='08:00', precision='datetime')
        history = [dict(storageId='candidate', requestId='batch', action='create')]
        with app.connection() as db:
            request = dict(records=[dict(input_id='unrelated',timezone='Europe/Paris'),
                                    dict(input_id='local',timezone='America/Los_Angeles')])
            db.execute('INSERT INTO recognition_batches(user_id,request_id,fingerprint,request,result,demo) VALUES(?,?,?,?,?,0)',
                       ('alice','batch','fixture',json.dumps(request),'{}'))
            db.execute('INSERT INTO recognition_candidates(id,user_id,request_id,candidate) VALUES(?,?,?,?)',
                       ('candidate','alice','batch',json.dumps(dict(input_id='local'))))
        base = self.tasks[1]
        self.tasks = [dict(base,id='breakfast',title='早餐',source='一句话添加',recognitionHistory=history,due=due),
                      dict(base,id='summer',title='暑假早餐',timeZone='America/Los_Angeles',
                           due={**due,'date':'2027-07-06'}),
                      dict(base,id='chapter',title='第十四章',due=None,eventAt={**due,'time':'07:59'})]
        self.write_tasks(1)
        feed = self.issue('feed')['url'].removeprefix(self.origin)
        def events():
            return {str(e['SUMMARY']):e for e in Calendar.from_ical(self.req(feed,user=None)[1]).walk('VEVENT')}
        published = events()
        self.assertEqual(published['早餐'].decoded('DTSTART'), datetime(2026,12,4,16,tzinfo=timezone.utc))
        self.assertEqual(published['暑假早餐'].decoded('DTSTART'), datetime(2027,7,6,15,tzinfo=timezone.utc))
        first = published['第十四章']
        _, auth = self.dav()
        href = pc.principal_path('alice')+'assignments/'+str(first['UID']).split('@')[0]+'.ics'
        _, raw, meta = self.req(href,user=None,headers=auth)
        cal = Calendar.from_ical(raw)
        item = cal.walk('VEVENT')[0]
        item['DTSTART'].dt = datetime(2026,12,4,0,15,tzinfo=timezone.utc)
        item['DTEND'].dt = item['DTSTART'].dt + timedelta(minutes=15)
        self.assertEqual(self.req(href,'PUT',cal.to_ical(),None,{**auth,'If-Match':meta['ETag']})[0],204)
        updated = self.json('/api/workspace')['tasks']['value'][2]
        self.assertEqual(updated['eventAt']['time'],'08:15')
        self.assertIsNone(updated['due'])
        for _ in range(3):
            current = Calendar.from_ical(self.req(feed,user=None)[1]).walk('VEVENT')
            entry, = (other for other in current if other['SUMMARY']=='第十四章')
            self.assertEqual(entry['UID'],first['UID'])
            self.assertEqual(entry.decoded('DTEND')-entry.decoded('DTSTART'),timedelta(seconds=1))
            self.assertEqual(entry.decoded('DTSTART'), item['DTSTART'].dt)

    def test_notice_key_date_and_activity_keep_their_identity_and_restore_independently(self):
        notice = dict(self.tasks[-1],status='completed',due=None, timeZone='America/Los_Angeles', publicEvent={
            'start_time':'2026-12-21T09:00:00-08:00','end_time':'2026-12-21T11:00:00-08:00'})
        self.tasks = [notice]
        self.write_tasks(1)
        _, auth = self.dav(syncDeletions=True, includeActivities=True)
        feed = self.issue('feed',includeActivities=True)['url'].removeprefix(self.origin)
        def items():
            return Calendar.from_ical(self.req(feed,user=None)[1]).walk('VEVENT')
        activity, = items()
        self.assertEqual(activity.decoded('DTEND')-activity.decoded('DTSTART'),timedelta(hours=2))
        href = pc.principal_path('alice')+'assignments/'+str(activity['UID']).split('@')[0]+'.ics'
        notice['due'] = dict(date='2026-12-15',time='18:00',precision='datetime')
        self.write_tasks(2)
        by_title = {str(e['SUMMARY']):e for e in items()}
        self.assertEqual(set(by_title),{'课程通知','课程通知（活动）'})
        self.assertEqual(by_title['课程通知（活动）']['UID'],activity['UID'])
        deadline = by_title['课程通知']
        _, raw, meta = self.req(href,user=None,headers=auth)
        edit = Calendar.from_ical(raw)
        edit.walk('VEVENT')[0]['DTEND'].dt += timedelta(hours=1)
        self.assertEqual(self.req(href,'PUT',edit.to_ical(),None,{**auth,'If-Match':meta['ETag']})[0],204)
        saved, = self.json('/api/workspace')['tasks']['value']
        self.assertEqual(saved['due'],notice['due'])
        self.assertEqual(saved['publicEvent'],notice['publicEvent'])
        self.assertEqual(saved['calendarActivityTime']['end'],'2026-12-21T12:00:00-08:00')
        self.req(href,user=None,headers=auth)
        self.assertEqual(self.req(href,'DELETE',user=None,headers=auth)[0],204)
        kept, = items()
        self.assertEqual(kept['UID'],deadline['UID'])
        self.assertEqual(kept.decoded('DTSTART'),deadline.decoded('DTSTART'))
        saved, = self.json('/api/workspace')['tasks']['value']
        self.assertNotIn('recycleBin',saved)
        restore = dict(taskId=saved['id'],expectedHidden=saved['calendarActivityHidden'],
                       version=self.json('/api/workspace')['tasks']['version'],generation=0)
        self.assertEqual(self.req(pc.BASE+'/restore-activity','POST',dict(restore,version=0),user='bob')[0],404)
        self.assertEqual(self.req(pc.BASE+'/restore-activity','POST',dict(restore,generation=1))[0],409)
        self.assertEqual(self.req(pc.BASE+'/restore-activity','POST',dict(restore,version=0))[0],409)
        self.assertEqual(self.req(pc.BASE+'/restore-activity','POST',dict(restore,expectedHidden=0))[0],409)
        result = self.json(pc.BASE+'/restore-activity','POST',restore)
        self.check_schema('restoreActivity',restore)
        self.check_schema('restored',result)
        self.assertEqual(result,dict(owner='alice',generation=0,version=restore['version']+1,restored=True))
        self.assertEqual(self.req(pc.BASE+'/restore-activity','POST',restore)[0],409)
        restored = {str(e['UID']):e for e in items()}
        self.assertEqual(set(restored),{str(kept['UID']),str(activity['UID'])})
        self.assertEqual(restored[str(activity['UID'])].decoded('DTEND'),edit.walk('VEVENT')[0].decoded('DTEND'))
        workspace = self.json('/api/workspace')['tasks']
        self.tasks = workspace['value']
        self.tasks[0]['due'] = dict(date='2026-12-21',time='09:00',precision='datetime')
        self.write_tasks(workspace['version'])
        only, = items()
        self.assertEqual(only['UID'],activity['UID'])
        self.tasks[0]['due'] = None
        self.write_tasks(workspace['version']+1)
        self.assertEqual([e['UID'] for e in items()],[activity['UID']])

    def test_todo_collection_is_per_device_and_persists_dated_client_writes(self):
        self.tasks[2]['content_type'] = 'notice'
        self.write_tasks(1)
        key, todo_device = self.dav(syncDeletions=True, includeActivities=True)
        _, events_only = self.dav(includeActivities=True)
        principal = pc.principal_path('alice')
        basename = pc.assignment_name('alice','undated')+'.ics'
        fallback, native = (principal+book+'/'+basename for book in ('assignments','todos'))
        _, event, event_meta = self.req(fallback,user=None,headers=todo_device)
        uid = Calendar.from_ical(event).walk('VEVENT')[0]['UID']
        self.assertEqual(self.req(native,'DELETE',user=None,headers=todo_device)[0],428)
        self.assertEqual(self.req(native,'DELETE',user=None,headers={**todo_device,'If-Match':event_meta['ETag']})[0],412)
        _, raw, meta = self.req(native,user=None,headers=todo_device)
        self.assertNotEqual(event_meta['ETag'],meta['ETag'])
        self.assertTrue(next(k for k in self.json(pc.BASE)['connections'] if k['id']==key['id'])['usesTodos'])
        cal = Calendar.from_ical(raw)
        item = cal.walk('VTODO')[0]
        self.assertEqual(item['UID'],uid)
        self.assertNotIn('DUE',item)
        self.assertEqual(self.req(fallback,user=None,headers=todo_device)[0],404)
        self.assertEqual(self.req(fallback,user=None,headers=events_only)[0],200)
        item['SUMMARY'] = '待办改名'
        item.add('due',date(2027,2,6))
        self.assertEqual(self.req(native,'PUT',cal.to_ical(),None,todo_device)[0],204)
        saved = next(t for t in self.json('/api/workspace')['tasks']['value'] if t['id']=='undated')
        self.assertEqual((saved['title'],saved['due']),('待办改名',dict(date='2027-02-06',precision='date')))
        for _ in range(2):
            item = Calendar.from_ical(self.req(native,user=None,headers=todo_device)[1]).walk('VTODO')[0]
            self.assertEqual((item['UID'],item.decoded('DUE')),(uid,date(2027,2,6)))
            self.assertEqual(self.req(fallback,user=None,headers=todo_device)[0],404)
        _, raw, meta = self.req(native,user=None,headers=todo_device)
        done = Calendar.from_ical(raw)
        done.walk('VTODO')[0]['STATUS'] = 'COMPLETED'
        self.assertEqual(self.req(native,'PUT',done.to_ical(),None,{**todo_device,'If-Match':meta['ETag']})[0],204)
        workspace = self.json('/api/workspace')['tasks']
        task = next(t for t in workspace['value'] if t['id']=='undated')
        self.assertEqual(task['status'],'completed')
        read_notice = Calendar.from_ical(self.req(native,user=None,headers=todo_device)[1]).walk('VTODO')[0]
        self.assertEqual((read_notice['UID'],read_notice['STATUS']),(uid,'COMPLETED'))
        task['status']='not_started'
        self.tasks = workspace['value']
        self.write_tasks(workspace['version'])
        self.assertEqual(Calendar.from_ical(self.req(native,user=None,headers=todo_device)[1]).walk('VTODO')[0]['UID'],uid)
        for book, cls in [('assignments',Event),('todos',Todo)]:
            cal = Calendar()
            cal.add('version','2.0')
            entry = cls()
            entry.add('uid',book+'-client@test')
            entry.add('summary','设备新事项')
            if cls is Event:
                entry.add('dtstart',date(2027,2,10))
            else:
                entry.add('due',date(2027,2,10))
            cal.add_component(entry)
            href = principal+book+'/1.ics'
            self.assertEqual(self.req(href,'PUT',cal.to_ical(),None,{**todo_device,'If-None-Match':'*'})[0],201)
            self.assertEqual(self.req(href,user=None,headers=todo_device)[0],200)

    def test_upgrade_removes_undated_tasks_using_existing_sync_tokens(self):
        task = self.tasks[2]
        # The previous release published identical undated representations for tasks and notices.
        task['content_type'] = 'notice'
        self.tasks.append(dict(task,id='notice-no-date',title='讲义更新'))
        self.write_tasks(1)
        _, events_auth = self.dav(includeActivities=True)
        _, todos_auth = self.dav(syncDeletions=True, includeActivities=True)
        events, todos = (pc.principal_path('alice') + part + '/' for part in ('assignments','todos'))
        filename = pc.assignment_name('alice',task['id']) + '.ics'
        _, raw, old = self.req(events+filename,user=None,headers=events_auth)
        uid = Calendar.from_ical(raw).walk('VEVENT')[0]['UID']
        self.assertEqual(self.req(todos+filename,user=None,headers=todos_auth)[0],200)
        books = [(events,events_auth),(todos,todos_auth)]
        tokens = [self.sync_report(book,auth).findtext('{DAV:}sync-token') for book,auth in books]
        feed = self.issue('feed',includeActivities=True)['url'].removeprefix(self.origin)
        _, _, old_feed = self.req(feed,user=None)
        del task['content_type']
        with app.connection() as db:
            # Recreate the old schema and its already current workspace checkpoint.
            db.execute("UPDATE workspace SET value=? WHERE user_id='alice' AND name='tasks'", (json.dumps(self.tasks),))
            db.execute('ALTER TABLE phone_calendar_state DROP COLUMN workspace_version')
            db.commit()
            pc.initialize(db)
        for (book,auth), token in zip(books,tokens):
            change = self.sync_report(book,auth,token)
            response, = change.findall('{DAV:}response')
            self.assertEqual(response.findtext('{DAV:}href'),book+filename)
            self.assertIn('404',response.findtext('{DAV:}status'))
            after = change.findtext('{DAV:}sync-token')
            self.assertFalse(self.sync_report(book,auth,after).findall('{DAV:}response'))
            self.assertEqual(self.req(book+filename,user=None,headers=auth)[0],404)
        status, data, headers = self.req(feed,user=None,headers={'If-None-Match':old_feed['ETag']})
        self.assertEqual(status,200)
        self.assertEqual(self.req(pc.BASE+'/export.ics?owner=alice&includeActivities=1')[1],data)
        published = {str(e['SUMMARY']) for e in Calendar.from_ical(data).walk('VEVENT')}
        self.assertNotIn('未排期 · 待定',published)
        self.assertIn('未排期 · 讲义更新',published)
        self.assertEqual(self.req(feed,user=None,headers={'If-None-Match':headers['ETag']})[0],304)
        workspace = self.json('/api/workspace')['tasks']
        self.assertEqual((workspace['version'],workspace['value']),(2,self.tasks))
        task['eventAt'] = dict(date='2027-01-29',precision='date')
        self.write_tasks(2)
        resource = self.req(events+filename,user=None,headers=events_auth)
        updated = Calendar.from_ical(resource[1])
        restored, = updated.walk('VEVENT')
        self.assertEqual((restored['UID'],restored.decoded('DTSTART')),(uid,date(2027,1,29)))
        self.assertEqual(self.req(events+filename,'PUT',raw,None,{**events_auth,'If-Match':old['ETag']})[0],412)
        self.assertEqual(self.req(todos+filename,user=None,headers=todos_auth)[0],404)
        restored['SUMMARY'] = '已排期的作业'
        self.assertEqual(self.req(events+filename,'PUT',updated.to_ical(),None,{**events_auth,'If-Match':resource[2]['ETag']})[0],204)
        self.assertEqual(self.json(pc.BASE+'/changes')['version'],4)

    def test_fresh_task_uses_a_real_activity_date_but_never_its_creation_day(self):
        unscheduled = self.tasks[2]
        self.tasks = [unscheduled, dict(unscheduled,id='empty-activity',publicEvent={'start_time':None}),
                      dict(unscheduled,id='open-day',title='开放日',publicEvent={'start_time':'2027-02-06T10:30:00+08:00'})]
        self.write_tasks(1)
        _, auth = self.dav(includeActivities=True)
        principal = pc.principal_path('alice')
        entry, = self.sync_report(principal+'assignments/',auth).findall('{DAV:}response')
        event, = Calendar.from_ical(self.req(entry.findtext('{DAV:}href'),user=None,headers=auth)[1]).walk('VEVENT')
        self.assertEqual((event['SUMMARY'],event.decoded('DTSTART')),('开放日（活动）',datetime(2027,2,6,2,30,tzinfo=timezone.utc)))
        self.assertFalse(self.sync_report(principal+'todos/',auth).findall('{DAV:}response'))
        self.assertEqual(self.json('/api/workspace')['tasks']['value'],self.tasks)

    def test_device_todo_can_drop_and_regain_its_date_at_its_original_address(self):
        key, auth = self.dav(syncDeletions=True)
        book = pc.principal_path('alice')+'todos/'
        href = book+'client-list-item.ics'
        feed = self.issue('feed')['url'].removeprefix(self.origin)
        cal = Calendar()
        cal.add('version','2.0')
        todo = Todo()
        todo.add('uid','mobile-list-item@test')
        todo.add('summary','设备上的新待办')
        cal.add_component(todo)
        create = {**auth,'If-None-Match':'*'}
        self.assertEqual(self.req(href,'PUT',cal.to_ical(),None,create)[0],422)
        self.assertEqual(self.json('/api/workspace')['tasks']['value'],self.tasks)
        state = self.json(pc.BASE)
        self.check_schema('state',state)
        self.assertEqual(next(k for k in state['connections'] if k['id']==key['id'])['writeProblem']['reason'],'dateRequired')
        todo.add('due',date(2027,2,10))
        self.assertEqual(self.req(href,'PUT',cal.to_ical(),None,create)[0],201)
        self.assertEqual(self.req(href,'PUT',cal.to_ical(),None,create)[0],412)
        _, raw, meta = self.req(href,user=None,headers=auth)
        token = self.sync_report(book,auth).findtext('{DAV:}sync-token')
        cleared = Calendar.from_ical(raw)
        del cleared.walk('VTODO')[0]['DUE']
        self.assertEqual(self.req(href,'PUT',cleared.to_ical(),None,{**auth,'If-Match':meta['ETag']})[0],204)
        self.assertEqual(self.req(href,user=None,headers=auth)[0],404)
        delta, = self.sync_report(book,auth,token).findall('{DAV:}response')
        self.assertEqual(delta.findtext('{DAV:}href'),href)
        self.assertIn('404',delta.findtext('{DAV:}status'))
        self.assertEqual(self.req(href,'DELETE',user=None,headers=auth)[0],404)
        self.assertEqual(self.req(href,'PUT',raw,None,create)[0],409)
        for path,user in ((feed,None),(pc.BASE+'/export.ics','alice')):
            rows = Calendar.from_ical(self.req(path,user=user)[1]).walk('VEVENT')
            self.assertNotIn(todo['UID'],[e['UID'] for e in rows])
        workspace = self.json('/api/workspace')['tasks']
        self.tasks = workspace['value']
        saved, = [t for t in self.tasks if t['title']==todo['SUMMARY']]
        self.assertEqual((saved['due'],saved['status']),(None,'not_started'))
        self.assertNotIn('recycleBin',saved)
        saved['due'] = dict(date='2027-02-12',precision='date')
        self.write_tasks(workspace['version'])
        restored, = Calendar.from_ical(self.req(href,user=None,headers=auth)[1]).walk('VTODO')
        self.assertEqual((restored['UID'],restored.decoded('DUE')),(todo['UID'],date(2027,2,12)))
        self.assertEqual([r.findtext('{DAV:}href') for r in self.sync_report(book,auth).findall('{DAV:}response')],[href])

    def test_partial_and_full_reports_policy_and_stale_writes(self):
        key, auth = self.dav(syncDeletions=True)
        _, other = self.dav(syncDeletions=True)
        book = pc.principal_path('alice')+'assignments/'
        href = book+pc.assignment_name('alice','essay')+'.ics'
        def report(fields):
            report = (f'<C:calendar-multiget xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:D="DAV:">'
                      f'<D:prop><C:calendar-data><C:comp name="VCALENDAR"><C:allprop/><C:comp name="VEVENT">'
                      f'{fields}</C:comp></C:comp></C:calendar-data></D:prop><D:href>{href}</D:href></C:calendar-multiget>')
            status, data, _ = self.req(book,'REPORT',report.encode(),None,{**auth,'Content-Type':'application/xml'})
            self.assertEqual(status,207)
            return ET.fromstring(data).findtext('.//{urn:ietf:params:xml:ns:caldav}calendar-data')
        self.assertIn('SUMMARY:', report('<C:prop name="SUMMARY"/><C:prop name="UID"/><C:prop name="SEQUENCE"/>'))
        self.assertEqual(self.req(href,'DELETE',user=None,headers=auth)[0],428)
        cal = Calendar.from_ical(report('<C:allprop/>'))
        cal.walk('VEVENT')[0]['SUMMARY'] = '客户端改名'
        cal.walk('VEVENT')[0]['SEQUENCE'] = int(cal.walk('VEVENT')[0]['SEQUENCE'])+1
        self.assertEqual(self.req(href,'PUT',cal.to_ical(),None,auth)[0],204)
        self.assertEqual(self.json(pc.BASE+'/changes')['version'],2)
        self.assertEqual(self.req(href,'DELETE',user=None,headers=other)[0],428)
        _, raw, meta = self.req(href,user=None,headers=auth)
        tag = meta['ETag']
        self.assertEqual(self.req(href,'PUT',raw,None,{**auth,'If':f'<{self.origin}{href}> ([{tag}])'})[0],204)
        self.assertEqual(self.req(href,'PUT',raw,None,{**auth,'If':f'</elsewhere> ([{tag}])'})[0],412)
        self.assertEqual(self.req(href,'PUT',raw,None,{**auth,'If':f'([{tag}])','If-Match':'"stale"'})[0],412)
        workspace = self.json('/api/workspace')['tasks']
        self.tasks = workspace['value']
        self.tasks[1]['status']='completed'
        self.write_tasks(2)
        self.tasks[1]['status']='not_started'
        self.write_tasks(3)
        _, latest, _ = self.req(href,user=None,headers=auth)
        self.assertEqual(self.req(href,'PUT',raw,None,auth)[0],412)
        stale = Calendar.from_ical(raw)
        old = stale.walk('VEVENT')[0]
        old.pop('X-NIUMA-VERSION')
        old['SEQUENCE'] = Calendar.from_ical(latest).walk('VEVENT')[0]['SEQUENCE']
        old['SUMMARY'] = '排队的旧标题'
        self.assertEqual(self.req(href,'PUT',stale.to_ical(),None,auth)[0],428)
        self.assertEqual(self.json('/api/workspace')['tasks']['value'][1]['title'],'客户端改名')
        self.assertEqual(self.req(href,'PUT',raw,None,auth)[0],412)
        self.assertEqual(next(k for k in self.json(pc.BASE)['connections'] if k['id']==key['id'])['writeProblem']['reason'],'changed')
        for version, enabled in enumerate((False,True)):
            self.json(pc.BASE+'/deletion-policy','POST',dict(id=key['id'],syncDeletions=enabled,expectedPolicyVersion=version))
        self.assertEqual(self.req(href,'DELETE',user=None,headers=auth)[0],428)
        report('<C:allprop/>')
        self.assertEqual(self.req(href,'DELETE',user=None,headers=auth)[0],204)
        self.assertNotIn('writeProblem',next(k for k in self.json(pc.BASE)['connections'] if k['id']==key['id']))

    def test_new_utc_event_uses_the_connected_devices_wall_clock(self):
        _, auth = self.dav(timeZone='America/Los_Angeles')
        href = pc.principal_path('alice')+'assignments/breakfast.ics'
        cal = Calendar()
        cal.add('version','2.0')
        item = Event()
        item.add('uid','breakfast-from-device@example.test')
        item.add('summary','设备建早餐')
        item.add('dtstart',datetime(2026,12,4,16,tzinfo=timezone.utc))
        cal.add_component(item)
        self.assertEqual(self.req(href,'PUT',cal.to_ical(),None,auth)[0],201)
        saved = self.json('/api/workspace')['tasks']['value'][-1]
        self.assertEqual((saved['timeZone'],saved['due']),('America/Los_Angeles',dict(date='2026-12-04',time='08:00',precision='datetime')))
        self.assertEqual(Calendar.from_ical(self.req(href,user=None,headers=auth)[1]).walk('VEVENT')[0].decoded('DTSTART'),item.decoded('DTSTART'))

if __name__ == '__main__':
    unittest.main()
