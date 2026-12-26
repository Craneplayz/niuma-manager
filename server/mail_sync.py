"""Durable per-mail progress. IMAP reads and model calls run outside write transactions."""
import json
import threading
import time
from datetime import datetime
from email.errors import MessageError
from functools import partial

import recognition
import push_reminders
import usage
import runtime_environment
import source_sync
import mail_profile
from mail_connection import session
from mail_imap import InvalidMime, MessageVanished
from mail_filters import header_filter, headers, model_text, sensitive_mail
from mail_store import MailError, digest, new_id, timestamp
from mail_tasks import BEIJING, PublishPlan, publication_source, request_for, result_outcome
from source_jobs import connection
from server import mail_history
from server.model_queue import CONCURRENCY, QUEUE_LIMIT


class Detached(Exception):
    """A binding was removed or its credentials were replaced during a network operation."""


MODEL_BACKOFF = (.5, 1)
MODEL_BUDGET = 90
MODEL_ATTEMPT_SECONDS = 60
TRANSIENT_MODEL_CODES = {"agent_unavailable", "agent_timeout"}


def recognize_with_retry(request, ApiError, *, on_admitted, backoff=MODEL_BACKOFF, before_retry=None):
    deadline = time.monotonic() + MODEL_BUDGET
    delays = iter(backoff)

    def retry():
        delay = next(delays, None)
        if delay is None or time.monotonic() + delay >= deadline:
            return False
        time.sleep(delay)  # The model slot and database writer have both been released.
        return time.monotonic() < deadline and (before_retry is None or before_retry())

    while True:
        try:
            result = recognition.recognize(request, ApiError, on_admitted=on_admitted,
                deadline=min(deadline, time.monotonic() + MODEL_ATTEMPT_SECONDS))
        except (ApiError, TimeoutError) as error:
            diagnostic = getattr(error, "diagnostic", None)
            retryable = getattr(error, "retryable", diagnostic in (None, "model_busy", "model_unavailable", "model_timeout"))
            transient = isinstance(error, TimeoutError) or (getattr(error, "code", None) in TRANSIENT_MODEL_CODES and retryable)
            if transient and retry():
                continue
            raise
        errors = result.get("errors")
        transient = errors and all(e.get("retryable") is True and e.get("code") in TRANSIENT_MODEL_CODES for e in errors)
        if result.get("status") != "failed" or not transient or not retry():
            return result


def guard(db, acc):
    row = db.execute("SELECT * FROM mail_accounts WHERE account_id=? AND user_id=? AND credential_version=?",
                     (acc["account_id"], acc["user_id"], acc["credential_version"])).fetchone()
    if not row:
        raise Detached()
    return row


def discover(db, acc, uid, received, mail, now):
    aid, validity = acc["account_id"], acc["validity"]
    key = digest(mail["message_id"]) if mail else None
    with db:
        db.execute("BEGIN IMMEDIATE")
        guard(db, acc)
        row = db.execute("SELECT * FROM mail_messages WHERE account_id=? AND validity=? AND uid=?",
                         (aid, validity, uid)).fetchone()
        if not row and key:
            row = db.execute("SELECT * FROM mail_messages WHERE account_id=? AND message_hash=? AND validity!=?",
                             (aid, key, validity)).fetchone()
            if row:
                db.execute("UPDATE mail_messages SET validity=?,uid=? WHERE mail_id=?", (validity, uid, row["mail_id"]))
        db.execute("UPDATE mail_accounts SET next_uid=max(next_uid,?) WHERE account_id=?", (uid + 1, aid))
        if not row and received < acc["since"]:
            return None
        if row:
            return row["mail_id"] if row["state"] in ("pending", "held") else None
        mid = new_id("m")
        db.execute("""INSERT INTO mail_messages(mail_id,user_id,account_id,validity,uid,message_hash,received,created,sender_domain)
            VALUES(?,?,?,?,?,?,?,?,?)""", (mid, acc["user_id"], aid, validity, uid, key, received, now,
                                          mail["sender_domain"] if mail else ""))
        if runtime_environment.environment() in ("development", "test") and mail:
            # Keep the diagnostic outcome without retaining a code from the subject.
            subject = "" if sensitive_mail(mail) else mail["subject"]
            db.execute("INSERT INTO mail_debug VALUES(?,?,?,?,?)",
                       (acc["user_id"], aid, mid, subject, mail["sender_address"]))
            db.execute("""DELETE FROM mail_debug WHERE account_id=? AND mail_id NOT IN
                (SELECT mail_id FROM mail_messages WHERE account_id=? ORDER BY received DESC,uid DESC LIMIT 200)""", (aid, aid))
        return mid


