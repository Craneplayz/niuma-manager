"""Opt-in Linux smoke test for host Nginx TLS, both Caddy listeners and a real API."""
import base64
import http.client
import json
import os
import plistlib
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

DEPLOY = Path(__file__).resolve().parent / 'deploy'
IMAGES = ('NIUMA_CONTAINER_TEST_API', 'NIUMA_CONTAINER_TEST_WEB_IP')


@unittest.skipUnless(all(shutil.which(cmd) for cmd in ('nginx', 'openssl', 'docker'))
                     and all(os.environ.get(key) for key in IMAGES),
                     'Requires Nginx, OpenSSL, Docker Compose and explicit test images')
class CalendarIngressTests(unittest.TestCase):
    def compose(self, *args, stdin=None):
        return subprocess.run([*self.stack, *args], input=stdin, env=self.env, capture_output=True,
                              text=True, check=True, timeout=120).stdout

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host = os.environ.get('NIUMA_TEST_INGRESS_HOST', 'calendar.example.test')
        self.assertRegex(self.host, r'\A[a-z0-9.-]+\Z')
        self.origin = 'https://' + self.host
        project = 'niuma-calendar-' + secrets.token_hex(8)
        empty = self.tmp / 'empty.env'
        empty.touch()
        self.env = dict(os.environ, APP_ORIGIN=self.origin + ' http://192.0.2.1:1331',
                        API_IMAGE=os.environ[IMAGES[0]], WEB_IMAGE=os.environ[IMAGES[1]],
                        HTTP_PORT='127.0.0.1:', NIUMA_TLS_INGRESS_PORT='0', NIUMA_ENVIRONMENT='test',
                        NIUMA_DATA_VOLUME=project + '-data', NIUMA_DATA_VOLUME_EXTERNAL='false',
                        NIUMA_MODEL_ENV_FILE=str(empty), NIUMA_MAIL_ENV_FILE=str(empty),
                        NIUMA_BACKGROUND_RECOVERY='0', NIUMA_ENABLE_SCHEDULED_SYNC='0',
                        NIUMA_ADOPT_EXISTING_DATA='0')
        # Keep the shared network namespace up when the API exits for the Caddy 502 check.
        override = self.tmp / 'fixture.json'
        override.write_text(json.dumps({'services': {'api': {'command': ['sh', '-c',
            'python server/app.py & echo $$! > /tmp/test-api.pid; wait; exec sleep 120']}}}))
        self.stack = ['docker', 'compose', '--project-name', project, '--env-file', str(empty),
                      '-f', str(DEPLOY / 'compose.ip.yaml'), '-f', str(DEPLOY / 'compose.tls-ingress.yaml'),
                      '-f', str(override)]
        ports = json.loads(self.compose('config', '--format', 'json'))['services']['api']['ports']
        self.assertCountEqual([(p['target'], p.get('host_ip')) for p in ports],
                              [(1331, '127.0.0.1'), (1333, '127.0.0.1')])
        self.addCleanup(self.compose, 'down', '--volumes', '--timeout', '2')
        self.compose('up', '-d', '--no-build', '--pull', 'never', '--wait')
        self.public_port = self.published_port(1331)
        self.ingress_port = self.published_port(1333)
        self.start_nginx()

    def published_port(self, target):
        host, port = self.compose('port', 'api', str(target)).strip().rsplit(':', 1)
        self.assertEqual(host, '127.0.0.1')
        return int(port)

    def start_nginx(self):
        cert, key = self.tmp / 'site.crt', self.tmp / 'site.key'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=' + self.host, '-addext', 'subjectAltName=DNS:' + self.host,
                        '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
        self.tls = ssl.create_default_context(cafile=str(cert))
        # Relocate only the production upstream port and log destination into this test.
        http_config = (DEPLOY / 'nginx/niuma-http.conf').read_text().replace(
            '127.0.0.1:14333', f'127.0.0.1:{self.ingress_port}')
        logs = (DEPLOY / 'nginx/niuma-server-logs.conf').read_text().replace('/var/log/nginx/', str(self.tmp) + '/')
        (self.tmp / 'site-logs.conf').write_text(logs)
        config = self.tmp / 'nginx.conf'
        with socket.socket() as https, socket.socket() as redirect:
            for listener in (https, redirect):
                listener.bind(('127.0.0.1', 0))
            self.https_port, self.redirect_port = https.getsockname()[1], redirect.getsockname()[1]
            config.write_text(f"""
pid {self.tmp}/nginx.pid;
error_log {self.tmp}/error.log info;
events {{}}
http {{
    client_body_temp_path {self.tmp}/client;
    proxy_temp_path {self.tmp}/proxy;
    fastcgi_temp_path {self.tmp}/fastcgi;
    uwsgi_temp_path {self.tmp}/uwsgi;
    scgi_temp_path {self.tmp}/scgi;
    access_log {self.tmp}/inherited-access.log combined;
    {http_config}
    server {{
        listen 127.0.0.1:{self.redirect_port};
        server_name {self.host};
        include {self.tmp}/site-logs.conf;
        return 301 https://$host$request_uri;
    }}
    server {{
        listen 127.0.0.1:{self.https_port} ssl;
        server_name {self.host};
        ssl_certificate {cert};
        ssl_certificate_key {key};
        include {self.tmp}/site-logs.conf;
        location / {{
            proxy_pass http://niuma_tls_ingress;
            proxy_set_header Host $host;
            proxy_set_header X-Forwarded-Proto $scheme;
        }}
    }}
}}
""")
            self.nginx_args = ['nginx', '-p', str(self.tmp), '-c', str(config), '-e', str(self.tmp / 'startup.log')]
            subprocess.run([*self.nginx_args, '-t'], check=True, capture_output=True)
        self.nginx = subprocess.Popen([*self.nginx_args, '-g', 'daemon off;'])
        self.addCleanup(self.stop_nginx)
        for _ in range(100):
            if self.nginx.poll() is not None:
                self.fail('Isolated Nginx exited during startup')
            try:
                self.request('/api/health')
                return
            except ConnectionRefusedError:
                time.sleep(0.05)
        self.fail('Isolated TLS listener did not start')

    def stop_nginx(self):
        self.nginx.terminate()
        self.nginx.wait(timeout=10)

    def request(self, path, method='GET', *, data=None, headers=None, port=None, status=200):
        # Always dial loopback. Even a public test hostname is used only as SNI and Host.
        port = port or self.https_port
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=8)
        try:
            conn.connect()
            if port == self.https_port:
                conn.sock = self.tls.wrap_socket(conn.sock, server_hostname=self.host)
            headers = {'Host': self.host, **(headers or {})}
            if isinstance(data, dict):
                headers['Content-Type'] = 'application/json'
                data = json.dumps(data).encode()
            conn.request(method, path, body=data, headers=headers)
            response = conn.getresponse()
            self.assertEqual(response.status, status, method)
            return response.read(), response.headers
        finally:
            conn.close()

    def test_https_calendar_and_log_privacy(self):
        body, _ = self.request('/api/version')
        version = json.loads(body)
        self.assertEqual(version['environment'], 'test')
        self.assertIs(version['source_dirty'], False)
        for service in ('api', 'web'):
            cid = self.compose('ps', '-q', service).strip()
            revision = subprocess.check_output(['docker', 'inspect', '-f',
                '{{index .Config.Labels "org.opencontainers.image.revision"}}', cid], text=True).strip()
            self.assertRegex(revision, r'\A[0-9a-f]{40}\Z')
            self.assertEqual(version['revision'], revision)

        account = dict(email='ingress@calendar.test', password=secrets.token_urlsafe(24), name='入口验收')
        self.compose('exec', '-T', 'api', 'python', 'server/dev_accounts.py', 'test', stdin=json.dumps(account))
        body, login = self.request('/api/auth/login', 'POST', data=account, headers={'Origin': self.origin})
        owner = json.loads(body)['user']['id']
        session = {'Cookie': login['Set-Cookie'].split(';')[0], 'Origin': self.origin}
        settings = '/api/phone-calendar?owner=' + owner
        example = DEPLOY.parents[1] / 'contracts/examples/phone-calendar-v01.json'
        task = next(t for t in json.loads(example.read_text())['tasks'] if t['id'] == 'essay')
        self.request('/api/data/tasks', 'PUT', data=dict(version=0, value=[task]), headers=session)
        dav = json.loads(self.request(settings, 'POST', data={'kind': 'dav'}, headers=session, status=201)[0])
        feed = json.loads(self.request(settings, 'POST', data={'kind': 'feed'}, headers=session, status=201)[0])
        self.assertEqual(dav['server'], self.origin + '/api/caldav/')
        profile, profile_headers = self.request(dav['profile'], headers=session)
        self.assertEqual(profile_headers.get_content_type(), 'application/x-apple-aspen-config')
        payload, = plistlib.loads(profile)['PayloadContent']
        self.assertEqual(payload['CalDAVHostName'], self.host)
        self.assertIs(payload['CalDAVUseSSL'], True)
        self.assertEqual(payload['CalDAVUsername'], dav['username'])
        self.assertNotIn('CalDAVPassword', payload)
        self.assertEqual(urlsplit(feed['url']).netloc, self.host)
        path = urlsplit(feed['url']).path
        token = Path(path).stem
        self.assertTrue(re.fullmatch(r'[A-Za-z0-9_-]{43}', token), 'Unexpected subscription path')
        body, cache = self.request(path)
        self.assertIn(b'DTSTART;VALUE=DATE:20270118', body)
        self.request(path, headers={'If-None-Match': cache['ETag']}, status=304)

        basic = base64.b64encode(f"{dav['username']}:{dav['password']}".encode()).decode()
        auth = {'Authorization': 'Basic ' + basic}
        root = '/api/caldav/'
        self.assertIn('calendar-access', self.request(root, 'OPTIONS')[1]['DAV'])
        self.request(root, 'OPTIONS', headers={'Host': 'unlisted.example.test'}, status=403)
        props = b'<D:propfind xmlns:D="DAV:"><D:prop><D:current-user-principal/></D:prop></D:propfind>'
        body, _ = self.request(root, 'PROPFIND', data=props, headers={**auth, 'Depth': '0'}, status=207)
        principal = ElementTree.fromstring(body).findtext('.//{DAV:}current-user-principal/{DAV:}href')
        self.assertEqual(payload['CalDAVPrincipalURL'], self.origin + principal)
        body, _ = self.request(principal + 'assignments/', 'PROPFIND', headers={**auth, 'Depth': '1'}, status=207)
        event = next(h.text for h in ElementTree.fromstring(body).iter('{DAV:}href') if h.text.endswith('.ics'))
        task['due']['date'] = '2027-01-21'
        self.request('/api/data/tasks', 'PUT', data=dict(version=1, value=[task]), headers=session)
        card, resource = self.request(event, headers=auth)
        self.assertIn(b'DTSTART;VALUE=DATE:20270121', card)
        self.assertIn(b'DTSTART;VALUE=DATE:20270121', self.request(path)[0])
        edited = card.replace(b'DTSTART;VALUE=DATE:20270121', b'DTSTART;VALUE=DATE:20270123')
        match = {**auth, 'If-Match': resource['ETag'], 'Content-Type': 'text/calendar'}
        self.request(event, 'PUT', data=edited, headers=match, status=204)
        self.request(event, 'PUT', data=edited, headers=match, status=412)
        tasks = json.loads(self.request('/api/workspace', headers=session)[0])['tasks']
        self.assertEqual(tasks['value'][0]['due'], dict(date='2027-01-23', precision='date'))
        for resource_path, headers in [(event, auth), (path, {})]:
            self.assertIn(b'DTSTART;VALUE=DATE:20270123', self.request(resource_path, headers=headers)[0])

        public = '192.0.2.1:1331'
        http_headers = {**session, 'Host': public, 'Origin': 'http://' + public, 'X-Forwarded-Proto': 'https'}
        # Use the allowed HTTPS Host too, so origin matching alone cannot mask a misrouted listener.
        claimed_https = {**session, 'X-Forwarded-Proto': 'https', 'X-Niuma-Calendar-Scheme': 'https'}
        for cleartext in (http_headers, claimed_https):
            for kind in ('feed', 'dav'):
                self.request(settings, 'POST', data={'kind': kind}, headers=cleartext, port=self.public_port, status=403)
            self.request(path, headers=cleartext, port=self.public_port, status=403)
        self.request('/api/health', port=self.ingress_port, status=403)
        redirect_path = path + '?view=calendar'
        _, redirect = self.request(redirect_path, headers={'Referer': feed['url']}, port=self.redirect_port, status=301)
        self.assertTrue(redirect['Location'] == self.origin + redirect_path, 'HTTP redirect lost the path or query')
        for credential in (feed, dav):
            self.request('/api/phone-calendar/revoke?owner=' + owner, 'POST', data={'id': credential['id']}, headers=session)
        self.request(path, status=404)
        self.request(event, headers=auth, status=401)

        ops = self.compose('exec', '-T', 'api', 'python', '-c',
            'import sqlite3; print("\\n".join(sqlite3.connect("/data/niuma.sqlite3.operations.sqlite3").iterdump()))')
        self.assertTrue('calendar.protocol' in ops, 'Missing application protocol events')
        self.compose('exec', '-T', 'api', 'sh', '-c', 'pid=$(cat /tmp/test-api.pid); kill -TERM "$pid"; while kill -0 "$pid" 2>/dev/null; do sleep 0.1; done')
        referer = {'Referer': feed['url']}
        self.request(path, headers=referer, status=502)  # Caddy cannot reach the API.
        self.request('/api/health', headers=referer, status=502)
        self.compose('stop', '--timeout', '2', 'web')
        self.request(path, headers=referer, status=502)  # Nginx cannot reach Caddy.
        web_log = self.compose('logs', '--no-color', 'web')
        self.assertTrue('/api/calendar/redacted' in web_log, 'Caddy did not report a redacted upstream error')
        access = (self.tmp / 'access.log').read_text()
        for record in ('http GET phone-calendar 301', 'https GET phone-calendar 200', 'https GET phone-calendar 502'):
            self.assertTrue(record in access, 'Missing safe access record: ' + record)
        api_log = self.compose('logs', '--no-color', 'api')
        self.assertTrue('calendar.protocol' in api_log, 'Missing API request records')
        logs = {'Caddy': web_log, 'API': api_log, 'operations': ops,
                **{p.name: p.read_text() for p in self.tmp.glob('*.log')}}
        for name, content in logs.items():
            for secret in (token, dav['password'], basic, session['Cookie'].split('=', 1)[1]):
                self.assertFalse(secret in content, f'Credential found in {name}')


if __name__ == '__main__':
    unittest.main()
