"""Exercise calendar clients against a real threaded HTTP API and an isolated SQLite workspace."""
import base64
import hashlib
import json
import os
import plistlib
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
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

    def issue(self, kind):
        key = self.json(pc.BASE,'POST',{'kind':kind})
        self.check_schema('issued', key)
        return key

    def dav(self):
        key = self.issue('dav')
        h = {'Authorization':'Basic '+base64.b64encode((key['username']+':'+key['password']).encode()).decode()}
        return key,h

    def test_subscription_snapshot_and_revocation(self):
        for name in ('state','issued','issue'):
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
        self.assertEqual(self.req(path.replace('.ics','new.ics'),'PUT',cal.to_ical(),None,h)[0],403)
        self.assertEqual(self.req('/api/workspace',user=None,headers=h)[0],401)
        self.tasks=workspace['value']
        self.tasks[0]['due']={'date':'2027-02-03','precision':'datetime','time':'22:15'}
        self.write_tasks(2)
        self.assertEqual(Calendar.from_ical(self.req(path,user=None,headers=h)[1]).walk('VEVENT')[0].decoded('DTSTART'),
                         datetime(2027,2,3,14,15,tzinfo=timezone.utc))
        profile=plistlib.loads(self.req(key['profile'])[1])['PayloadContent'][0]
        self.assertEqual(profile['CalDAVPrincipalURL'],self.origin+pc.principal_path('alice'))
        self.assertNotIn('CalDAVPassword',profile)
        self.assertEqual(self.req(key['profile'],user='bob')[0],404)
        self.json(pc.BASE+'/revoke','POST',{'id':key['id']})
        self.assertEqual(self.req(path,user=None,headers=h)[0],401)

    def test_multiget_and_sync_scope(self):
        _,h=self.dav()
        book=pc.principal_path('alice')+'assignments/'
        def sync(token=''):
            data=f'<D:sync-collection xmlns:D="DAV:"><D:sync-token>{token}</D:sync-token><D:sync-level>1</D:sync-level><D:prop><D:getetag/></D:prop></D:sync-collection>'.encode()
            status,body,_=self.req(book,'REPORT',data,None,dict(h,**{'Content-Type':'application/xml','Depth':'1'}))
            self.assertEqual(status,207,body)
            return pc_xml(body)
        from xml.etree.ElementTree import fromstring as pc_xml
        initial=sync()
        hrefs=[item.text for item in initial.findall('{DAV:}response/{DAV:}href')]
        self.assertEqual(len(hrefs),2)
        token=initial.find('{DAV:}sync-token').text
        self.assertEqual(len(sync(token).findall('{DAV:}response')),0)
        self.tasks.clear()
        self.write_tasks(1)
        changes=sync(token)
        self.assertEqual(len(changes.findall('{DAV:}response')),2)
        self.assertTrue(all('404' in e.text for e in changes.findall('{DAV:}response/{DAV:}status')))
        self.assertEqual(self.req(book,'PROPFIND',user=None)[0],401)
        self.assertEqual(self.req(pc.principal_path('bob'),'PROPFIND',user=None,headers=h)[0],404)

if __name__ == '__main__':
    unittest.main()
