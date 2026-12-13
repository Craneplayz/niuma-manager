"""Account-owned conversation state and receipts shared by web and Weixin."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import weakref

from jsonschema import Draft202012Validator
import manual_materials
import runtime_environment
import web_push
import task_operations
import task_bulk
from . import delivery

TZ = timezone(timedelta(hours=8))
DEFAULTS = dict(
    morning=True,
    evening=True,
    deadline=True,
    tips=True,
    custom=True,
    wechat=True,
    **dict.fromkeys(delivery.FIELDS.values(), True),
    quiet=False,
    quietStart="23:00",
    quietEnd="08:00",
    snoozeUntil=0,
    morningAt="08:00",
    eveningAt="21:30",
    tone="自然",
    address="",
    focusMinutes=25,
    stepMinutes=25,
    split="",
    notes=[],
)
SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts/schemas/butler-v0.1.schema.json").read_text("utf-8")
)
VALIDATORS = {
    k: Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/" + k}) for k in SCHEMA["$defs"]
}
_LOCKS = weakref.WeakValueDictionary()
_GUARD = threading.Lock()


def wechat_enabled(uid=None):
    return os.environ.get("NIUMA_BUTLER_WEIXIN") == "1" and (uid is None or reminders_allowed(uid))


def reminders_allowed(uid):
    # Team test deployments share the existing opt-in list of synthetic users.
    return runtime_environment.environment() != "test" or web_push.allowed(uid)


def account_lock(uid):
    # Same single-API-process ownership as source_jobs. Never serialize other
    # students behind a model call or a Weixin long poll.
    with _GUARD:
        return _LOCKS.setdefault(uid, threading.RLock())


def initialize(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS butler_accounts(
      user_id TEXT PRIMARY KEY, revision TEXT NOT NULL, context TEXT NOT NULL DEFAULT '{}',
      preferences TEXT NOT NULL DEFAULT '{}', seen INTEGER NOT NULL DEFAULT 0,
      last_tick REAL NOT NULL DEFAULT 0, last_open REAL NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS butler_messages(
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, created REAL NOT NULL,
      payload TEXT NOT NULL, inverse TEXT);
    CREATE INDEX IF NOT EXISTS butler_timeline ON butler_messages(user_id,id);
    CREATE TABLE IF NOT EXISTS butler_receipts(
      user_id TEXT NOT NULL, turn_id TEXT NOT NULL, fingerprint TEXT NOT NULL, created REAL NOT NULL,
      PRIMARY KEY(user_id,turn_id));
    CREATE TABLE IF NOT EXISTS butler_rules(
      user_id TEXT NOT NULL, id TEXT NOT NULL, label TEXT NOT NULL, spec TEXT NOT NULL,
      checkpoint TEXT NOT NULL, PRIMARY KEY(user_id,id));
    CREATE TABLE IF NOT EXISTS butler_seen(
      user_id TEXT NOT NULL, event_key TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(user_id,event_key));
    CREATE TABLE IF NOT EXISTS butler_jobs(
      user_id TEXT NOT NULL, kind TEXT NOT NULL, job_id TEXT NOT NULL, created REAL NOT NULL,
      channel TEXT NOT NULL, PRIMARY KEY(user_id,kind,job_id));
    CREATE TABLE IF NOT EXISTS butler_wechat(
      user_id TEXT PRIMARY KEY, binding TEXT UNIQUE NOT NULL, peer_hash TEXT UNIQUE NOT NULL,
      bot_hash TEXT UNIQUE NOT NULL, encrypted BLOB NOT NULL, status TEXT NOT NULL, bound REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS butler_outbox(
      user_id TEXT NOT NULL, binding TEXT NOT NULL, message_id INTEGER NOT NULL,
      attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0, expires REAL NOT NULL,
      PRIMARY KEY(user_id,message_id));
    CREATE INDEX IF NOT EXISTS butler_pending ON butler_outbox(retry_at);
    """)
    # Null means no attempt was scheduled. Zero marks a queued message. Only a
    # positive platform response can replace it with an acceptance timestamp.
    if not any(r[1] == "wechat_ack" for r in db.execute("PRAGMA table_info(butler_messages)")):
        db.execute("ALTER TABLE butler_messages ADD COLUMN wechat_ack REAL")
    # Only scheduled notices have a silence interval. Exclude replies and web job results.
    # Use -1 until a preceding inbound
    # message can be established at the successful send attempt.
    if not any(r[1] == "wechat_silence" for r in db.execute("PRAGMA table_info(butler_messages)")):
        db.execute("ALTER TABLE butler_messages ADD COLUMN wechat_silence INTEGER")
    if not any(r[1] == "wechat_ref" for r in db.execute("PRAGMA table_info(butler_messages)")):
        db.execute("ALTER TABLE butler_messages ADD COLUMN wechat_ref TEXT")
    if not any(r[1] == "pair_key" for r in db.execute("PRAGMA table_info(butler_accounts)")):
        db.execute("ALTER TABLE butler_accounts ADD COLUMN pair_key TEXT")
    if not any(r[1] == "baseline" for r in db.execute("PRAGMA table_info(butler_jobs)")):
        db.execute("ALTER TABLE butler_jobs ADD COLUMN baseline TEXT")
    if not any(r[1] == "purpose" for r in db.execute("PRAGMA table_info(butler_outbox)")):
        db.execute("ALTER TABLE butler_outbox ADD COLUMN purpose TEXT NOT NULL DEFAULT ''")
    if not any(r[1] == "condition_json" for r in db.execute("PRAGMA table_info(butler_outbox)")):
        db.execute("ALTER TABLE butler_outbox ADD COLUMN condition_json TEXT")
    columns = {r[1] for r in db.execute("PRAGMA table_info(butler_wechat)")}
    if "probe_id" not in columns:
        db.execute("ALTER TABLE butler_wechat ADD COLUMN probe_id INTEGER")
    if "probe_accepted" not in columns:
        db.execute("ALTER TABLE butler_wechat ADD COLUMN probe_accepted INTEGER NOT NULL DEFAULT 0")
    for name in ("last_received", "last_accepted"):
        if name not in columns:
            db.execute(f"ALTER TABLE butler_wechat ADD COLUMN {name} REAL")