def finish(db, acc, mid, reason, category=None, attachments=0):
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    guard(db, acc)
    usage.record(db, acc["user_id"], "mail_processed", metadata=dict(account_id=acc["account_id"], reason=reason))
    db.execute("UPDATE mail_messages SET state=?,reason=?,category=?,attachments=? WHERE mail_id=?",
               ("failed" if reason == "failed" else "done", reason, category, attachments, mid))
    db.execute("""UPDATE mail_accounts SET latest=max(coalesce(latest,0),(SELECT received FROM mail_messages WHERE mail_id=?))
        WHERE account_id=?""", (mid, acc["account_id"]))


def reserve(db, acc, mid, now, check_run):
    aid = acc["account_id"]
    day = datetime.fromtimestamp(now, BEIJING).date().isoformat()
    with db:
        db.execute("BEGIN IMMEDIATE")
        guard(db, acc)
        msg = db.execute("SELECT * FROM mail_messages WHERE mail_id=?", (mid,)).fetchone()
        if msg["attempts"] >= 3:
            finish(db, acc, mid, "failed")
            mail_history.check_error(db, acc, check_run, mid)
            return False
        prior = db.execute("SELECT 1 FROM mail_admissions WHERE mail_id=? AND day=?", (mid, day)).fetchone()
        used = db.execute("SELECT count(*) FROM mail_admissions WHERE account_id=? AND day=? AND standard=1",
                          (aid, day)).fetchone()[0]
        standard = msg["release_day"] != day
        if not prior and standard and used >= 100:
            db.execute("UPDATE mail_messages SET state='held' WHERE mail_id=?", (mid,))
            db.execute("UPDATE mail_accounts SET state='paused_volume' WHERE account_id=?", (aid,))
            return False
        db.execute("""INSERT INTO mail_admissions VALUES(?,?,?,?,?,1) ON CONFLICT(mail_id,day)
            DO UPDATE SET calls=calls+1""", (acc["user_id"], aid, mid, day, int(standard)))
        db.execute("""UPDATE mail_messages SET state='pending',admitted=coalesce(admitted,?),attempts=attempts+1
            WHERE mail_id=?""", (now, mid))
        return msg["attempts"] + 1


