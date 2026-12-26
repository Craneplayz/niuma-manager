"""Mailbox ownership, durable processing progress and contract views."""
import hashlib
import json
import secrets
from datetime import datetime, timezone

from contracts import mail_import as spec
if __package__:
    from . import mail_profile
    from .mail_filters import header_filter
    from .mail_providers import resolve_address
else:
    import mail_profile
    from mail_filters import header_filter
    from mail_providers import resolve_address


class MailError(Exception):
    def __init__(self, code):
        definitions = {
            "invalid_request": (400, "请求字段缺失或格式错误"), "unsupported_domain": (400, "暂不支持此邮箱域名"),
            "consent_required": (400, "请同意当前版本的邮箱绑定声明"), "not_found": (404, "邮箱资源不存在"),
            "auth_failed": (401, "邮箱登录失败，请确认使用的是客户端授权密码"),
            "imap_disabled": (401, "邮箱未开启 IMAP 客户端访问，请在邮箱设置中开启后重试"),
            "already_bound": (409, "此邮箱已绑定"), "limit_reached": (409, "最多绑定五个邮箱"),
            "rerun_limited": (429, "今天的重跑次数已用完"),
            "trial_changed": (409, "试跑结果已更新，本次操作未生效。如有待确认的事项，请重新核对。"),
            "decision_conflict": (409, "试跑决定已经提交"), "trial_not_ready": (409, "试跑尚未完成"),
            "imap_unreachable": (502, "暂时无法连接邮箱服务器"), "busy": (503, "邮箱连接已满，请稍后重试"),
        }
        self.status, message = definitions[code]
        self.payload = dict(code=code, message=message, retryable=code in ("busy", "imap_unreachable"))
        super().__init__(code)