def token():
    return secrets.token_hex(16)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def account(db, uid):
    row = db.execute("SELECT * FROM butler_accounts WHERE user_id=?", (uid,)).fetchone()
    if not row:
        db.execute("INSERT OR IGNORE INTO butler_accounts(user_id,revision) VALUES(?,?)", (uid, token()))
        row = db.execute("SELECT * FROM butler_accounts WHERE user_id=?", (uid,)).fetchone()
    return row


def preferences(row):
    return {**deepcopy(DEFAULTS), **json.loads(row["preferences"])}


def muted(prefs, now):
    if prefs["snoozeUntil"] > now.timestamp():
        return True
    if not prefs["quiet"]:
        return False
    start, end = prefs["quietStart"], prefs["quietEnd"]
    clock = now.strftime("%H:%M")
    return start <= clock < end if start < end else clock >= start or clock < end


def workspace(db, uid, name, fallback):
    row = db.execute("SELECT value,version FROM workspace WHERE user_id=? AND name=?", (uid, name)).fetchone()
    return (json.loads(row["value"]), row["version"]) if row else (deepcopy(fallback), 0)


def version(db, uid, name="tasks"):
    row = db.execute("SELECT version FROM workspace WHERE user_id=? AND name=?", (uid, name)).fetchone()
    return row[0] if row else 0


def reply(text, kind="answer", **fields):
    return dict(text=text, kind=kind, **{k: v for k, v in fields.items() if v})


def item(task):
    due = task_bulk.deadline(task)
    return dict(
        id=task["id"],
        title=task["title"][:250],
        course=(task.get("course") or "")[:80],
        date=due.get("date"),
        time=due.get("time"),
        status="trash" if task.get("recycleBin") else task.get("status", "not_started"),
    )


def gesture(payload):
    """Presentation hint derived from a trusted result, never from a task title or a quote."""
    kind = payload["kind"]
    if kind == "ask":
        return "compare" if len(payload.get("items", [])) > 1 else "ask"
    if kind == "done":
        return "write" if "tasks" in payload.get("changed", []) else "nod"
    return {"error": "explain", "queued": "read", "guide": "point", "event": "announce"}.get(
        kind, "show" if payload.get("items") or payload.get("details") else "speak"
    )