def recognize_one(path, acc, mid, mail, body, received, attachments, clock, ApiError, previous, profile, header_type, check_run, attempt):
    text, quality = model_text(body)
    request = request_for(mid, mail, text, quality, received, profile, header_type)
    source = publication_source(acc, mail, mid, received)
    with connection(path) as db:
        def admitted():
            with db:
                db.execute("BEGIN IMMEDIATE")
                guard(db, acc)
                usage.record(db, acc["user_id"], "mail_model_call", metadata=dict(account_id=acc["account_id"]))

        def failure():
            guard(db, acc)
            row = db.execute("SELECT attempts FROM mail_messages WHERE mail_id=?", (mid,)).fetchone()
            if row["attempts"] >= 3:
                finish(db, acc, mid, "failed", attachments=attachments)
        def publish(db, req, result):
            if result["status"] == "failed":
                failure()
                mail_history.attach(db, acc["user_id"], req["request_id"], None)
                mail_history.check_error(db, acc, check_run, mid, next(iter(result["errors"]), None))
                return
            plan = PublishPlan(db, acc["user_id"], source, clock())
            recognition.publish_results(db, acc["user_id"], req, ApiError, source="邮箱", mail_plan=plan)
            reason, _ = result_outcome(result, plan.expired)
            finish(db, acc, mid, reason, attachments=attachments)
            db.execute("UPDATE mail_messages SET tasks=?,notices=?,duplicates=?,expired=? WHERE mail_id=?",
                       (plan.tasks, plan.notices, plan.duplicates, plan.expired, mid))
            group, started = check_run
            mail_history.attach(db, acc["user_id"], req["request_id"], group)
            if plan.tasks or plan.notices or mail_history.updated_task(db, acc["user_id"], req["request_id"]):
                mail_history.save_run(db, acc, group, "check", started)
        try:
            # A fresh scheduled message can retry now; keep its third attempt for the next check.
            recognize = partial(recognize_with_retry, backoff=MODEL_BACKOFF[:1] if attempt == 1 else (),
                                before_retry=lambda: reserve(db, acc, mid, clock(), check_run))
            recognition.process_batch(db, acc["user_id"], request, ApiError, retry=True,
                                      before_save=lambda conn: guard(conn, acc), on_admitted=admitted,
                                      mail_recognize=recognize,
                                      mail_publish=publish, mail_original=body, mail_source=source,
                                      mail_wait=previous.join if previous else None)
            db.commit()
        except Detached:
            db.rollback()
        except Exception as exc:
            db.rollback()
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    failure()
                    mail_history.check_error(db, acc, check_run, mid, getattr(exc, "_recognition_failure", None))
            except Detached:
                pass
        finally:
            if previous:
                previous.join()  # Preserve UID order even when an earlier model call fails.


def scan(path, acc, inbox, clock, ApiError, jobs, check_run):
    aid = acc["account_id"]
    with connection(path) as db:
        validity, _ = inbox.watermark()
        if validity != acc["validity"]:
            with db:
                db.execute("BEGIN IMMEDIATE")
                guard(db, acc)
                db.execute("UPDATE mail_accounts SET validity=?,next_uid=1,since=coalesce(latest,since) WHERE account_id=?",
                           (validity, aid))
        acc = guard(db, acc)
        pending = db.execute("""SELECT uid,received,validity FROM mail_messages WHERE account_id=?
            AND state IN ('held','pending')""", (aid,)).fetchall()
        since = min([acc["since"], *(r["received"] for r in pending if r["validity"] != validity)])
        uids = set(inbox.uids(acc["next_uid"], since=since))
        uids.update(r["uid"] for r in pending if r["validity"] == validity)
        ignores = {r[0] for r in db.execute("SELECT sender_address FROM mail_ignored WHERE account_id=?", (aid,))}
        for uid, fetched in inbox.read_headers(sorted(uids), lambda: guard(db, acc)):
            if fetched is None:
                continue
            guard(db, acc)
            try:
                received, raw = fetched
                try:
                    mail = headers(raw)
                except (MessageError, ValueError, IndexError):
                    mail = None
                # Track an unreadable header by UID without admitting its contents.
                mid = discover(db, acc, uid, received, mail, clock())
                if not mid:
                    continue
                if mail is None:
                    raise InvalidMime()
                profile = mail_profile.get(db, acc["user_id"], received)
                reason, category = header_filter(mail, profile["types"], ignores)
                attachments = 0
                if reason is None:
                    guard(db, acc)
                    body, attachments = inbox.text(uid)
                    if sensitive_mail(mail, body):
                        reason = "sensitive"
            except MessageVanished:
                continue
            except InvalidMime:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    guard(db, acc)
                    db.execute("UPDATE mail_messages SET attempts=attempts+1 WHERE mail_id=?", (mid,))
                    if db.execute("SELECT attempts FROM mail_messages WHERE mail_id=?", (mid,)).fetchone()[0] >= 3:
                        finish(db, acc, mid, "failed")
                    mail_history.check_error(db, acc, check_run, mid)
                continue
            if reason:
                with db:
                    finish(db, acc, mid, reason, category, attachments)
            elif attempt := reserve(db, acc, mid, clock(), check_run):
                if len(jobs) >= CONCURRENCY + QUEUE_LIMIT:
                    jobs.pop(0).join()
                previous = jobs[-1] if jobs else None
                job = threading.Thread(target=recognize_one, daemon=True,
                    args=(path, acc, mid, mail, body, received, attachments, clock, ApiError, previous, profile, category, check_run, attempt))
                job.start()
                jobs.append(job)