def initialize(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS mail_accounts(
        account_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,address TEXT NOT NULL,secret BLOB NOT NULL,
        bound_at REAL NOT NULL,consent_version TEXT NOT NULL,consented_at REAL NOT NULL,
        bound_validity INTEGER NOT NULL,bound_uid INTEGER NOT NULL,validity INTEGER NOT NULL,next_uid INTEGER NOT NULL,
        since REAL NOT NULL,latest REAL,state TEXT NOT NULL DEFAULT 'active',last_check REAL,next_check REAL NOT NULL,
        first_error REAL,last_error TEXT,credential_version INTEGER NOT NULL DEFAULT 1,UNIQUE(user_id,address));
    CREATE TABLE IF NOT EXISTS mail_messages(
        mail_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,account_id TEXT NOT NULL,validity INTEGER NOT NULL,
        uid INTEGER NOT NULL,message_hash TEXT,received REAL NOT NULL,created REAL NOT NULL,sender_domain TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending',reason TEXT,category TEXT,attempts INTEGER NOT NULL DEFAULT 0,
        admitted REAL,release_day TEXT,attachments INTEGER NOT NULL DEFAULT 0,
        tasks INTEGER NOT NULL DEFAULT 0,notices INTEGER NOT NULL DEFAULT 0,duplicates INTEGER NOT NULL DEFAULT 0,
        expired INTEGER NOT NULL DEFAULT 0,UNIQUE(account_id,validity,uid));
    CREATE INDEX IF NOT EXISTS mail_message_identity ON mail_messages(account_id,message_hash);
    CREATE TABLE IF NOT EXISTS mail_admissions(user_id TEXT NOT NULL,account_id TEXT NOT NULL,mail_id TEXT NOT NULL,
        day TEXT NOT NULL,standard INTEGER NOT NULL,calls INTEGER NOT NULL DEFAULT 1,PRIMARY KEY(mail_id,day));
    CREATE INDEX IF NOT EXISTS mail_admissions_daily ON mail_admissions(account_id,day) WHERE standard=1;
    CREATE TABLE IF NOT EXISTS mail_threads(user_id TEXT NOT NULL,message_hash TEXT NOT NULL,task_id TEXT NOT NULL,
        PRIMARY KEY(user_id,message_hash,task_id));
    CREATE TABLE IF NOT EXISTS mail_ignored(user_id TEXT NOT NULL,account_id TEXT NOT NULL,sender_address TEXT NOT NULL,
        source TEXT NOT NULL,created_at REAL NOT NULL,PRIMARY KEY(account_id,sender_address));
    CREATE TABLE IF NOT EXISTS mail_feedback_items(
        user_id TEXT NOT NULL,task_id TEXT NOT NULL,account_id TEXT NOT NULL,sender_hash TEXT,domain TEXT NOT NULL,
        category TEXT NOT NULL,urgent_due REAL,kept INTEGER NOT NULL DEFAULT 0,rejected INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(user_id,task_id));
    CREATE INDEX IF NOT EXISTS mail_item_sender ON mail_feedback_items(account_id,sender_hash,rejected);
    CREATE TABLE IF NOT EXISTS mail_debug(user_id TEXT NOT NULL,account_id TEXT NOT NULL,mail_id TEXT PRIMARY KEY,
        subject TEXT NOT NULL,sender_address TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS mail_trials(user_id TEXT NOT NULL,address TEXT NOT NULL,trial_id TEXT NOT NULL UNIQUE,
        state TEXT NOT NULL DEFAULT 'running',total INTEGER,decision TEXT,receipt TEXT,
        PRIMARY KEY(user_id,address));
    CREATE TABLE IF NOT EXISTS mail_reruns(user_id TEXT NOT NULL,trial_id TEXT NOT NULL,run INTEGER NOT NULL,
        started REAL NOT NULL,PRIMARY KEY(trial_id,run));
    CREATE TABLE IF NOT EXISTS mail_trial_messages(
        mail_id TEXT PRIMARY KEY,user_id TEXT NOT NULL,trial_id TEXT NOT NULL,uid INTEGER NOT NULL,
        received REAL,header TEXT,body TEXT,model INTEGER NOT NULL DEFAULT 0,category TEXT,reason TEXT,
        items TEXT NOT NULL DEFAULT '[]',missed TEXT,missed_attempts INTEGER NOT NULL DEFAULT 0,retry_at REAL,
        added_account TEXT,tasks INTEGER NOT NULL DEFAULT 0,notices INTEGER NOT NULL DEFAULT 0,
        duplicates INTEGER NOT NULL DEFAULT 0,UNIQUE(trial_id,uid));
    CREATE INDEX IF NOT EXISTS mail_trial_added ON mail_trial_messages(added_account) WHERE added_account IS NOT NULL;
    """)
    db.execute("BEGIN IMMEDIATE")
    mail_profile.migrate(db)
    if "last_import" not in {r[1] for r in db.execute("PRAGMA table_info(mail_accounts)")}:
        db.execute("ALTER TABLE mail_accounts ADD COLUMN last_import TEXT")
    message_columns = {r[1] for r in db.execute("PRAGMA table_info(mail_trial_messages)")}
    if "l1" not in message_columns:
        db.execute("ALTER TABLE mail_trial_messages ADD COLUMN l1 TEXT")
        for mid, raw, reason in db.execute("SELECT mail_id,header,reason FROM mail_trial_messages WHERE header IS NOT NULL"):
            fixed, kind = header_filter(json.loads(raw), spec.DEFAULTS, set())
            l1 = "ignored_sender" if reason == "ignored_sender" else kind or fixed
            db.execute("UPDATE mail_trial_messages SET l1=? WHERE mail_id=?", (l1, mid))
    if "model_ignored_type" not in message_columns:
        db.execute("ALTER TABLE mail_trial_messages ADD COLUMN model_ignored_type TEXT")
    if "run" not in {r[1] for r in db.execute("PRAGMA table_info(mail_trials)")}:
        db.execute("ALTER TABLE mail_trials ADD COLUMN run INTEGER NOT NULL DEFAULT 1")
    if "started_at" not in {r[1] for r in db.execute("PRAGMA table_info(mail_trials)")}:
        db.execute("ALTER TABLE mail_trials ADD COLUMN started_at REAL")
    if "snapshot_validity" not in {r[1] for r in db.execute("PRAGMA table_info(mail_trials)")}:
        db.execute("ALTER TABLE mail_trials ADD COLUMN snapshot_validity INTEGER")
        db.execute("ALTER TABLE mail_trials ADD COLUMN snapshot_uid INTEGER")
        db.execute("""UPDATE mail_trials AS t SET (snapshot_validity,snapshot_uid)=(
            SELECT a.bound_validity,a.bound_uid FROM mail_accounts a
            WHERE a.user_id=t.user_id AND a.address=t.address AND a.bound_at=t.started_at)""")
        # Restore existing previews in place, preserving the saved items, run and quota.
        for tid, in db.execute("SELECT trial_id FROM mail_trials WHERE state='failed' AND total IS NOT NULL").fetchall():
            settle_trial(db, tid)


def settle_trial(db, tid):
    db.execute("UPDATE mail_trial_messages SET reason='failed' WHERE trial_id=? AND reason IS NULL", (tid,))
    total, failed = db.execute("""SELECT total,(SELECT count(*) FROM mail_trial_messages
        WHERE trial_id=t.trial_id AND reason='failed') FROM mail_trials t WHERE trial_id=?""", (tid,)).fetchone()
    # All scanned messages count, including those filtered privately. An empty inbox is a successful read.
    state = "failed" if total is None or (total > 0 and failed * 100 >= total * 80) else "ready"
    db.execute("UPDATE mail_trials SET state=? WHERE trial_id=?", (state, tid))


def timestamp(value):
    return None if value is None else datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def new_id(prefix):
    return prefix + "_" + secrets.token_hex(12)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest() if value else None


def account(db, user, aid):
    row = db.execute("SELECT * FROM mail_accounts WHERE user_id=? AND account_id=?", (user, aid)).fetchone()
    if row is None:
        raise MailError("not_found")
    return row


def trial(db, acc):
    return db.execute("SELECT * FROM mail_trials WHERE user_id=? AND address=?",
                      (acc["user_id"], acc["address"])).fetchone()


def view(db, acc):
    counts = db.execute("""SELECT count(CASE WHEN state IN ('done','failed') THEN 1 END) processed,
        count(CASE WHEN state='done' AND admitted IS NULL THEN 1 END) filtered,count(admitted) recognized,
        coalesce(sum(tasks),0) added_tasks,coalesce(sum(notices),0) added_notices,
        count(CASE WHEN state='failed' THEN 1 END) failed,count(CASE WHEN state='held' THEN 1 END) held
        FROM mail_messages WHERE account_id=? AND user_id=?""", (acc["account_id"], acc["user_id"])).fetchone()
    counts = dict(counts)
    added = db.execute("SELECT sum(tasks),sum(notices) FROM mail_trial_messages WHERE added_account=?",
                       (acc["account_id"],)).fetchone()
    counts["added_tasks"] += added[0] or 0
    counts["added_notices"] += added[1] or 0
    from server import mail_history
    t = trial(db, acc)
    return dict(last_import=mail_history.last_import(db, acc), account_id=acc["account_id"], address=acc["address"], provider=resolve_address(acc["address"], enabled_only=False)[1].id,
                state=acc["state"], bound_at=timestamp(acc["bound_at"]), last_checked_at=timestamp(acc["last_check"]),
                next_check_at=timestamp(acc["next_check"]) if acc["state"] == "active" else None,
                last_error=json.loads(acc["last_error"]) if acc["last_error"] else None,
                counts=dict(counts),
                trial=dict(state=t["state"], decided=t["decision"] is not None))