def save_message(
    db,
    uid,
    channel,
    payload,
    *,
    role="assistant",
    inverse=None,
    send=False,
    expires=None,
    purpose="",
    condition=None,
):
    created = time.time()
    body = dict(payload, role=role, channel=channel)
    if role == "assistant":
        body.setdefault("gesture", gesture(body))
    mid = db.execute(
        "INSERT INTO butler_messages(user_id,created,payload,inverse) VALUES(?,?,?,?)",
        (uid, created, encode(body), encode(inverse) if inverse else None),
    ).lastrowid
    if channel == "system" and (body.get("items") or body.get("suggestions")):
        # A reply to a reminder must never approve the unrelated request above it.
        # References always use exactly the rows visible in that reminder.
        rows = body.get("items", [])
        context = dict(
            refs=[t["id"] for t in rows],
            labels={t["id"]: digest([t["title"], t["course"]]) for t in rows},
            fromEvent=dict(
                at=created, version=version(db, uid), focus="开始专注" in body.get("suggestions", [])
            ),
        )
        db.execute(
            "UPDATE butler_accounts SET context=?,revision=? WHERE user_id=?", (encode(context), token(), uid)
        )
    if send and wechat_enabled(uid):
        queued = db.execute(
            """INSERT INTO butler_outbox(user_id,binding,message_id,expires,purpose,condition_json)
                      SELECT user_id,binding,?,?,?,? FROM butler_wechat WHERE user_id=? AND status!='expired' """,
            (mid, expires or created + 3600 * 12, purpose, encode(condition) if condition else None, uid),
        )
        if queued.rowcount:
            db.execute(
                "UPDATE butler_messages SET wechat_ack=0,wechat_silence=? WHERE id=? AND user_id=?",
                (-1 if purpose and purpose != "result" else None, mid, uid),
            )
    return mid


# Replacing a rule temporarily disables its earlier receipt. Restoring the
# original id makes that receipt available again, without matching by label.
CAN_UNDO = """m.inverse IS NOT NULL AND (
    json_extract(m.inverse,'$.kind') != 'rule' OR json_extract(m.inverse,'$.remove') IS NULL
    OR EXISTS (SELECT 1 FROM butler_rules r WHERE r.user_id=m.user_id AND r.id=json_extract(m.inverse,'$.remove'))
)"""


def message(row):
    body = json.loads(row["payload"])
    accepted = row["wechat_ack"]
    if accepted:
        body["wechatDelivery"] = dict(status="accepted", acceptedAt=accepted)
    elif accepted == 0 or row["pending_until"] is not None:
        pending = (row["pending_until"] or 0) > time.time()
        body["wechatDelivery"] = dict(status="queued" if pending else "unconfirmed")
    if row["can_undo"]:
        body["undo"] = True
    return dict(body, id=row["id"], createdAt=row["created"])


def read_state(db, uid):
    from . import weixin

    row = account(db, uid)
    rows = db.execute(
        f"""SELECT m.id,m.created,m.payload,({CAN_UNDO}) AS can_undo,m.wechat_ack,
                  o.expires AS pending_until
             FROM butler_messages m LEFT JOIN butler_outbox o
               ON o.user_id=m.user_id AND o.message_id=m.id
            WHERE m.user_id=? ORDER BY m.id DESC LIMIT 80""",
        (uid,),
    ).fetchall()
    messages = [message(r) for r in reversed(rows)]
    rules = [
        dict(r)
        for r in db.execute("SELECT id,label FROM butler_rules WHERE user_id=? ORDER BY rowid", (uid,))
    ]
    return dict(
        contract_version="butler/0.1",
        owner=uid,
        revision=row["revision"],
        preferences=preferences(row),
        messages=messages,
        rules=rules,
        cursor=messages[-1]["id"] if messages else 0,
        seen=row["seen"],
        materials=manual_materials.enabled(),
        unread=sum(
            m["id"] > row["seen"]
            and m["role"] == "assistant"
            and m["channel"] != "web"
            and not m.get("silent")
            for m in messages
        ),
        wechat=weixin.status(db, uid),
    )


