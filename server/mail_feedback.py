"""Workspace feedback, exact-sender learning and owner-managed ignores."""
import time

from contracts import mail_import as spec
if __package__:
    from . import usage
    from .mail_filters import sender_key
    from .mail_store import MailError, account, digest, timestamp
else:
    import usage
    from mail_filters import sender_key
    from mail_store import MailError, account, digest, timestamp


def reset_streak(db, aid, key):
    db.execute("UPDATE mail_feedback_items SET rejected=0 WHERE account_id=? AND sender_hash=? AND rejected=1",
               (aid, key))


def remember(db, user, task_id, aid, sender, category, urgent_due=None):
    domain = sender.rpartition("@")[2] if sender else ""
    db.execute("""INSERT INTO mail_feedback_items(user_id,task_id,account_id,sender_hash,domain,category,urgent_due)
        VALUES(?,?,?,?,?,?,?)""", (user, task_id, aid, digest(sender), domain, category, urgent_due))
    return domain


def added(db, user, task_id, origin, category, flagged, kind, urgent_due, confirmed):
    aid = origin["accountId"]
    sender = sender_key(origin["senderAddress"])
    domain = remember(db, user, task_id, aid, sender, category, urgent_due)
    usage.record(db, user, "mail_item_added", metadata=dict(account_id=aid, sender_domain=domain,
                 category=category, flagged=flagged, content_type=kind))
    if confirmed:
        reset_streak(db, aid, digest(sender))


def keep_via(old, new):
    if new.get("status") == "completed" and old.get("status") != "completed":
        return "complete"
    if new.get("plans") and new["plans"] != old.get("plans"):
        return "schedule"
    if any(old.get(k) != new.get(k) for k in ("title", "due", "course", "description", "category", "priority", "subtasks")):
        return "edit"
    if old.get("reviewPending") is True and new.get("reviewPending") is not True:
        return "explicit"
    return None


def feedback_item(db, user, task):
    sql = "SELECT * FROM mail_feedback_items WHERE user_id=? AND task_id=?"
    identity = (user, task["id"])
    row = db.execute(sql, identity).fetchone()
    if row:
        return row
    # Mail tasks created before feedback existed still carry the published origin.
    origin = task["mailOrigin"]
    aid, mid = origin.get("accountId"), origin.get("mailId")
    sender = sender_key(origin.get("senderAddress"))
    if not all(isinstance(v, str) for v in (aid, mid)) or not sender:
        return None
    source = db.execute("""SELECT category FROM mail_messages WHERE user_id=? AND account_id=? AND mail_id=?
        AND sender_domain=? AND (tasks>0 OR notices>0) UNION ALL
        SELECT category FROM mail_trial_messages WHERE user_id=? AND added_account=? AND mail_id=?
        AND json_extract(header,'$.sender_address')=? AND (tasks>0 OR notices>0)""",
        (user, aid, mid, sender.rpartition("@")[2], user, aid, mid, sender)).fetchone()
    if source:
        remember(db, user, task["id"], aid, sender, spec.category(source[0]))
        return db.execute(sql, identity).fetchone()
    return None


def workspace_changes(db, user, old, new):
    after = {task["id"]: task for task in new}
    for task in old:
        updated = after.get(task["id"])
        if task == updated:
            continue
        if task.get("recycleBin"):
            if updated and not updated.get("recycleBin"):
                db.execute("UPDATE mail_feedback_items SET rejected=0 WHERE user_id=? AND task_id=?", (user, task["id"]))
            continue
        row = feedback_item(db, user, task)
        if not row:
            continue
        aid, key = row["account_id"], row["sender_hash"]
        meta = dict(account_id=aid, sender_domain=row["domain"], category=row["category"])
        flagged = task.get("reviewPending") is True
        if updated is None or updated.get("recycleBin"):
            usage.record(db, user, "mail_item_deleted", metadata=dict(meta, flagged=flagged))
            if not flagged:
                reset_streak(db, aid, key)
                continue
            sender = sender_key((task.get("mailOrigin") or {}).get("senderAddress"))
            if not sender or digest(sender) != key or not db.execute(
                    "SELECT 1 FROM mail_accounts WHERE account_id=? AND user_id=?", (aid, user)).fetchone():
                continue
            db.execute("UPDATE mail_feedback_items SET rejected=1 WHERE user_id=? AND task_id=?", (user, task["id"]))
            rejected = db.execute("SELECT count(*) FROM mail_feedback_items WHERE account_id=? AND sender_hash=? AND rejected=1",
                                  (aid, key)).fetchone()[0]
            if rejected >= 3:
                inserted = db.execute("INSERT OR IGNORE INTO mail_ignored VALUES(?,?,?,?,?)",
                                      (user, aid, sender, "learned", time.time())).rowcount
                if inserted:
                    usage.record(db, user, "mail_sender_learned", metadata=meta)
            continue
        fields = [k for k in ("title", "due", "course") if updated.get(k) != task.get(k)]
        if fields:
            usage.record(db, user, "mail_item_edited", metadata=dict(meta, fields=fields))
        via = keep_via(task, updated)
        if via:
            reset_streak(db, aid, key)
            if flagged and not row["kept"]:
                usage.record(db, user, "mail_item_kept", metadata=dict(meta, via=via))
                db.execute("UPDATE mail_feedback_items SET kept=1 WHERE user_id=? AND task_id=?", (user, task["id"]))


def entry(row):
    return dict(account_id=row["account_id"], sender_address=row["sender_address"],
                source=row["source"], created_at=timestamp(row["created_at"]))


def ignored(db, user, method, remove, body):
    if method == "GET" and not remove:
        rows = db.execute("SELECT * FROM mail_ignored WHERE user_id=? ORDER BY created_at,sender_address", (user,))
        return dict(contract_version=spec.VERSION, senders=[entry(r) for r in rows])
    if method != "POST":
        raise MailError("not_found")
    if set(body) != {"account_id", "sender_address"} or not isinstance(body["account_id"], str):
        raise MailError("invalid_request")
    aid, sender = body["account_id"], sender_key(body["sender_address"])
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    account(db, user, aid)
    if not sender:
        raise MailError("invalid_request")
    if remove:
        db.execute("DELETE FROM mail_ignored WHERE account_id=? AND sender_address=?", (aid, sender))
        reset_streak(db, aid, digest(sender))
        return {"removed": True}
    db.execute("""INSERT INTO mail_ignored VALUES(?,?,?,?,?) ON CONFLICT(account_id,sender_address)
        DO UPDATE SET source=excluded.source""", (user, aid, sender, "manual", time.time()))
    return entry(db.execute("SELECT * FROM mail_ignored WHERE account_id=? AND sender_address=?", (aid, sender)).fetchone())
