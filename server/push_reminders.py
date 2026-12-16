"""Account-scoped device grants and durable assignment reminders."""
from datetime import datetime
import hashlib
import json
import os
import re
import secrets
import threading
import time
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, urlsplit

import push_schedule
import runtime_environment
import web_push
from source_jobs import connection

WAKE = threading.Event()
TOKEN = re.compile(r'[A-Za-z0-9_-]{24}')


def initialize(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS push_devices(
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, browser_key TEXT NOT NULL UNIQUE,
            endpoint TEXT NOT NULL UNIQUE, subscription TEXT NOT NULL, vapid_key TEXT NOT NULL,
            label TEXT NOT NULL, bound_at REAL NOT NULL, expires REAL, bound_session TEXT);
        CREATE TABLE IF NOT EXISTS push_expirations(
            browser_key TEXT PRIMARY KEY, user_id TEXT NOT NULL, ticket TEXT, expired_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS push_devices_user ON push_devices(user_id);
        CREATE TABLE IF NOT EXISTS push_deliveries(
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, device_id TEXT NOT NULL, task_id TEXT,
            due_key TEXT, state TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
            next_try REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, display_claim REAL,
            UNIQUE(device_id,task_id,due_key));
        CREATE INDEX IF NOT EXISTS push_queue ON push_deliveries(state,next_try);
        CREATE INDEX IF NOT EXISTS push_latest_test ON push_deliveries(device_id,created) WHERE task_id IS NULL;
        CREATE INDEX IF NOT EXISTS push_retention ON push_deliveries(expires);
        CREATE TRIGGER IF NOT EXISTS push_remove_device AFTER DELETE ON push_devices
        BEGIN DELETE FROM push_deliveries WHERE device_id=OLD.id; END;
    ''')
    if 'bound_session' not in {row[1] for row in db.execute('PRAGMA table_info(push_devices)')}:
        db.execute('ALTER TABLE push_devices ADD COLUMN bound_session TEXT')
    db.execute('CREATE INDEX IF NOT EXISTS push_device_session ON push_devices(bound_session)')


def browser_cookie(handler):
    cookie = SimpleCookie(handler.headers.get('Cookie', '')).get(runtime_environment.cookie_name() + '_push')
    return cookie.value if cookie and re.fullmatch(r'[A-Za-z0-9_-]{43}', cookie.value) else ''


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def switch_account(db, handler, new_owner=None, new_session=None):
    # The first binding response (and its new device cookie) might still be in
    # flight when another tab logs out. The superseded login also owns that grant.
    raw = browser_cookie(handler)
    regular = SimpleCookie(handler.headers.get('Cookie', '')).get(runtime_environment.cookie_name())
    browser = digest(raw) if raw else None
    prior = digest(regular.value) if regular else None
    db.execute('DELETE FROM push_devices WHERE (browser_key=? OR bound_session=?) AND user_id IS NOT ?',
               (browser, prior, new_owner))
    db.execute('DELETE FROM push_expirations WHERE browser_key=? AND user_id IS NOT ?', (browser, new_owner))
    if new_session is not None:
        db.execute('UPDATE push_devices SET bound_session=? WHERE (browser_key=? OR bound_session=?) AND user_id=?',
                   (new_session, browser, prior, new_owner))


def service(uid):
    if not web_push.configuration():
        return 'unconfigured'
    return 'ready' if web_push.allowed(uid) else 'test_account_required'


def settings(db, uid, browser, now):
    config = web_push.configuration()
    devices = []
    lost = db.execute('SELECT ticket FROM push_expirations WHERE browser_key=? AND user_id=?', (browser, uid)).fetchone()
    test = dict(id=lost[0], state='failed') if lost and lost[0] else None
    for row in db.execute('SELECT id,label,browser_key,endpoint,bound_at,vapid_key FROM push_devices WHERE user_id=? '
                          'AND (expires IS NULL OR expires>?) ORDER BY bound_at DESC', (uid, now)):
        current = row['browser_key'] == browser
        devices.append(dict(id=row['id'], label=row['label'], current=current, boundAt=row['bound_at'],
                            endpointHash=digest(row['endpoint']) if current else None))
        if current:
            receipt = db.execute('SELECT id,state,expires FROM push_deliveries WHERE device_id=? AND task_id IS NULL AND due_key IS NULL '
                                 'ORDER BY created DESC LIMIT 1', (row['id'],)).fetchone()
            if receipt:
                state = receipt['state']
                if state not in ('failed', 'displayed') and now >= receipt['expires']:
                    state = 'unconfirmed' if state == 'accepted' else 'failed'
                test = dict(id=receipt['id'], state=state)
    return dict(owner=uid, expired=bool(lost), service=service(uid), publicKey=config[1] if config and web_push.allowed(uid) else None,
                devices=devices, test=test, reminderSchedule=push_schedule.read(db, uid))


def tasks(db, uid):
    row = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    return json.loads(row['value']) if row else []


def current_reminder(db, row, now):
    # A user may choose to keep the other ID after this window has already
    # displayed. Look through the active merge tree, leaving receipts intact
    # for undo, other devices, and independently configured thresholds.
    if db.execute("""WITH RECURSIVE children(id) AS (
            SELECT other FROM event_decisions WHERE user_id=? AND keeper=? AND action IN ('merge','auto')
            UNION ALL SELECT e.other FROM event_decisions e JOIN children c ON e.keeper=c.id
                WHERE e.user_id=? AND e.action IN ('merge','auto'))
        SELECT 1 FROM children c JOIN push_deliveries p ON p.task_id=c.id
        WHERE p.user_id=? AND p.device_id=? AND p.due_key=? AND p.display_claim IS NOT NULL LIMIT 1""",
        (row['user_id'], row['task_id'], row['user_id'], row['user_id'], row['device_id'], row['due_key'])).fetchone():
        return None
    for task in tasks(db, row['user_id']):
        if isinstance(task, dict) and task.get('id') == row['task_id']:
            for timing in push_schedule.windows(task, push_schedule.read(db, row['user_id'])):
                if timing.key == row['due_key'] and timing.start <= now < timing.end:
                    return task, timing
            break
    return None


def queue(db, device, now, expires, task_id=None, due_key=None):
    ticket = secrets.token_urlsafe(18)
    db.execute('INSERT INTO push_deliveries(id,user_id,device_id,task_id,due_key,state,created,expires,next_try) '
               "VALUES(?,?,?,?,?,'queued',?,?,?) ON CONFLICT(device_id,task_id,due_key) DO UPDATE "
               "SET state='queued',next_try=excluded.next_try WHERE push_deliveries.state='inactive' AND push_deliveries.attempts<4",
               (ticket, device['user_id'], device['id'], task_id, due_key, now, expires, now))
    return ticket


def queue_mail_summary(db, uid, account_id, now):
    deadlines = db.execute("""SELECT count(*),min(urgent_due) FROM mail_feedback_items
        WHERE account_id=? AND user_id=? AND urgent_due>=?""", (account_id, uid, now)).fetchone()
    db.execute("UPDATE mail_feedback_items SET urgent_due=NULL WHERE account_id=? AND user_id=? AND urgent_due IS NOT NULL",
               (account_id, uid))
    if deadlines[0] and service(uid) == 'ready':
        summary = json.dumps(dict(count=deadlines[0], earliest=deadlines[1]))
        devices = db.execute("""SELECT id,user_id FROM push_devices WHERE user_id=? AND vapid_key=?
            AND (expires IS NULL OR expires>?)""", (uid, web_push.configuration()[1], now))
        for device in devices:
            queue(db, device, now, deadlines[1] + 1, due_key=summary)
        WAKE.set()


def subscription_fields(body, now, config, ApiError):
    if body.get('publicKey') != config[1]:
        raise ApiError(409, '推送密钥已更新，请刷新后重新连接本机')
    try:
        value = web_push.subscription(body.get('subscription'))
    except (TypeError, ValueError) as exc:
        raise ApiError(400, '浏览器订阅无效或推送服务尚未支持，请尝试更新浏览器后重新连接') from exc
    expires = value['expirationTime'] / 1000 if value['expirationTime'] is not None else None
    if expires is not None and expires <= now:
        raise ApiError(409, '浏览器订阅已过期，请重新连接本机')
    return value['endpoint'], json.dumps(value), expires


def bind(db, handler, uid, session_token, body, now, ApiError):
    config = web_push.configuration()
    endpoint, subscription, expires = subscription_fields(body, now, config, ApiError)
    label = body.get('label')
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 64 or not label.isprintable():
        raise ApiError(400, '设备名称无效')
    raw = browser_cookie(handler) or secrets.token_urlsafe(32)
    key = digest(raw)
    existing = db.execute('SELECT * FROM push_devices WHERE endpoint=?', (endpoint,)).fetchone()
    if existing and (existing['user_id'] != uid or existing['browser_key'] != key):
        raise ApiError(409, '浏览器订阅已变更，请重新开启本机提醒')
    device = db.execute('SELECT * FROM push_devices WHERE browser_key=?', (key,)).fetchone()
    if device and (device['user_id'] != uid or device['vapid_key'] != config[1]):
        db.execute('DELETE FROM push_devices WHERE id=?', (device['id'],))
        device = None
    if device is None and db.execute('SELECT COUNT(*) FROM push_devices WHERE user_id=?', (uid,)).fetchone()[0] >= 12:
        raise ApiError(409, '已连接 12 台设备，请先解绑不用的设备')
    device_id = device['id'] if device else secrets.token_urlsafe(18)
    db.execute('INSERT INTO push_devices(id,user_id,browser_key,endpoint,subscription,vapid_key,label,bound_at,expires,bound_session) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET '
               'endpoint=excluded.endpoint,subscription=excluded.subscription,expires=excluded.expires,label=excluded.label,bound_session=excluded.bound_session',
               (device_id, uid, key, endpoint, subscription, config[1], label.strip(), now, expires, session_token))
    db.execute('DELETE FROM push_expirations WHERE browser_key=?', (key,))
    secure = '; Secure' if os.getenv('NIUMA_COOKIE_SECURE') == '1' else ''
    cookie = runtime_environment.cookie_name() + '_push=' + raw + '; HttpOnly; SameSite=Strict; Path=/api; Max-Age=31536000' + secure
    handler.reply(200, dict(id=device_id), cookie)


def route(handler, db, uid, path, body, ApiError):
    if not path.startswith('/api/push/'):
        return False
    now = time.time()
    browser = digest(browser_cookie(handler))
    if path == '/api/push/settings' and handler.command == 'GET':
        if parse_qs(urlsplit(handler.path).query).get('owner') != [uid]:
            raise ApiError(409, '账号已切换，请刷新页面后重新操作')
        handler.reply(200, settings(db, uid, browser, now))
        return True
    if handler.command != 'POST':
        raise ApiError(405, '操作不支持')
    db.execute('BEGIN IMMEDIATE')
    user, session_token = handler.user(db)
    if path == '/api/push/open':
        row = db.execute('SELECT p.task_id FROM push_deliveries p JOIN push_devices d ON d.id=p.device_id '
                         'WHERE p.id=? AND d.user_id=? AND d.browser_key=?',
                         (body.get('id'), user['id'], browser)).fetchone()
        if not row:
            raise ApiError(404, '此提醒已失效，请查看当前账号的任务')
        handler.reply(200, dict(taskId=row['task_id']))
        return True
    if body.get('owner') != uid or user['id'] != uid:
        raise ApiError(409, '账号已切换，请刷新后重新操作')
    if path == '/api/push/schedule':
        handler.reply(200, push_schedule.save(db, uid, body, ApiError))
        WAKE.set()
        return True
    if path == '/api/push/unbind':
        db.execute('DELETE FROM push_devices WHERE user_id=? AND id=?', (uid, body.get('deviceId')))
        handler.reply(200, {})
        return True
    if service(uid) != 'ready':
        raise ApiError(503, '当前账号的推送服务尚未启用')
    if path == '/api/push/bind':
        bind(db, handler, uid, session_token, body, now, ApiError)
    elif path == '/api/push/test':
        device = db.execute('SELECT * FROM push_devices WHERE user_id=? AND id=? AND browser_key=? '
                            'AND vapid_key=? AND (expires IS NULL OR expires>?)',
                            (uid, body.get('deviceId'), browser, web_push.configuration()[1], now)).fetchone()
        if not device:
            raise ApiError(409, '本机尚未连接，请重新开启提醒')
        last = db.execute('SELECT id,state,created,expires FROM push_deliveries WHERE device_id=? AND task_id IS NULL AND due_key IS NULL '
                          'ORDER BY created DESC LIMIT 1', (device['id'],)).fetchone()
        if last and last['state'] in ('sending','queued','accepted') and last['expires'] > now:
            result = dict(id=last['id'], state=last['state'])
        elif last and last['created'] > now-30:
            handler.retry_after = max(1, int(last['created'] + 30 - now) + 1)
            raise ApiError(429, f'刚刚已发送测试提醒，请在 {handler.retry_after} 秒后重试')
        else:
            result = dict(id=queue(db, device, now, now+300), state='queued')
        handler.reply(202, result)
        WAKE.set()
    else:
        raise ApiError(404, '接口不存在')
    return True


def worker_route(handler, db, path, body, ApiError):
    if path not in ('/api/push/receive', '/api/push/renew'):
        return False
    if handler.command != 'POST':
        raise ApiError(405, '操作不支持')
    db.execute('BEGIN IMMEDIATE')
    config = web_push.configuration()
    now = time.time()
    device = db.execute('SELECT * FROM push_devices WHERE browser_key=? AND (expires IS NULL OR expires>?)',
                        (digest(browser_cookie(handler)), now)).fetchone()
    if not device or not config or device['vapid_key'] != config[1] or not web_push.allowed(device['user_id']):
        raise ApiError(404, '本机订阅已失效')
    regular = SimpleCookie(handler.headers.get('Cookie', '')).get(runtime_environment.cookie_name())
    if regular:
        active = db.execute('SELECT user_id FROM sessions WHERE token=? AND expires>?', (digest(regular.value), now)).fetchone()
        if active and active[0] != device['user_id']:
            raise ApiError(404, '本机订阅已失效')
    if path == '/api/push/renew':
        if device['endpoint'] != body.get('oldEndpoint'):
            raise ApiError(409, '本机订阅已变化')
        endpoint, value, expires = subscription_fields(body, now, config, ApiError)
        other = db.execute('SELECT 1 FROM push_devices WHERE endpoint=? AND id!=?', (endpoint, device['id'])).fetchone()
        if other:
            raise ApiError(409, '请重新连接本机')
        db.execute('UPDATE push_devices SET endpoint=?,subscription=?,expires=? WHERE id=?',
                   (endpoint, value, expires, device['id']))
        handler.reply(200, {})
        return True
    if not isinstance(body.get('id'), str) or not TOKEN.fullmatch(body['id']) or body.get('stage') not in ('show', 'displayed'):
        raise ApiError(400, '提醒回执无效')
    row = db.execute('SELECT * FROM push_deliveries WHERE id=? AND device_id=?', (body['id'], device['id'])).fetchone()
    if not row or row['expires'] <= now or row['state'] in ('failed', 'displayed'):
        handler.reply(204, {})
        return True
    if body['stage'] == 'displayed':
        if row['display_claim'] is not None:
            db.execute("UPDATE push_deliveries SET state='displayed' WHERE id=?", (row['id'],))
        handler.reply(204, {})
        return True
    content = dict(title='牛马管理器 · 测试提醒', body='本机已收到系统通知。点击返回提醒设置。')
    if row['task_id'] is None and row['due_key'] is not None:
        summary = json.loads(row['due_key'])
        earliest = datetime.fromtimestamp(summary['earliest'], push_schedule.TZ)
        content = dict(title=f"邮件新增 {summary['count']} 项待办", body=f"最早 {earliest:%m-%d %H:%M} 截止（北京时间）")
    elif row['task_id'] is not None:
        reminder = current_reminder(db, row, now)
        if not reminder:
            handler.reply(204, {})
            return True
        task, _ = reminder
        due = task['due']
        when = due['date'] + (' ' + due['time'] + ' 截止（北京时间）' if due.get('time') else ' 截止')
        content = dict(title='作业提醒 · ' + str(task.get('title') or '待办任务')[:100], body=when + '，点击查看任务。')
    if row['display_claim'] is not None and row['display_claim'] > now - 30:
        handler.reply(204, {})
    else:
        db.execute('UPDATE push_deliveries SET display_claim=? WHERE id=?', (now, row['id']))
        handler.reply(200, content)
    return True


def expire_device(db, device, now):
    # Keep only enough state to explain the lost subscription to this owner and browser.
    last = db.execute('SELECT id FROM push_deliveries WHERE device_id=? AND task_id IS NULL AND due_key IS NULL '
                      'ORDER BY created DESC LIMIT 1', (device['id'],)).fetchone()
    db.execute('INSERT OR REPLACE INTO push_expirations VALUES(?,?,?,?)',
               (device['browser_key'], device['user_id'], last[0] if last else None, now))
    db.execute('DELETE FROM push_devices WHERE id=?', (device['id'],))


def schedule(path, config, now, snapshots=None):
    with connection(path) as db:
        db.execute('BEGIN IMMEDIATE')
        for device in db.execute('SELECT * FROM push_devices WHERE expires<=? OR vapid_key!=?', (now, config[1])).fetchall():
            expire_device(db, device, now)
        db.execute('DELETE FROM push_expirations WHERE expired_at<?', (now - 7*86400,))
        db.execute('DELETE FROM push_deliveries WHERE expires<?', (now - 7*86400,))
        subscribers = {}
        for device in db.execute("""SELECT d.user_id,d.id,w.version,s.version AS schedule_version FROM push_devices d
                LEFT JOIN workspace w ON w.user_id=d.user_id AND w.name='tasks'
                LEFT JOIN workspace s ON s.user_id=d.user_id AND s.name='pushSchedule' ORDER BY d.user_id,d.id"""):
            identity = (device['version'], device['schedule_version'], [])
            subscribers.setdefault(device['user_id'], identity)[2].append(device['id'])
    if snapshots is None:
        snapshots = {}
    for uid in snapshots.keys() - subscribers.keys():
        del snapshots[uid]
    for uid, identity in subscribers.items():
        if not web_push.allowed(uid):
            continue
        previous = snapshots.get(uid)
        if previous and previous[0] == identity and previous[1] <= now < previous[2]:
            continue
        next_window = float('inf')
        with connection(path) as db:
            candidates = []
            rules = push_schedule.read(db, uid)
            for task in tasks(db, uid):
                timings = push_schedule.windows(task, rules)
                for timing in timings:
                    if now < timing.start:
                        next_window = min(next_window, timing.start)
                        break
                    if now < timing.end:
                        # Keep the deduplication receipt through the whole deadline,
                        # even if the user later removes a subsequent threshold.
                        candidates.append((task['id'], timing.key, timings[-1].end))
                        next_window = min(next_window, timing.end)
                        break
            if candidates:
                db.execute('BEGIN IMMEDIATE')
                for device in db.execute('SELECT id,user_id FROM push_devices WHERE user_id=?', (uid,)).fetchall():
                    for task_id, key, expires in candidates:
                        queue(db, device, now, expires, task_id, key)
        snapshots[uid] = identity, now, next_window


def deliver_one(path, config, now):
    with connection(path) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("""SELECT p.*,d.subscription,d.vapid_key FROM push_deliveries p
            JOIN push_devices d ON d.id=p.device_id WHERE p.state IN ('queued','sending','accepted')
            AND p.attempts<4 AND p.next_try<=? AND p.expires>? ORDER BY p.next_try LIMIT 1""", (now, now)).fetchone()
        if not row:
            return False
        expires = row['expires']
        valid = web_push.allowed(row['user_id']) and config[1] == row['vapid_key']
        if valid and row['task_id'] is not None:
            reminder = current_reminder(db, row, now)
            valid = reminder is not None
            if valid:
                expires = min(expires, reminder[1].end)
        if not valid:
            # A browser may already hold this ticket. Keep its click target, tag and
            # retry budget if the same assignment and threshold become valid again.
            db.execute("UPDATE push_deliveries SET state=? WHERE id=?",
                       ('inactive' if row['task_id'] is not None else 'failed', row['id']))
            return True
        sending_state = 'accepted' if row['state'] == 'accepted' else 'sending'
        db.execute('UPDATE push_deliveries SET state=?,attempts=attempts+1,next_try=? WHERE id=?',
                   (sending_state, now + 60, row['id']))
    # Network I/O never holds the workspace write lock. Only the opaque ticket leaves this process.
    status = web_push.send(json.loads(row['subscription']), row['id'], max(1, int(expires - now)), config)
    with connection(path) as db:
        db.execute('BEGIN IMMEDIATE')
        device = db.execute('SELECT * FROM push_devices WHERE id=?', (row['device_id'],)).fetchone()
        if not device:
            return True
        if device['subscription'] != row['subscription'] and not 200 <= status < 300:
            db.execute("UPDATE push_deliveries SET state='queued',next_try=?,attempts=0 WHERE id=? AND state IN ('sending','accepted')",
                       (now, row['id']))
            return True
        if status in (404, 410):
            expire_device(db, device, now)
            return True
        transient = status in (408, 429) or status >= 500
        accepted = 200 <= status < 300 or sending_state == 'accepted'
        if accepted:
            state = 'accepted'
            # An accepted envelope can be lost after the browser wakes but before it
            # resolves its content. Retry this same ticket until acknowledged or expired.
            next_try = now + 45 * 2**row['attempts'] if transient or 200 <= status < 300 else row['expires']
        elif transient and row['attempts'] < 3:
            state, next_try = 'queued', now + 15 * 2**row['attempts']
        else:
            state, next_try = 'failed', row['expires']
        db.execute('UPDATE push_deliveries SET state=?,next_try=? WHERE id=? AND state=? AND attempts=?',
                   (state, next_try, row['id'], sending_state, row['attempts']+1))
    return True


def start_worker(path):
    stop = threading.Event()
    config = web_push.configuration()
    def work():
        scan_at = 0
        snapshots = {}
        while not stop.is_set():
            if WAKE.is_set():
                scan_at = 0
                WAKE.clear()
            try:
                if time.monotonic() >= scan_at:
                    schedule(path, config, time.time(), snapshots)
                    scan_at = time.monotonic() + 30
                if deliver_one(path, config, time.time()):
                    continue
            except Exception as error:
                print('push worker failed: ' + type(error).__name__, flush=True)
            WAKE.wait(5)
    if config:
        threading.Thread(target=work, name='assignment-push', daemon=True).start()
    return stop
