"""Source-only development launcher. The inbox has no TCP or browser route."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import shlex
import signal
import socketserver
import sqlite3
import tempfile
import threading
import time

import email_verification as verification
import mail_delivery
import runtime_environment


def local_development():
    return (runtime_environment.managed() and runtime_environment.environment() == 'development'
            and os.environ.get('NIUMA_HOST', '127.0.0.1') == '127.0.0.1'
            and os.environ.get('NIUMA_TRUST_PROXY_CLIENT_IP', '0') == '0')


class Inbox:
    """Only live challenge IDs and short-lived codes are held by this API process."""
    def __init__(self, connection):
        if not local_development():
            raise ValueError('The local inbox requires explicit development on 127.0.0.1 without a proxy.')
        self.connection = connection
        self._lock = threading.Lock()
        self._codes = {}
        self._closed = False

    def check_recipient(self, email):
        if not local_development() or self._closed:
            raise verification.VerificationError(503, 'email_not_configured', '本地验证码收件箱不可用')
        if not email.endswith('.test'):
            raise verification.VerificationError(400, 'email_invalid', '本地验证码收件箱只接受 .test 测试邮箱')

    def deliver(self, identity, code, expires_at):
        with self._lock:
            if not local_development() or self._closed:
                raise mail_delivery.DeliveryError()
            self._codes[identity] = (code, expires_at)

    def expire(self):
        now = time.time()
        with self._lock:
            self._codes = {key: pair for key, pair in self._codes.items() if pair[1] > now}

    def messages(self):
        self.expire()
        with self._lock:
            codes = self._codes.copy()
        if not codes or not local_development():
            return []
        # The normal challenge table decides eligibility even across resends,
        # withdrawal, failed guesses and concurrent requests. Never store a
        # second copy of the recipient or use a code to look up an account.
        with self.connection() as db:
            rows = db.execute("""SELECT id,email,purpose,expires_at,status FROM email_challenges
                WHERE id IN (SELECT value FROM json_each(?)) AND status IN ('active','pending')
                  AND expires_at>? AND attempts<? ORDER BY created_at DESC,rowid DESC""",
                (json.dumps(list(codes)), time.time(), verification.MAX_ATTEMPTS)).fetchall()
        # A send can still be between the pending and active commits.
        with self._lock:
            for stale in codes.keys() - {row['id'] for row in rows}:
                self._codes.pop(stale, None)
        return [dict(email=row['email'], purpose=row['purpose'], code=codes[row['id']][0],
                     expiresAt=row['expires_at']) for row in rows
                if row['status'] == 'active' and row['email'].endswith('.test') and row['expires_at'] > time.time()]

    def close(self):
        with self._lock:
            self._closed = True
            self._codes.clear()


class _Reader(BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != '/messages' or not local_development():
            return self.send_error(404)
        try:
            messages = self.server.inbox.messages()
        except sqlite3.Error:
            return self.send_error(503)
        data = json.dumps(dict(messages=messages), ensure_ascii=False, indent=2).encode() + b'\n'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def listen(connection):
    inbox = Inbox(connection)
    if os.name != 'posix' or not hasattr(socketserver, 'UnixStreamServer'):
        raise ValueError('The local inbox needs a private Unix socket on macOS or Linux.')

    class Server(socketserver.UnixStreamServer):
        def service_actions(self):
            self.inbox.expire()

    # mkdtemp creates the directory with mode 0700 before the socket is bound.
    with tempfile.TemporaryDirectory(prefix='niuma-inbox-') as folder:
        path = Path(folder) / 'inbox.sock'
        with Server(str(path), _Reader) as server:
            path.chmod(0o600)
            server.inbox = inbox
            thread = threading.Thread(target=server.serve_forever, args=(0.2,), daemon=True)
            thread.start()
            try:
                yield inbox, path
            finally:
                inbox.close()
                server.shutdown()
                thread.join()


def main():
    if not local_development():
        raise SystemExit('The inbox requires NIUMA_ENVIRONMENT=development and a loopback-only API.')
    import app

    def stop(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    with listen(app.connection) as (inbox, path):
        print("本机 .test 验证码收件箱（另开终端执行）", flush=True)
        print("curl -q --noproxy '*' --unix-socket " + shlex.quote(str(path)) + " http://localhost/messages", flush=True)
        app.serve(verification_inbox=inbox)


if __name__ == '__main__':
    main()