def check(path, aid, ApiError, now=None):
    clock = time.time if now is None else lambda: now
    started = clock()
    with connection(path) as db:
        acc = db.execute("SELECT * FROM mail_accounts WHERE account_id=? AND state='active'", (aid,)).fetchone()
        if not acc:
            return
        password = source_sync.cipher(path.parent / "credential.key", ApiError).decrypt(acc["secret"]).decode()
        jobs = []
        check_run = (new_id("mc"), timestamp(started))
        try:
            try:
                with session(acc["address"], password, wait=True, check_binding=lambda: guard(db, acc)) as inbox:
                    scan(path, acc, inbox, clock, ApiError, jobs, check_run)
            finally:
                for job in jobs:
                    job.join()
            db.execute("BEGIN IMMEDIATE")
            guard(db, acc)
            mail_history.remember(db, acc, check_run[0], "check", check_run[1])
            db.execute("""UPDATE mail_accounts SET last_check=?,next_check=?,last_error=NULL,first_error=NULL
                WHERE account_id=?""", (started, started + 3600, aid))
        except Detached:
            return
        except MailError as error:
            try:
                db.execute("BEGIN IMMEDIATE")
                guard(db, acc)
            except Detached:
                return
            mail_history.remember(db, acc, check_run[0], "check", check_run[1], error.payload["code"])
            if error.payload["code"] in ("auth_failed", "imap_disabled"):
                db.execute("UPDATE mail_accounts SET state='paused_auth',last_check=?,first_error=NULL,last_error=NULL WHERE account_id=?", (started, aid))
            else:
                first = acc["first_error"] if acc["first_error"] is not None else started
                last = dict(code=error.payload["code"], message=error.payload["message"],
                            at=timestamp(started), persistent=started - first >= 86400)
                db.execute("UPDATE mail_accounts SET last_check=?,next_check=?,first_error=?,last_error=? WHERE account_id=?",
                           (started, started + 3600, first, json.dumps(last), aid))
        finally:
            if not db.in_transaction:
                db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM mail_accounts WHERE account_id=?", (aid,)).fetchone():
                push_reminders.queue_mail_summary(db, acc["user_id"], aid, clock())


_running = set()
_lock = threading.Lock()


def launch(path, aid, ApiError, run=check):
    key = (str(path), aid, run.__name__)
    with _lock:
        if key in _running:
            return
        _running.add(key)
    def work():
        try:
            run(path, aid, ApiError)
        except (Detached, MailError):
            pass
        finally:
            with _lock:
                _running.discard(key)
    threading.Thread(target=work, daemon=True).start()


def tick(path, ApiError):
    import mail_trial
    with connection(path) as db:
        accounts = db.execute("SELECT account_id FROM mail_accounts WHERE state='active' AND next_check<=?",
                              (time.time(),)).fetchall()
        trials = db.execute("""SELECT a.account_id,t.state,t.trial_id FROM mail_accounts a JOIN mail_trials t
            USING(user_id,address) WHERE t.state='running' OR EXISTS(SELECT 1 FROM mail_trial_messages m
            WHERE m.trial_id=t.trial_id AND missed='pending' AND retry_at<=?)""", (time.time(),)).fetchall()
    for row in accounts:
        launch(path, row["account_id"], ApiError)
    for row in trials:
        launch(path, row["account_id"], ApiError, mail_trial.run if row["state"] == "running" else mail_trial.force_missed)
