"""HTTP, SQLite, worker recovery and Web Push protocol against synthetic accounts."""
import json
import os
import secrets
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from http.cookiejar import CookieJar
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPCookieProcessor, Request, ProxyHandler

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
import http_ece
import jsonschema
import requests

import app
from auth_test_support import seed_legacy_account
import manage_environment as environments
import push_reminders as push
import push_schedule
import web_push

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / 'contracts/schemas/system-push.schema.json').read_text())
PASSWORD = 'Synthetic-test-only-232'


def push_clock(now):
    # Advance only the reminder clock. Browser cookies and account sessions use real time.
    return patch.object(push, 'time', SimpleNamespace(time=lambda: now))


def subscription(name):
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = secrets.token_bytes(16)
    value = dict(endpoint='https://updates.push.services.mozilla.com/wpush/v2/' + name,
                 expirationTime=None, keys=dict(p256dh=web_push.encode(public), auth=web_push.encode(auth)))
    return value, key, auth


class PushTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        private = ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value
        self.enterContext(patch.dict(os.environ, dict(NIUMA_ENVIRONMENT='test', NIUMA_PUSH_ENABLED='1',
            NIUMA_VAPID_PRIVATE_KEY=web_push.encode(private.to_bytes(32, 'big')), NIUMA_VAPID_SUBJECT='mailto:qa@example.org')))
        self.enterContext(patch.object(app, 'DB', Path(temporary.name) / 'data' / 'push.sqlite3'))
        app.initialize(recover=False)
        self.http = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        thread = threading.Thread(target=self.http.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
        thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.browser, self.other = self.client(), self.client()
        self.owners = []
        for name, client in [('a', self.browser), ('b', self.other)]:
            seed_legacy_account(app.DB, dict(name=name, email=name+'@push.test', password=PASSWORD))
            status, result = self.login(client, name)
            self.assertEqual(status, 200)
            self.owners.append(result['user']['id'])
        self.uid, self.b = self.owners
        os.environ['NIUMA_PUSH_TEST_USERS'] = ' '.join(self.owners)
        self.config = web_push.configuration()
        self.sub, self.private, self.auth = subscription('a')
        self.device = self.bind(self.browser, self.uid, self.sub)

    def client(self):
        return build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

    def call(self, client, path, body=None):
        req = Request('http://127.0.0.1:' + str(self.http.server_port) + '/api/' + path,
                      json.dumps(body).encode() if body is not None else None, {'Content-Type': 'application/json'})
        try:
            response = client.open(req)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, json.loads(response.read() or b'null')

    def login(self, client, name):
        return self.call(client, 'auth/login', dict(email=name+'@push.test', password=PASSWORD))

    def bind(self, client, uid, value):
        status, result = self.call(client, 'push/bind', dict(owner=uid, label='Synthetic browser',
                                   publicKey=self.config[1], subscription=value))
        self.assertEqual(status, 200, result)
        return result['id']

    def view(self, client=None, uid=None):
        status, result = self.call(client or self.browser, 'push/settings?owner=' + (uid or self.uid))
        self.assertEqual(status, 200, result)
        jsonschema.validate(result, SCHEMA)
        return result

    def sample(self):
        status, result = self.call(self.browser, 'push/test', dict(owner=self.uid, deviceId=self.device))
        self.assertEqual(status, 202, result)
        return result['id']

    def receive(self, ticket, stage='show', client=None):
        return self.call(client or self.browser, 'push/receive', dict(id=ticket, stage=stage))

    def set_tasks(self, tasks):
        with app.connection() as db:
            db.execute("INSERT INTO workspace VALUES(?,'tasks',?,1) ON CONFLICT(user_id,name) DO UPDATE SET "
                       'value=excluded.value,version=workspace.version+1', (self.uid, json.dumps(tasks)))

    def transport(self, at, code=201):
        with patch.object(web_push, 'send', return_value=code) as send:
            push.deliver_one(app.DB, self.config, at)
            return send.call_args.args[1] if send.called else None

    def test_test_progress_ack_cooldown_and_owner(self):
        jsonschema.validate(json.loads((ROOT / 'contracts/examples/system-push.json').read_text()), SCHEMA)
        self.assertTrue(self.view()['devices'][0]['current'])
        self.assertEqual(self.view(self.other,self.b)['devices'], [])
        self.assertEqual(self.call(self.other,'push/settings?owner='+self.uid)[0], 409)
        self.assertEqual(self.call(self.other,'push/test',dict(owner=self.b, deviceId=self.device))[0], 409)
        ticket = self.sample()
        self.assertEqual(self.sample(), ticket)
        now = time.time()
        self.assertEqual(self.transport(now), ticket)
        self.assertEqual(self.view()['test']['state'], 'accepted')
        self.assertEqual(self.receive(ticket, client=self.other)[0], 404)
        self.assertEqual(self.receive(ticket)[0], 200)
        self.assertEqual(self.receive(ticket)[0], 204)
        self.assertEqual(self.receive(ticket, 'displayed')[0], 204)
        self.assertEqual(self.view()['test']['state'], 'displayed')
        self.assertIsNone(self.transport(now+60))
        self.assertEqual(self.call(self.browser,'push/test',dict(owner=self.uid,deviceId=self.device))[0], 429)

    def test_old_date_display_does_not_opt_string_dates_into_delivery(self):
        task = dict(id='legacy', status='not_started')
        for due in ('2031-09-01', '2031-09-01T16:05:00Z'):
            self.assertEqual(push_schedule.windows(dict(task, due=due), push_schedule.DEFAULT_SCHEDULE), [])
        self.assertEqual(len(push_schedule.windows(dict(task, due=dict(date='2031-09-01')),
                                                   push_schedule.DEFAULT_SCHEDULE)), 1)

    def test_assignment_window_and_saved_state_at_receive(self):
        local = datetime.now(push_schedule.TZ)
        due = (local + timedelta(minutes=25)).strftime('%Y-%m-%d %H:%M').split()
        task = dict(id='hw', title='Synthetic homework', due=dict(date=due[0],time=due[1]), status='in_progress')
        excluded = [{**task, 'id':str(i), **change} for i,change in enumerate([
            {'status':'completed'}, {'status':'cancelled'}, {'recycleBin':{'status':'not_started'}},
            {'content_type':'notice'}, {'due':None}, {'due':{'date':'invalid'}}])]
        self.set_tasks([task, *excluded])
        now = time.time()
        push.schedule(app.DB, self.config, now)
        push.schedule(app.DB, self.config, now)
        ticket = self.transport(now)
        self.assertIsNotNone(ticket)
        self.assertIsNone(self.transport(now))
        self.set_tasks([{**task,'status':'completed'}])
        self.assertEqual(self.receive(ticket)[0],204)
        new = (local + timedelta(minutes=40)).strftime('%Y-%m-%d %H:%M').split()
        self.set_tasks([{**task,'due':dict(date=new[0],time=new[1])}])
        self.assertEqual(self.receive(ticket)[0],204)
        push.schedule(app.DB,self.config,now+1)
        revised = self.transport(now+1)
        self.assertNotEqual(ticket,revised)
        self.assertIn('Synthetic homework', self.receive(revised)[1]['title'])
        self.assertEqual(self.call(self.browser,'push/open',dict(id=revised))[1],dict(taskId='hw'))
        start,end,identity = push_schedule.windows({**task,'due':{'date':'2026-12-04'}}, push_schedule.DEFAULT_SCHEDULE)[0]
        self.assertEqual(datetime.fromtimestamp(start,push_schedule.TZ).hour,9)
        self.assertEqual(end-start,15*3600)
        self.assertEqual(identity,'2026-12-04')

    def test_merge_respects_already_displayed_window_even_if_other_id_survives(self):
        now = time.time()
        local = datetime.fromtimestamp(now, push_schedule.TZ)
        day, clock = (local+timedelta(minutes=20)).strftime('%Y-%m-%d %H:%M').split()
        base = dict(title='提交期末调研报告', status='not_started', plans=[], subtasks=[],
                    due=dict(date=day, time=clock, precision='datetime'))
        self.set_tasks([dict(base, id='first'), dict(base, id='second')])
        push.schedule(app.DB, self.config, now)
        ticket = self.transport(now)
        self.assertEqual(self.receive(ticket)[0], 200)
        self.assertEqual(self.receive(ticket, 'displayed')[0], 204)
        shown = self.call(self.browser, 'push/open', dict(id=ticket))[1]['taskId']
        keep = 'first' if shown == 'second' else 'second'
        code, saved = self.call(self.browser, f'tasks/{keep}/duplicates/merge',
                                 dict(owner=self.uid, operation_id='merge', generation=0, tasks_version=1, other_id=shown))
        self.assertEqual(code, 200, saved)
        push.schedule(app.DB, self.config, now+1)
        self.assertIsNone(self.transport(now+1))
        self.assertEqual(self.receive(ticket)[0], 204)
        # Undo restores independent delivery without deleting or changing old receipts.
        self.assertEqual(self.call(self.browser, f'tasks/{keep}/duplicates/undo',
            dict(owner=self.uid, operation_id='undo', generation=0, tasks_version=2,
                 decision_id=saved['decision_id']))[0], 200)
        push.schedule(app.DB, self.config, now+2)
        self.assertIsNotNone(self.transport(now+2))

    def test_date_only_provider_envelope_survives_a_morning_offline(self):
        morning = datetime(2026, 12, 4, 9, tzinfo=push_schedule.TZ)
        self.set_tasks([dict(id='today', title='Date-only homework', due={'date':'2026-12-04'}, status='not_started')])
        push.schedule(app.DB,self.config,morning.timestamp())
        with patch.object(web_push,'send',return_value=201) as send:
            push.deliver_one(app.DB,self.config,morning.timestamp())
        self.assertEqual(send.call_args.args[2], 15 * 3600)
        ticket = send.call_args.args[1]
        with push_clock(morning.timestamp()+2*3600):
            self.assertEqual(self.receive(ticket)[0],200)

    def save_schedule(self, **changes):
        values = dict(push_schedule.DEFAULT_SCHEDULE, owner=self.uid, version=0)
        return self.call(self.browser, 'push/schedule', {**values, **changes})

    def test_account_schedule_validation_conflict_and_idempotent_save(self):
        default = dict(push_schedule.DEFAULT_SCHEDULE, version=0)
        self.assertEqual(self.view()['reminderSchedule'], default)
        custom = dict(timedMinutes=[300,4320], dateDays=[0,3], dateTime='18:15')
        self.assertEqual(self.save_schedule(owner=self.b, **custom)[0], 409)
        self.assertEqual(self.call(self.client(), 'push/schedule', custom)[0], 401)
        with patch.dict(os.environ, {'NIUMA_PUSH_TEST_USERS':self.b}):
            status, saved = self.save_schedule(**custom)
        self.assertEqual(status, 200)
        self.assertEqual(saved, dict(timedMinutes=[4320,300], dateDays=[3,0], dateTime='18:15', version=1))
        self.assertEqual(self.save_schedule(**custom), (200, saved))
        self.assertEqual(self.view()['reminderSchedule'], saved)
        self.assertEqual(self.view(self.other, self.b)['reminderSchedule'], default)
        self.assertEqual(self.save_schedule(timedMinutes=[1])[0], 412)
        for invalid in [dict(timedMinutes=[False]), dict(timedMinutes=[0]), dict(timedMinutes=[43201]),
                        dict(timedMinutes=[60,60]), dict(timedMinutes=list(range(1,7))),
                        dict(dateDays=[-1]), dict(dateDays=[31]), dict(dateTime='24:00'),
                        dict(dateDays=[0.5]), dict(version=True)]:
            self.assertEqual(self.save_schedule(**{**custom, 'version':1, **invalid})[0], 400, invalid)
        self.assertEqual(self.view()['reminderSchedule'], saved)
        self.assertEqual(self.save_schedule(version=1, timedMinutes=[], dateDays=[])[1]['timedMinutes'], [])

    def test_timed_thresholds_each_deliver_once_and_late_device_only_gets_latest(self):
        self.assertEqual(self.save_schedule(timedMinutes=[4320,300])[0], 200)
        deadline = datetime(2026, 12, 4, 18, tzinfo=push_schedule.TZ).timestamp()
        self.set_tasks([dict(id='essay', title='Synthetic essay', status='doing', due=dict(date='2026-12-04', time='18:00'))])
        first, last = deadline - 3*86400, deadline - 5*3600
        snapshots = {}
        push.schedule(app.DB, self.config, first-1, snapshots)
        self.assertIsNone(self.transport(first-1))
        push.schedule(app.DB, self.config, first, snapshots)
        with patch.object(web_push, 'send', return_value=201) as send:
            push.deliver_one(app.DB, self.config, first)
        early = send.call_args.args[1]
        self.assertEqual(send.call_args.args[2], last-first)
        with push_clock(first):
            self.assertIn('2026-12-04 18:00', self.receive(early)[1]['body'])
            self.receive(early, 'displayed')
        push.schedule(app.DB, self.config, last-1, {})  # process restart
        self.assertIsNone(self.transport(last-1))
        second = self.client()
        self.login(second, 'a')
        late_device = self.bind(second, self.uid, subscription('late')[0])
        push.schedule(app.DB, self.config, last, snapshots)
        push.schedule(app.DB, self.config, last, {})
        with app.connection() as db:
            rows = db.execute('SELECT id,device_id FROM push_deliveries ORDER BY created').fetchall()
        self.assertEqual(len(rows), 3)
        self.assertEqual(sum(row['device_id'] == late_device for row in rows), 1)
        self.assertEqual({self.transport(last), self.transport(last)}, {row['id'] for row in rows} - {early})
        with push_clock(deadline):
            for row in rows:
                self.assertEqual(self.receive(row['id'], client=second if row['device_id']==late_device else self.browser)[0], 204)

    def test_date_only_custom_clock_days_and_pending_preference_change(self):
        self.assertEqual(self.save_schedule(dateDays=[3,0], dateTime='18:15')[0], 200)
        due = dict(date='2026-12-04')
        self.set_tasks([dict(id='lab', title='Synthetic lab', status='todo', due=due)])
        first = datetime(2026, 12, 1, 18, 15, tzinfo=push_schedule.TZ).timestamp()
        snapshots = {}
        push.schedule(app.DB, self.config, first-1, snapshots)
        self.assertIsNone(self.transport(first-1))
        push.schedule(app.DB, self.config, first, snapshots)
        early = self.transport(first)
        with push_clock(first):
            self.assertEqual(self.receive(early)[1]['body'], '2026-12-04 截止，点击查看任务。')
        self.assertEqual(self.save_schedule(version=1, dateDays=[0], dateTime='18:15')[0], 200)
        with push_clock(first+31):
            self.assertEqual(self.receive(early)[0], 204)
        self.assertIsNone(self.transport(first+90))
        last = first + 3*86400
        push.schedule(app.DB, self.config, last, snapshots)
        late = self.transport(last)
        self.assertIsNotNone(late)
        self.assertNotEqual(early, late)
        self.set_tasks([dict(id='lab', status='completed', due=due)])
        with push_clock(last+1):
            self.assertEqual(self.receive(late)[0], 204)

    def test_reactivated_threshold_preserves_click_target_and_retry_ticket(self):
        self.assertEqual(self.save_schedule(timedMinutes=[5,2])[0],200)
        deadline = datetime(2026, 12, 4, 18, tzinfo=push_schedule.TZ).timestamp()
        self.set_tasks([dict(id='hw', status='doing', due=dict(date='2026-12-04',time='18:00'))])
        snapshots = {}
        push.schedule(app.DB, self.config, deadline-300, snapshots)
        ticket = self.transport(deadline-300)
        with push_clock(deadline-299):
            self.assertEqual(self.receive(ticket)[0], 200)  # ACK lost after system call
        self.assertIsNone(self.transport(deadline-120))  # five-minute threshold is no longer active
        self.assertEqual(self.call(self.browser, 'push/open', dict(id=ticket))[1], dict(taskId='hw'))
        self.assertEqual(self.save_schedule(version=1, timedMinutes=[5])[0], 200)
        push.schedule(app.DB, self.config, deadline-119, snapshots)
        self.assertEqual(self.transport(deadline-119), ticket)
        with push.connection(app.DB) as db:
            self.assertEqual(db.execute('SELECT COUNT(*),MAX(attempts) FROM push_deliveries').fetchone()[:], (1,2))

    def test_legacy_displayed_default_does_not_repeat_after_adding_an_offset(self):
        now = datetime(2026, 12, 4, 17, 15, tzinfo=push_schedule.TZ).timestamp()
        self.set_tasks([dict(id='hw', status='doing', due=dict(date='2026-12-04', time='18:00'))])
        with app.connection() as db:
            db.execute("""INSERT INTO push_deliveries(id,user_id,device_id,task_id,due_key,state,created,expires,next_try)
                       VALUES(?,?,?,'hw','2026-12-04T18:00:00+08:00','displayed',?,?,?)""",
                       (secrets.token_urlsafe(18), self.uid, self.device, now-10, now+2700, now))
        self.assertEqual(self.save_schedule(timedMinutes=[4320,60])[0], 200)
        push.schedule(app.DB, self.config, now)
        self.assertIsNone(self.transport(now))

    def test_retry_after_acceptance_until_receipt_or_budget(self):
        ticket = self.sample()
        now = time.time()
        self.assertEqual(self.transport(now,503), ticket)
        self.assertEqual(self.view()['test']['state'],'queued')
        self.assertEqual(self.transport(now+16),ticket)
        self.assertEqual(self.view()['test']['state'],'accepted')
        self.assertIsNone(self.transport(now+30))
        self.assertEqual(self.transport(now+110),ticket)
        self.assertEqual(self.transport(now+295),ticket)
        self.assertIsNone(self.transport(now+299))
        with push_clock(now+305):
            self.assertEqual(self.view()['test']['state'],'unconfirmed')

    def test_device_scope_logout_session_expiry_and_switch(self):
        ticket = self.sample()
        self.transport(time.time())
        with app.connection() as db:
            db.execute('UPDATE sessions SET expires=0 WHERE user_id=?',(self.uid,))
        self.assertEqual(self.receive(ticket)[0],200)  # device consent outlives a closed page's login
        self.assertEqual(self.call(self.browser,'push/open',dict(id=ticket))[0],401)
        self.login(self.browser,'a')
        self.assertEqual(self.call(self.browser,'push/open',dict(id=ticket))[0],200)
        second = self.client()
        self.login(second,'a')
        self.bind(second,self.uid,subscription('second')[0])
        self.login(self.browser,'b')
        self.assertEqual(self.receive(ticket)[0],404)
        self.assertEqual(self.call(self.browser,'push/open',dict(id=ticket))[0],404)
        self.assertEqual(len(self.view(second,self.uid)['devices']),1)
        self.assertEqual(self.view(self.browser,self.b)['devices'],[])
        self.call(second,'auth/logout',{})
        self.assertEqual(self.call(second,'push/settings?owner='+self.uid)[0],401)

    def test_account_switch_before_first_device_cookie_arrives(self):
        ticket = self.sample()
        browser_jar = next(handler.cookiejar for handler in self.browser.handlers if hasattr(handler, 'cookiejar'))
        for cookie in list(browser_jar):
            if cookie.name.endswith('_push'):
                browser_jar.clear(cookie.domain, cookie.path, cookie.name)
        # A normal relogin on the same browser may renew the login token first.
        self.login(self.browser,'a')
        self.login(self.browser,'b')
        with app.connection() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM push_devices WHERE id=?',(self.device,)).fetchone())
            self.assertIsNone(db.execute('SELECT 1 FROM push_deliveries WHERE id=?',(ticket,)).fetchone())

    def test_remote_unbind_and_expired_subscription(self):
        ticket = self.sample()
        self.assertEqual(self.transport(time.time(),410),ticket)
        state = self.view()
        self.assertTrue(state['expired'])
        self.assertEqual(state['test'],dict(id=ticket,state='failed'))
        self.assertEqual(state['devices'],[])
        self.device = self.bind(self.browser,self.uid,subscription('new')[0])
        self.assertFalse(self.view()['expired'])
        another = self.client()
        self.login(another,'a')
        self.assertIsNone(self.view(another)['devices'][0]['endpointHash'])
        self.call(another,'push/unbind',dict(owner=self.uid,deviceId=self.device))
        self.assertEqual(self.view()['devices'],[])

    def test_expiration_of_replaced_subscription_preserves_new_device(self):
        ticket = self.sample()
        new = subscription('replacement')[0]
        def renewed(*args):
            self.assertEqual(self.call(self.browser,'push/renew',dict(oldEndpoint=self.sub['endpoint'],
                    publicKey=self.config[1],subscription=new))[0],200)
            return 410
        with patch.object(web_push,'send',side_effect=renewed):
            push.deliver_one(app.DB,self.config,time.time())
        self.assertEqual(self.view()['test']['state'],'queued')
        self.assertEqual(self.transport(time.time()),ticket)

    def test_encrypted_provider_request_contains_only_ticket(self):
        ticket = secrets.token_urlsafe(18)
        sent = requests.Response()
        sent.status_code = 201
        with patch.object(requests.Session,'request',return_value=sent) as request:
            self.assertEqual(web_push.send(self.sub,ticket,30 * 86400,self.config),201)
        args = request.call_args.kwargs
        self.assertFalse(args['allow_redirects'])
        self.assertIn('vapid ', args['headers']['authorization'])
        self.assertEqual(args['headers']['content-encoding'],'aes128gcm')
        self.assertEqual(int(args['headers']['ttl']), 28 * 86400)
        self.assertEqual(json.loads(http_ece.decrypt(args['data'],private_key=self.private,auth_secret=self.auth,
                                                    version='aes128gcm')), {'id':ticket})

    def test_configuration_and_provider_boundaries(self):
        with patch.dict(os.environ,{'NIUMA_PUSH_TEST_USERS':self.b}):
            self.assertEqual(self.view()['service'],'test_account_required')
            self.assertEqual(self.call(self.browser,'push/test',dict(owner=self.uid,deviceId=self.device))[0],503)
        with patch.dict(os.environ,{'NIUMA_VAPID_PRIVATE_KEY':'invalid'}):
            self.assertEqual(self.view()['service'],'unconfigured')
            self.assertIsNone(self.view()['publicKey'])
        for address in ['http://fcm.googleapis.com/fcm/send/sample','https://example.test/push','https://fcm.googleapis.com:8443/sample']:
            with self.assertRaises(ValueError):
                web_push.subscription({**self.sub,'endpoint':address})
        with tempfile.TemporaryDirectory() as temp:
            profiles=Path(temp)
            folder=environments.initialize('test',profiles)
            (folder/'.env.push').unlink()
            config=environments.read_config('test',profiles)[1]
            local=environments.local_environment('test',folder,config)
            self.assertNotIn('NIUMA_VAPID_PRIVATE_KEY',local)
            (folder/'.env.push').write_text('NIUMA_PUSH_ENABLED=1\nNIUMA_VAPID_SUBJECT=mailto:test@example.org\n')
            self.assertEqual(environments.local_environment('test',folder,config)['NIUMA_PUSH_ENABLED'],'1')


if __name__ == '__main__':
    unittest.main()
