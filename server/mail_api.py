"""Authenticated mail-import/0.2 routes."""
from datetime import datetime
import mail_profile
import random
import re
import time
from urllib.parse import parse_qs, urlsplit

from contracts import mail_import as spec
import mail_feedback
import mail_reuse
import mail_admin
import mail_connection
import mail_providers
import mail_store as store
import mail_sync
import mail_trial
from mail_tasks import BEIJING
import source_sync


def password(body):
    value = body.get("password")
    if not isinstance(value, str) or not value or any(c in value for c in "\r\n\0"):
        raise store.MailError("invalid_request")
    return value


def can_bind(db, uid, address):
    if db.execute("SELECT 1 FROM mail_accounts WHERE user_id=? AND address=?", (uid, address)).fetchone():
        raise store.MailError("already_bound")
    if db.execute("SELECT count(*) FROM mail_accounts WHERE user_id=?", (uid,)).fetchone()[0] >= 5:
        raise store.MailError("limit_reached")


def bind(db, uid, body, path, ApiError, *, check_owner=None):
    deadline = time.monotonic() + 25
    try:
        address, _ = mail_providers.resolve_address(body.get("address"))
    except ValueError as error:
        raise store.MailError(str(error)) from None
    if body.get("consent_version") != spec.CONSENT:
        raise store.MailError("consent_required")
    if body.keys() - {"address", "password", "consent_version"}:
        raise store.MailError("invalid_request")
    secret = password(body)
    can_bind(db, uid, address)
    validity, next_uid = mail_connection.verify(address, secret, deadline)
    bound = time.time()
    write_before(db, deadline, check_owner)
    can_bind(db, uid, address)
    encrypted = source_sync.cipher(path.parent / "credential.key", ApiError, create=True).encrypt(secret.encode())
    aid = store.new_id("ma")
    db.execute("""INSERT INTO mail_accounts(account_id,user_id,address,secret,bound_at,consent_version,consented_at,
        bound_validity,bound_uid,validity,next_uid,since,next_check) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (aid, uid, address, encrypted, bound, spec.CONSENT, bound,
         validity, next_uid, validity, next_uid, bound - 600, bound + 3600 + random.uniform(0, 600)))
    if mail_profile.get(db, uid)["consent_version"] != spec.CONSENT:
        mail_profile.save(db, uid, {"consent_version": spec.CONSENT})
    db.execute("""INSERT OR IGNORE INTO mail_trials(user_id,address,trial_id,started_at,snapshot_validity,snapshot_uid)
        VALUES(?,?,?,?,?,?)""", (uid, address, store.new_id("mt"), bound, validity, next_uid))
    result = store.view(db, store.account(db, uid, aid))
    db.commit()
    return result


def write_before(db, deadline, check_owner):
    remaining = int((deadline - time.monotonic()) * 1000)
    if remaining <= 0:
        raise store.MailError("imap_unreachable")
    db.execute(f"PRAGMA busy_timeout={remaining}")
    db.execute("BEGIN IMMEDIATE")
    if check_owner:
        check_owner()


def update(db, uid, aid, action, body, path, ApiError, *, check_owner=None):
    acc = store.account(db, uid, aid)
    allowed = {"credentials": {"password"}, "remove": {"delete_tasks"}}.get(action, set())
    if body.keys() - allowed or ("delete_tasks" in body and type(body["delete_tasks"]) is not bool):
        raise store.MailError("invalid_request")
    if action == "credentials":
        deadline = time.monotonic() + 25
        secret = password(body)
        mail_connection.verify(acc["address"], secret, deadline)
        encrypted = source_sync.cipher(path.parent / "credential.key", ApiError).encrypt(secret.encode())
        write_before(db, deadline, check_owner)
        acc = store.account(db, uid, aid)
        db.execute("""UPDATE mail_accounts SET secret=?,credential_version=credential_version+1,
            next_check=CASE WHEN state='paused_auth' THEN ? ELSE next_check END,
            state=CASE WHEN state='paused_auth' THEN 'active' ELSE state END WHERE account_id=?""", (encrypted, time.time(), aid))
    else:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        acc = store.account(db, uid, aid)
        if action == "resume" and acc["state"] == "paused_volume":
            day = datetime.fromtimestamp(time.time(), BEIJING).date().isoformat()
            db.execute("UPDATE mail_messages SET release_day=?,state='pending' WHERE account_id=? AND state='held'", (day, aid))
            db.execute("UPDATE mail_accounts SET state='active',next_check=? WHERE account_id=?", (time.time(), aid))
        elif action == "remove":
            db.execute("UPDATE mail_import_runs SET unbound=1 WHERE user_id=? AND account_id=?", (uid, aid))
            db.execute("UPDATE mail_trials SET state='failed' WHERE user_id=? AND address=? AND state='running'",
                       (uid, acc["address"]))
            db.execute("DELETE FROM mail_ignored WHERE account_id=?", (aid,))
            db.execute("DELETE FROM mail_accounts WHERE account_id=?", (aid,))
            trashed = mail_reuse.trash_from_account(db, acc, ApiError) if body.get("delete_tasks") else 0
            db.commit()
            return {"removed": True, "trashed": trashed}
    result = store.view(db, store.account(db, uid, aid))
    db.commit()
    if (action, acc["state"]) in (("credentials", "paused_auth"), ("resume", "paused_volume")):
        mail_sync.launch(path, aid, ApiError)
    return result


def route(handler, db, uid, path, body, ApiError, database):
    if not path.startswith("/api/mail/") and path != "/api/admin/mail-stats":
        return False
    method = handler.command
    owners = parse_qs(urlsplit(handler.path).query, keep_blank_values=True).get("owner")

    def check_owner():
        if handler.user(db)[0]["id"] != uid or owners != [uid]:
            raise ApiError(409, "账号已切换，请刷新页面")

    # Pin reads to the checked snapshot and writes to the checked transaction.
    # IMAP verification can take 25 seconds. Release its preflight read before
    # contacting the mailbox and recheck under the eventual write lock.
    verify = method == "POST" and (path == "/api/mail/accounts" or path.endswith("/credentials"))
    if owners is not None:
        db.execute("BEGIN" if method == "GET" or verify else "BEGIN IMMEDIATE")
        check_owner()
        if verify:
            db.commit()
    recheck = check_owner if owners is not None else None
    status = 200
    try:
        if path == "/api/admin/mail-stats" and method == "GET":
            result = mail_admin.stats(handler, db, uid, ApiError)
        elif path == "/api/mail/ignored-items" and method == "GET":
            result = dict(items=mail_reuse.ignored_items(db, uid))
        elif path in ("/api/mail/ignored-senders", "/api/mail/ignored-senders/remove"):
            result = mail_feedback.ignored(db, uid, method, path.endswith("/remove"), body)
        elif (match := re.fullmatch(r"/api/mail/accounts/([^/]+)/debug/recent", path)) and method == "GET":
            result = mail_admin.recent(db, uid, match[1])
        elif path == "/api/mail/providers" and method == "GET":
            providers = [dict(id=p.id, label=p.label, domains=list(p.domains), password_label=p.password_label,
                              help_url=p.help_url) for p in mail_providers.enabled_providers()]
            result = dict(contract_version=spec.VERSION, providers=providers, consent_version=spec.CONSENT)
        elif path == "/api/mail/types" and method == "GET":
            result = dict(contract_version=spec.VERSION, types=[
                dict(id=k, label=v[0], description=v[1], default=v[2], kind=v[3], configurable=k in spec.DEFAULTS)
                for k, v in spec.TYPES.items()])
        elif path == "/api/mail/profile" and method in ("GET", "PUT"):
            result = mail_profile.get(db, uid) if method == "GET" else mail_profile.save(db, uid, body)
        elif path == "/api/mail/accounts" and method == "GET":
            rows = db.execute("SELECT * FROM mail_accounts WHERE user_id=? ORDER BY bound_at", (uid,))
            result = dict(contract_version=spec.VERSION, accounts=[store.view(db, r) for r in rows], limit=5)
        elif path == "/api/mail/accounts" and method == "POST":
            result, status = bind(db, uid, body, database, ApiError, check_owner=recheck), 201
            if result["trial"]["state"] == "running":
                mail_sync.launch(database, result["account_id"], ApiError, mail_trial.run)
        elif (match := re.fullmatch(r"/api/mail/accounts/([^/]+)/trial(/decision|/rerun)?", path)):
            acc = store.account(db, uid, match[1])
            if method == "GET" and not match[2]:
                result = mail_trial.view(db, acc)
            elif method == "POST" and match[2] == "/rerun":
                result, status = mail_trial.rerun(db, acc, body, database, ApiError), 202
            elif method == "POST" and match[2] == "/decision":
                result = mail_trial.decide(db, acc, body, database, ApiError)
            else:
                raise store.MailError("not_found")
        else:
            match = re.fullmatch(r"/api/mail/accounts/([^/]+)/(credentials|resume|remove)", path)
            if not match or method != "POST":
                raise store.MailError("not_found")
            result = update(db, uid, match[1], match[2], body, database, ApiError, check_owner=recheck)
        # Enrich the response only, never the stored profile or decision receipt.
        if (owners is not None or method == "GET" and path.startswith("/api/mail/")
                or path == "/api/mail/profile" or "/trial/" in path):
            result = dict(result, owner=uid)
    except store.MailError as error:
        db.rollback()
        if error.payload["code"] == "busy":
            handler.retry_after = 1
        status, result = error.status, dict(error=error.payload)
    handler.reply(status, result)
    return True
