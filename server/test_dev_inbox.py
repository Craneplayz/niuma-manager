"""Disposable HTTP + private Unix-socket delivery, without SMTP or test-only auth."""
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import socket
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

import app
import dev_inbox
import email_verification as verification
import manage_environment as manager
import test_email_verification as fixtures


CONTRACTS = Path(__file__).parents[1] / 'contracts'
MESSAGES = Draft202012Validator(json.loads((CONTRACTS / 'schemas/dev-inbox-v0.1.schema.json').read_text()))


class GuardTests(unittest.TestCase):
    def test_private_response_schema(self):
        sample = json.loads((CONTRACTS / 'examples/dev-inbox-v01.json').read_text())
        MESSAGES.validate(sample)
        for change in [dict(email='user@example.com'), dict(code=1234), dict(challengeId='not-for-this-view')]:
            self.assertFalse(MESSAGES.is_valid(dict(messages=[dict(sample['messages'][0], **change)])))

    def test_only_explicit_development_on_loopback_can_start(self):
        for values in ({}, {'NIUMA_ENVIRONMENT': 'production'}, {'NIUMA_ENVIRONMENT': 'test'},
                       {'NIUMA_ENVIRONMENT': 'development', 'NIUMA_HOST': '0.0.0.0'},
                       {'NIUMA_ENVIRONMENT': 'development', 'NIUMA_TRUST_PROXY_CLIENT_IP': '1'}):
            with self.subTest(values=values), patch.dict(os.environ, values, clear=True):
                with self.assertRaises(ValueError):
                    dev_inbox.Inbox(None)
                with self.assertRaises(SystemExit):
                    dev_inbox.main()

    def test_manager_rejects_other_commands_before_reading_profiles(self):
        for command, name in [('api', 'production'), ('local', 'test'), ('up', 'development'),
                              ('web', 'development'), ('test-account', 'development')]:
            with self.subTest(command=command, name=name), patch.object(manager, 'read_config') as read, \
                    redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                manager.main([command, name, '--dev-inbox'])
            read.assert_not_called()

    @unittest.skipUnless(os.name == 'posix' and hasattr(socket, 'AF_UNIX'), 'requires private Unix sockets')
    def test_manager_selects_source_launcher_without_mail_credentials_only_when_requested(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        manager.initialize('development', folder)
        inherited = dict(NIUMA_MAIL_PASSWORD='must-not-inherit', NIUMA_ENABLE_DEV_INBOX='1')
        read = manager.read_config
        self.enterContext(patch.dict(os.environ, inherited))
        self.enterContext(patch.object(manager, 'read_config', side_effect=lambda name, **kw: read(name, folder, **kw)))
        self.enterContext(patch.object(manager, 'source_identity', return_value=('a'*40, False)))
        launch = self.enterContext(patch.object(manager.subprocess, 'call', return_value=0))
        self.assertEqual(manager.main(['api', 'development']), 0)
        self.assertEqual(Path(launch.call_args.args[0][-1]).name, 'app.py')
        self.assertNotIn('NIUMA_ENABLE_DEV_INBOX', launch.call_args.kwargs['env'])
        with patch.object(manager, 'read_mail_config', side_effect=AssertionError('unneeded credentials')):
            self.assertEqual(manager.main(['api', 'development', '--dev-inbox']), 0)
            self.assertEqual(Path(launch.call_args.args[0][-1]).name, 'dev_inbox.py')
            env = launch.call_args.kwargs['env']
            self.assertFalse(manager.MAIL_KEYS.intersection(env))
            self.assertEqual((env['NIUMA_HOST'], env['NIUMA_ENVIRONMENT']), ('127.0.0.1', 'development'))
            self.assertNotIn('NIUMA_STUB_MODEL', env)
            self.assertEqual(manager.main(['api', 'development', '--dev-inbox', '--stub-model']), 0)
            self.assertEqual(Path(launch.call_args.args[0][-1]).name, 'dev_inbox.py')
            combined = launch.call_args.kwargs['env']
            self.assertEqual(combined['NIUMA_STUB_MODEL'], '1')
            self.assertFalse(manager.MAIL_KEYS.intersection(combined))
            with patch.object(manager, 'local_servers', return_value=0) as both:
                self.assertEqual(manager.main(['local', 'development', '--dev-inbox']), 0)
                self.assertTrue(both.call_args.kwargs['dev_inbox'])
                self.assertEqual(manager.main(['local', 'development', '--stub-model', '--dev-inbox']), 0)
                self.assertEqual(both.call_args.kwargs, dict(dev_inbox=True, stub_model=True))

    def test_source_only_modules_are_filtered_from_the_image(self):
        rules = (Path(__file__).parent / 'deploy/Dockerfile.dockerignore').read_text().splitlines()
        for name in ('server/dev_inbox.py', 'server/test_dev_inbox.py'):
            self.assertIn(name, rules)
            self.assertGreater(rules.index(name), rules.index('!server/**'))


@unittest.skipUnless(os.name == 'posix' and hasattr(socket, 'AF_UNIX'), 'requires private Unix sockets')
class DevelopmentInboxTests(unittest.TestCase):
    # Use the existing HTTP driver, including public response Schema checks.
    call = fixtures.EmailVerificationTests.call
    legacy = fixtures.EmailVerificationTests.legacy
    new_client = fixtures.EmailVerificationTests.new_client
    register = fixtures.EmailVerificationTests.register
    close_server = fixtures.EmailVerificationTests.close_server

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / 'accounts.sqlite3'
        self.enterContext(patch.dict(os.environ, NIUMA_ENVIRONMENT='development', NIUMA_HOST='127.0.0.1',
            NIUMA_COOKIE_SECURE='0', NIUMA_TRUST_PROXY_CLIENT_IP='0', NIUMA_ENABLE_WECHAT='0'))
        self.enterContext(patch.object(app, 'DB', self.path))
        for name in ('configured', 'send_verification'):
            method = self.enterContext(patch.object(verification.mail_delivery, name, side_effect=AssertionError(name)))
            self.addCleanup(method.assert_not_called)
        app.initialize(recover=False)
        self.inbox, self.socket_path = self.enterContext(dev_inbox.listen(app.connection))
        self.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        self.server.verification_inbox = self.inbox
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.base = 'http://127.0.0.1:' + str(self.server.server_port)
        self.client = self.new_client()

    def messages(self):
        connection = HTTPConnection('localhost', timeout=3)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
            stream.settimeout(3)
            stream.connect(str(self.socket_path))
            connection.sock = stream
            connection.request('GET', '/messages')
            with connection.getresponse() as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader('Cache-Control'), 'no-store')
                result = json.load(response)
                MESSAGES.validate(result)
                return result['messages']

    def send(self, email='new@example.test', purpose='register'):
        status, receipt, _ = self.call('/auth/email-code', dict(email=email, purpose=purpose))
        self.assertEqual(status, 200)
        self.assertEqual(set(receipt), {'challengeId', 'retryAfter', 'expiresIn'})
        self.assertEqual((receipt['retryAfter'], receipt['expiresIn']), (60, 600))
        return receipt['challengeId']

    def test_registration_and_password_reset_revoke_old_sessions_and_do_not_leak_codes(self):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(verification.secrets, 'randbelow', return_value=1234):
            challenge = self.send(' NEW@Ｅxample。TEST ')
            message, = self.messages()
            self.assertEqual((message['email'], message['purpose'], message['code']), ('new@example.test','register','001234'))
            self.assertEqual(self.messages(), [message])  # reading does not consume
            with app.connection() as db:
                row = db.execute('SELECT code_hash,status FROM email_challenges WHERE id=?', (challenge,)).fetchone()
                self.assertEqual(row['status'], 'active')
                self.assertEqual(len(row['code_hash']), 64)
                self.assertNotIn("'001234'", '\n'.join(db.iterdump()))
            self.assertEqual(self.register(challenge_id=challenge, code=message['code'])[0], 200)
        self.assertNotRegex(output.getvalue(), r'(?<![0-9a-f])001234(?![0-9a-f])')
        self.assertEqual(self.messages(), [])
        self.assertEqual(self.call('/auth/me')[0], 200)
        other = self.new_client()
        credentials = dict(email=message['email'], password='Synthetic-2026!')
        self.assertEqual(self.call('/auth/login', credentials, other)[0], 200)
        with patch.object(verification.time, 'time', return_value=time.time()+61):
            challenge = self.send(purpose='reset_password')
            reset, = self.messages()
            self.assertEqual(reset['purpose'], 'reset_password')
            body = dict(email=reset['email'], challengeId=challenge, code=reset['code'], newPassword='New-synthetic-2026!')
            result = self.call('/auth/reset-password', body, self.new_client())
            self.assertEqual(result[:2], (200, {'reset': True}))
            fixtures.check_response('resetPasswordResponse', result[1])
            self.assertEqual(self.messages(), [])
            self.assertEqual(self.call('/auth/reset-password', body)[0], 400)
        for client in (other, self.client):
            self.assertEqual(self.call('/auth/me', client=client)[0], 401)
        self.assertEqual(self.call('/auth/login', credentials)[0], 401)
        self.assertEqual(self.call('/auth/login', dict(credentials, password=body['newPassword']))[0], 200)

    def test_legacy_verification_and_ineligible_recovery(self):
        uid = self.legacy()
        self.send('unknown@example.test', 'reset_password')
        self.send('old@example.test', 'reset_password')
        self.assertEqual(self.messages(), [])
        with patch.object(verification.time, 'time', return_value=time.time()+61):
            identity = self.send('ignored@example.test', 'verify_email')
            message, = self.messages()
            self.assertEqual((message['email'], message['purpose']), ('old@example.test', 'verify_email'))
            body = dict(challengeId=identity, code=message['code'])
            self.assertEqual(self.call('/auth/verify-email', body, self.new_client())[0], 401)
            status, result, _ = self.call('/auth/verify-email', body)
            self.assertEqual((status, result['user']['id'], result['user']['emailVerified']), (200, uid, True))
            self.assertEqual(self.call('/auth/verify-email', body)[0], 409)
            self.assertEqual(self.messages(), [])

    def test_send_limits_replacement_failed_guesses_and_expiry(self):
        now = time.time()
        first = self.send()
        original, = self.messages()
        status, error, headers = self.call('/auth/email-code', dict(email=original['email'], purpose='register'))
        self.assertEqual((status, error['code']), (429, 'email_code_rate_limited'))
        self.assertEqual(headers['Retry-After'], str(error['retryAfter']))
        with patch.object(verification.time, 'time', return_value=now+61):
            second = self.send()
            replacement, = self.messages()
            self.assertNotEqual(first, second)
            self.assertEqual(self.register(challenge_id=first, code=original['code'])[0], 400)
            wrong = '000000' if replacement['code'] != '000000' else '111111'
            for _ in range(5):
                self.assertEqual(self.register(challenge_id=second, code=wrong)[1]['code'], 'email_code_invalid')
            self.assertEqual(self.messages(), [])
            self.assertEqual(self.register(challenge_id=second, code=replacement['code'])[0], 400)
        with patch.object(verification.time, 'time', return_value=now+122):
            third = self.send()
            expiring, = self.messages()
        with patch.object(verification.time, 'time', return_value=expiring['expiresAt']):
            self.assertEqual(self.messages(), [])
            self.assertEqual(self.register(challenge_id=third, code=expiring['code'])[1]['code'], 'email_code_expired')

    def test_private_socket_only_and_real_domains_are_rejected_without_delivery(self):
        self.assertEqual(stat.S_IMODE(self.socket_path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.socket_path.stat().st_mode), 0o600)
        for address in ('student@example.com', 'student@example.test.com', 'student@mytest.org'):
            for purpose in ('register', 'reset_password'):
                status, error, _ = self.call('/auth/email-code', dict(email=address, purpose=purpose))
                self.assertEqual((status, error['code']), (400, 'email_invalid'))
        self.legacy('old@example.com')
        self.assertEqual(self.call('/auth/email-code', dict(purpose='verify_email', email='other@site.test'))[0], 400)
        self.assertEqual(self.messages(), [])
        self.send()
        self.assertEqual(self.call('/messages')[0], 404)
        self.assertEqual(self.call('/auth/me')[0], 200)
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM email_challenges').fetchone()[0], 1)
        with dev_inbox.listen(app.connection) as (second, path):
            self.assertEqual(second.messages(), [])
        self.assertFalse(path.exists())
        self.assertEqual(len(self.messages()), 1)
