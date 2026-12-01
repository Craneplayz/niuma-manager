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
import web_push

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / 'contracts/schemas/system-push.schema.json').read_text())
PASSWORD = 'Synthetic-test-only-232'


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

    def test_assignment_window_and_saved_state_at_receive(self):
        local = datetime.now(push.TZ)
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
        start,end,identity = push.window({**task,'due':{'date':'2026-12-04'}})
        self.assertEqual(datetime.fromtimestamp(start,push.TZ).hour,9)
        self.assertEqual(end-start,15*3600)
        self.assertEqual(identity,'2026-12-04')

    def test_date_only_provider_envelope_survives_a_morning_offline(self):
        morning = datetime(2026, 12, 4, 9, tzinfo=push.TZ)
        self.set_tasks([dict(id='today', title='Date-only homework', due={'date':'2026-12-04'}, status='not_started')])
        push.schedule(app.DB,self.config,morning.timestamp())
        with patch.object(web_push,'send',return_value=201) as send:
            push.deliver_one(app.DB,self.config,morning.timestamp())
        self.assertEqual(send.call_args.args[2], 15 * 3600)
        ticket = send.call_args.args[1]
        with patch.object(push.time,'time',return_value=morning.timestamp()+2*3600):
            self.assertEqual(self.receive(ticket)[0],200)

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
        with patch.object(push.time,'time',return_value=now+305):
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
            self.assertEqual(web_push.send(self.sub,ticket,30,self.config),201)
        args = request.call_args.kwargs
        self.assertFalse(args['allow_redirects'])
        self.assertIn('vapid ', args['headers']['authorization'])
        self.assertEqual(args['headers']['content-encoding'],'aes128gcm')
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