def prune(db, uid):
    db.execute(
        """DELETE FROM butler_messages WHERE user_id=? AND id NOT IN
                  (SELECT id FROM butler_messages WHERE user_id=? ORDER BY id DESC LIMIT 160)
                  AND id NOT IN (SELECT message_id FROM butler_outbox WHERE user_id=?)""",
        (uid, uid, uid),
    )
    for table in ("butler_receipts", "butler_seen"):
        db.execute(f"DELETE FROM {table} WHERE user_id=? AND created<?", (uid, time.time() - 31 * 86400))


def invalidate_channel(db, uid, *, preserve_context=False):
    db.execute("DELETE FROM butler_outbox WHERE user_id=?", (uid,))
    db.execute("DELETE FROM butler_wechat WHERE user_id=?", (uid,))
    db.execute(
        "UPDATE butler_messages SET wechat_silence=NULL WHERE user_id=? AND wechat_silence IS NOT NULL",
        (uid,),
    )
    if preserve_context:
        db.execute("UPDATE butler_accounts SET pair_key=NULL,revision=? WHERE user_id=?", (token(), uid))
    else:
        db.execute(
            "UPDATE butler_accounts SET context='{}',pair_key=NULL,revision=? WHERE user_id=?", (token(), uid)
        )


class Turn:
    """A trusted identity and snapshot. No command can override their owner."""

    def __init__(self, db, uid, body, error, *, channel="web", guard=None, now=None):
        self.db, self.uid, self.body, self.error = db, uid, body, error
        self.channel, self.guard = channel, guard
        self.path = Path(db.execute("PRAGMA database_list").fetchone()[2])
        self.now = now or datetime.now(TZ)
        self.generation = task_operations.generation(db, uid)
        row = account(db, uid)
        self.revision = row["revision"]
        self.context = json.loads(row["context"])
        self.prefs = preferences(row)
        self.inverse = None
        self.reply_to = None
        self.reminder_times = set()
        self.after_commit = []
        self.text = body.get("text", "").strip()
        self.operation = digest([uid, self.generation, channel, body["turnId"]])[:32]
        self._snapshot = None

    @property
    def snapshot(self):
        if self._snapshot is None:
            self._snapshot = task_operations.workspace(self.db, self.uid)
        return self._snapshot

    @property
    def tasks(self):
        return self.snapshot["value"]

    @property
    def expected(self):
        return dict(owner=self.uid, generation=self.generation, version=self.snapshot["version"])

    def check(self):
        if self.guard:
            self.guard(self.db)
        row = self.db.execute("SELECT revision FROM butler_accounts WHERE user_id=?", (self.uid,)).fetchone()
        if (
            not row
            or row[0] != self.revision
            or task_operations.generation(self.db, self.uid) != self.generation
        ):
            raise self.error(409, "账号或对话已变化，请重新打开管家后再试。")

    def begin(self):
        if not self.db.in_transaction:
            self.db.execute("BEGIN IMMEDIATE")
        self.check()

    def show_list(self, topic, values, *, tasks=()):
        """Numbered selections always belong to the visible list, never an older task."""
        self.remember(tasks)
        self.context["list"] = dict(topic=topic, values=values)

    def displayed(self, topic):
        listing = self.context.get("list", {})
        return listing.get("values", []) if listing.get("topic") == topic else []

    def remember(self, tasks):
        self.context.pop("list", None)
        self.context.pop("filter", None)
        self.context.pop("more", None)
        self.context.pop("fromEvent", None)
        self.context["refs"] = [t["id"] for t in tasks]
        self.context["labels"] = {
            t["id"]: digest([t["title"][:250], (t.get("course") or "")[:80]]) for t in tasks
        }

    def ask(self, text, plan, *, items=(), details=(), suggestions=("确认", "取消"), **kwargs):
        self.context["pending"] = dict(plan=plan, expires=time.time() + 600, generation=self.generation)
        return reply(
            text, "ask", items=list(items), details=list(details), suggestions=list(suggestions), **kwargs
        )

    def track(self, kind, job_id, *, baseline=None):
        self.db.execute(
            """INSERT OR REPLACE INTO butler_jobs(user_id,kind,job_id,created,channel,baseline)
                           VALUES(?,?,?,?,?,?)""",
            (self.uid, kind, job_id, time.time(), self.channel, baseline),
        )


@contextmanager
def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()
