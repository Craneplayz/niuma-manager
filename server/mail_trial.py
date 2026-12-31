"""One read-only trial per owner/address, followed by one atomic selection."""
import json
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from email.errors import MessageError

import mail_profile
import mail_store as store
import mail_sync as sync
import recognition
import source_sync
import usage
from server import mail_history
from contracts import mail_import as spec
from server import event_store
from mail_filters import decode_sender_name, header_filter, headers, model_text, sensitive_mail
from mail_imap import MessageVanished
from mail_tasks import (BEIJING, CHANGES, PublishPlan, due_at, event_at, item_timing, legacy_type, mark_rebuilt_mail, preview_matcher,
                        publication_source, request_for, result_outcome, thread_keys)
from source_jobs import connection


def result_rows(db, tid):
    return db.execute("""SELECT mail_id,received,header,model,category,reason,items,
        CASE WHEN model=0 THEN l1 ELSE model_ignored_type END AS ignored_type
        FROM mail_trial_messages WHERE trial_id=? ORDER BY uid DESC""", (tid,)).fetchall()


def origin(row):
    header = json.loads(row["header"]) if row["header"] else {}
    return dict(mail_id=row["mail_id"], subject=header.get("subject", ""),
                sender_name=decode_sender_name(header.get("sender_name", "")),
                sender_address=header.get("sender_address", ""), received_at=store.timestamp(row["received"]))


def view(db, acc):
    if not db.in_transaction:
        db.execute("BEGIN")
    trial = store.trial(db, acc)
    messages = result_rows(db, trial["trial_id"])
    total = trial["total"] or 0
    sensitive = total - len(messages)
    items, unextracted = [], []
    for row in messages:
        if row["reason"] is None:
            continue
        mail = origin(row)
        for item in json.loads(row["items"]):
            del item["storage_id"]
            if "type" not in item:  # Display saved 0.1 results without changing a prior decision.
                item["type"] = legacy_type(row["category"], item["content_type"])
                item["content_type"] = spec.TYPES[item["type"]][3]
                item["valid_until"] = store.timestamp(due_at(item["due"]))
            items.append(dict(item, mail=mail))
        if row["reason"] != "has_items":
            entry = dict(mail, reason=row["reason"])
            if row["reason"] == "category_ignored" and row["ignored_type"] in spec.TYPES and row["ignored_type"] != "other":
                entry["type"] = row["ignored_type"]
            unextracted.append(entry)
    items.sort(key=lambda i: (i["expired"], i["due"] is None, due_at(i["due"]) or 0))
    return dict(contract_version=spec.VERSION, account_id=acc["account_id"], state=trial["state"],
                run=trial["run"], reruns_left=remaining(db, trial, time.time()),
                progress=dict(total=total, done=sensitive + sum(r["reason"] is not None for r in messages)),
                summary=dict(scanned=sensitive + sum(r["header"] is not None for r in messages),
                             filtered=sum(r["reason"] not in (None, "failed") and not r["model"] for r in messages),
                             sensitive=sensitive, recognized=sum(r["model"] for r in messages),
                             items=len(items), expired_items=sum(i["expired"] for i in items)),
                items=items, unextracted=unextracted,
                decision=json.loads(trial["decision"]) if trial["decision"] else None)


def remaining(db, trial, now):
    if trial["decision"]:
        return 0
    start = datetime.fromtimestamp(now, BEIJING).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    used = db.execute("SELECT count(*) FROM mail_reruns WHERE trial_id=? AND started>=? AND started<?",
                      (trial["trial_id"], start, start + 86400)).fetchone()[0]
    return max(0, 3 - used)


def rerun(db, acc, body, path, ApiError):
    if body:
        raise store.MailError("invalid_request")
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    acc = store.account(db, acc["user_id"], acc["account_id"])
    trial = store.trial(db, acc)
    if trial["decision"]:
        raise store.MailError("decision_conflict")
    if trial["state"] == "running":
        raise store.MailError("trial_not_ready")
    messages = db.execute("""SELECT mail_id,header IS NULL AS unread,l1 FROM mail_trial_messages
        WHERE trial_id=?""", (trial["trial_id"],)).fetchall()
    now = time.time()
    if not remaining(db, trial, now):
        raise store.MailError("rerun_limited")
    profile = mail_profile.get(db, acc["user_id"], now)
    for row in messages:
        # Preserve original L1 exclusions, except for the configurable header type.
        l1 = row["l1"]
        if l1 == "blocked":  # Older trials retained headers for fixed security exclusions.
            db.execute("DELETE FROM mail_trial_messages WHERE mail_id=?", (row["mail_id"],))
            continue
        reason = l1 if l1 in ("auto_reply", "ignored_sender") else None
        if l1 == "code_platform" and not profile["types"]["code_platform"]:
            reason = "category_ignored"
        db.execute("UPDATE mail_trial_messages SET reason=?,model=?,model_ignored_type=NULL,items='[]' WHERE mail_id=?",
                   (reason, int(reason is None and not row["unread"]), row["mail_id"]))
    db.execute("INSERT INTO mail_reruns VALUES(?,?,?,?)", (acc["user_id"], trial["trial_id"], trial["run"] + 1, now))
    db.execute("UPDATE mail_trials SET run=run+1,state='running' WHERE trial_id=?", (trial["trial_id"],))
    result = view(db, acc)
    db.commit()
    sync.launch(path, acc["account_id"], ApiError, run)
    return result


def request(row, profile, run, missed=False):
    mail = json.loads(row["header"])
    text, quality = model_text(row["body"])
    header_type = row["l1"] if row["l1"] == "code_platform" else None
    req = request_for(row["mail_id"], mail, text, quality, row["received"], profile, header_type)
    req["request_id"] += f":trial:{run}"
    if missed:
        req["records"][0]["upstream_hints"]["force_missed"] = True
        req["request_id"] += ":missed"
    return req


def preview_items(db, acc, row, req, result, now, source):
    extra, thread = [], set()
    keys = set(source["threads"])
    for other in db.execute("SELECT header,items FROM mail_trial_messages WHERE trial_id=? AND items!='[]'",
                            (row["trial_id"],)):
        linked = keys & thread_keys(json.loads(other["header"]))
        for item in json.loads(other["items"]):
            extra.append(dict(item, id=item["item_id"], source="邮箱",
                              eventAt=event_at(item.get("due"), item.get("valid_until"))))
            if linked:
                thread.add(item["item_id"])
    stored = {json.loads(r[1])["candidate_id"]: r[0] for r in db.execute(
        "SELECT id,candidate FROM recognition_candidates WHERE user_id=? AND request_id=?",
        (acc["user_id"], req["request_id"]))}
    items, matched = [], set()
    match = None
    for candidate in result["tasks"]:
        draft, _ = recognition.candidate_draft(candidate, req["records"][0], "邮箱")
        change = candidate["notice_type"] in CHANGES
        draft["content_type"] = candidate["content_type"]
        if not change:
            entry = dict(requestId=req["request_id"], storageId=stored[candidate["candidate_id"]])
            preview = dict(draft, eventAt=event_at(draft.get("due"), candidate.get("valid_until")))
            fact = event_store.recognized(db, acc["user_id"], preview, candidate, entry, None)
            mark_rebuilt_mail(fact, source["origin"], keys)
            if match is None:
                match = preview_matcher(db, acc["user_id"], keys, extra=extra, thread=thread, account_id=acc["account_id"])
            target = match(fact, matched)
            if target:
                matched.add(target)
                continue
        item = dict(draft, item_id=store.new_id("ti"), storage_id=stored[candidate["candidate_id"]],
                    type=candidate["type"], **item_timing(candidate, draft, now),
                    needs_review=candidate["needs_review"],
                    evidence=list(dict.fromkeys(e["quote"] for e in candidate["evidence"])))
        items.append(item)
    return items


def fail_missed(db, mid):
    db.execute("""UPDATE mail_trial_messages SET missed=CASE WHEN missed_attempts>=3 THEN 'failed'
        ELSE 'pending' END,retry_at=? WHERE mail_id=?""", (time.time()+3600, mid))


def recognize(path, acc, row, ApiError, missed=False, previous=None):
    with connection(path) as db:
        mid, user, aid = row["mail_id"], acc["user_id"], acc["account_id"]
        trial = store.trial(db, acc)
        at = run_time(db, trial)
        profile = mail_profile.get(db, user, at)
        req = request(row, profile, trial["run"], missed)
        group = mail_history.trial_id(trial)
        source = publication_source(acc, json.loads(row["header"]), mid, row["received"])
        def admitted():
            with db:
                db.execute("BEGIN IMMEDIATE")
                sync.guard(db, acc)
                usage.record(db, user, "mail_model_call", metadata=dict(account_id=aid))
                day = datetime.now(BEIJING).date().isoformat()
                db.execute("""INSERT INTO mail_admissions VALUES(?,?,?,?,0,1)
                    ON CONFLICT(mail_id,day) DO UPDATE SET calls=calls+1""", (user, aid, mid, day))
        def fail():
            sync.guard(db, acc)
            if missed:
                fail_missed(db, mid)
            else:
                db.execute("UPDATE mail_trial_messages SET reason='failed' WHERE mail_id=?", (mid,))
        def publish(db, request_data, result):
            if result["status"] == "failed":
                if missed:
                    mail_history.attach(db, user, request_data["request_id"], None)
                    mail_history.save_error(db, user, group, mid, next(iter(result["errors"]), None))
                else:
                    mail_history.attach(db, user, request_data["request_id"], group)
                fail()
                return
            mail_history.attach(db, user, request_data["request_id"], group)
            if missed:
                mail_history.clear_trial_error(db, user, group, mid)
                plan = PublishPlan(db, user, source, time.time(), decision="missed")
                recognition.publish_results(db, user, request_data, ApiError, source="邮箱", mail_plan=plan)
                plan.record_trial_counts()
                db.execute("UPDATE mail_trial_messages SET missed='done' WHERE mail_id=?", (mid,))
                return
            items = preview_items(db, acc, row, req, result, time.time(), source)
            reason, kind = result_outcome(result, 0)
            if items and all(i["expired"] for i in items):
                reason = "expired"
            db.execute("UPDATE mail_trial_messages SET items=?,reason=?,model_ignored_type=? WHERE mail_id=?",
                       (json.dumps(items), reason, kind, mid))
            db.execute("""UPDATE recognition_candidates SET state='ignored',version=version+1
                WHERE user_id=? AND request_id=? AND state='pending'""", (user, req["request_id"]))
        try:
            recognition.process_batch(db, user, req, ApiError, retry=True, before_save=lambda conn: sync.guard(conn, acc),
                                      mail_recognize=None if missed else sync.recognize_with_retry,
                                      on_admitted=admitted, mail_publish=publish, mail_original=row["body"], mail_source=source,
                                      mail_wait=previous.join if previous else None)
            db.commit()
        except sync.Detached:
            db.rollback()
        except Exception as exc:
            db.rollback()
            with db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    fail()
                    mail_history.save_error(db, user, group, mid, getattr(exc, "_recognition_failure", None))
                except sync.Detached:
                    pass
        finally:
            if previous:
                previous.join()


def run_time(db, trial):
    if trial["run"] == 1:
        return trial["started_at"]
    return db.execute("SELECT started FROM mail_reruns WHERE trial_id=? AND run=?",
                      (trial["trial_id"], trial["run"])).fetchone()[0]


@contextmanager
def snapshot_inbox(db, acc, trial, path, ApiError):
    password = source_sync.cipher(path.parent / "credential.key", ApiError).decrypt(acc["secret"]).decode()
    with sync.session(acc["address"], password, wait=True, check_binding=lambda: sync.guard(db, acc)) as inbox:
        if inbox.watermark()[0] != trial["snapshot_validity"]:
            raise store.MailError("imap_unreachable")
        yield inbox


def cache_original(db, acc, row, entry, inbox, types, ignored):
    mid = row["mail_id"]
    try:
        if entry is None:
            raise MessageVanished()
        received, raw = entry
        mail = headers(raw)
        reason, category = header_filter(mail, types, ignored)
        body = None
        if reason != "sensitive":
            sync.guard(db, acc)
            body, _ = inbox.text(row["uid"])
            if sensitive_mail(mail, body):
                reason = "sensitive"
    except MessageVanished:
        reason = "vanished"
    except (MessageError, ValueError, IndexError):
        # Malformed headers or MIME on this UID must not interrupt the rest of the snapshot.
        reason = "failed"
    with db:
        db.execute("BEGIN IMMEDIATE")
        sync.guard(db, acc)
        if reason == "failed":
            db.execute("UPDATE mail_trial_messages SET reason='failed' WHERE mail_id=?", (mid,))
            if row["missed"] == "pending":
                fail_missed(db, mid)
            return None
        if reason in ("sensitive", "vanished"):
            db.execute("DELETE FROM mail_trial_messages WHERE mail_id=?", (mid,))
            if reason == "vanished":
                db.execute("UPDATE mail_trials SET total=total-1 WHERE trial_id=?", (row["trial_id"],))
            return None
        # Recovering an original after a missed-mail decision preserves the preview's reason.
        preview_reason = row["reason"] or reason
        db.execute("""UPDATE mail_trial_messages SET header=?,body=?,received=?,reason=?,category=?,model=?,l1=?
            WHERE mail_id=?""", (json.dumps(mail), body, received, preview_reason, category,
                                  int(preview_reason is None), category or reason, mid))
        return db.execute("SELECT * FROM mail_trial_messages WHERE mail_id=?", (mid,)).fetchone()


def read_mail(db, acc, trial, inbox):
    tid = trial["trial_id"]
    types = mail_profile.get(db, acc["user_id"], run_time(db, trial))["types"]
    if trial["total"] is None:
        uids = sorted(inbox.uids(last=trial["snapshot_uid"]-1), reverse=True)[:30]
        with db:
            db.execute("BEGIN IMMEDIATE")
            sync.guard(db, acc)
            db.executemany("INSERT INTO mail_trial_messages(mail_id,user_id,trial_id,uid) VALUES(?,?,?,?)",
                           ((store.new_id("m"), acc["user_id"], tid, n) for n in uids))
            db.execute("UPDATE mail_trials SET total=? WHERE trial_id=?", (len(uids), tid))
    ignored = {r[0] for r in db.execute("SELECT sender_address FROM mail_ignored WHERE account_id=?", (acc["account_id"],))}
    messages = db.execute("""SELECT * FROM mail_trial_messages WHERE trial_id=?
        AND reason IS NULL ORDER BY uid DESC""", (tid,)).fetchall()
    unread = [row["uid"] for row in messages if row["header"] is None]
    fetched = inbox.read_headers(unread, lambda: sync.guard(db, acc))
    for row in messages:
        sync.guard(db, acc)
        if row["header"] is None:
            _, entry = next(fetched)
            row = cache_original(db, acc, row, entry, inbox, types, ignored)
        if row is not None and row["reason"] is None:
            yield row


def pending_messages(db, acc, trial, path, ApiError):
    tid = trial["trial_id"]
    scheduled = set()
    unread = db.execute("""SELECT 1 FROM mail_trial_messages WHERE trial_id=? AND reason IS NULL
        AND header IS NULL LIMIT 1""", (tid,)).fetchone()
    if (trial["total"] is None or unread) and trial["snapshot_validity"] is not None:
        try:
            with snapshot_inbox(db, acc, trial, path, ApiError) as inbox:
                for row in read_mail(db, acc, trial, inbox):
                    scheduled.add(row["mail_id"])
                    yield row
            return
        except store.MailError as error:
            if error.payload["code"] in ("auth_failed", "imap_disabled"):
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    sync.guard(db, acc)
                    db.execute("UPDATE mail_accounts SET state='paused_auth' WHERE account_id=?", (acc["account_id"],))
    # A failed IMAP read can coexist with safe originals from an earlier attempt.
    for row in db.execute("""SELECT * FROM mail_trial_messages WHERE trial_id=? AND reason IS NULL
            AND header IS NOT NULL ORDER BY uid DESC""", (tid,)).fetchall():
        if row["mail_id"] not in scheduled:
            yield row


def run(path, aid, ApiError):
    with connection(path) as db:
        acc = db.execute("SELECT * FROM mail_accounts WHERE account_id=?", (aid,)).fetchone()
        if not acc:
            return
        trial = store.trial(db, acc)
        if trial["state"] != "running":
            return
        jobs = []
        try:
            for row in pending_messages(db, acc, trial, path, ApiError):
                if discard_sensitive(db, acc, row):
                    continue
                worker = threading.Thread(target=recognize, daemon=True,
                            args=(path, acc, row, ApiError, False, jobs[-1] if jobs else None))
                worker.start()
                jobs.append(worker)
        except sync.Detached:
            return
        except Exception:
            db.rollback()
        finally:
            for worker in jobs:
                worker.join()
        db.execute("BEGIN IMMEDIATE")
        sync.guard(db, acc)
        store.settle_trial(db, trial["trial_id"])


def decide(db, acc, body, path, ApiError):
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    acc = store.account(db, acc["user_id"], acc["account_id"])
    trial = store.trial(db, acc)
    if trial["state"] != "ready":
        raise store.MailError("trial_not_ready")
    # A legacy client can only attest to the original preview. In particular,
    # an empty skip has no item IDs that could distinguish it from a rerun.
    run = body.get("run", 1)
    if type(run) is not int or run < 1:
        raise store.MailError("invalid_request")
    ids = {k: body.get(k) for k in ("add_item_ids", "missed_mail_ids")}
    skipped = body.get("skipped", False)
    if set(body) - {"run", "add_item_ids", "missed_mail_ids", "skipped"} or any(
            not isinstance(v, list) or not all(isinstance(i, str) for i in v) for v in ids.values()
    ) or not isinstance(skipped, bool) or skipped and any(ids.values()):
        raise store.MailError("invalid_request")
    if run != trial["run"]:
        raise store.MailError("trial_changed")
    added, missed = (set(v) for v in ids.values())
    if trial["decision"]:
        old = json.loads(trial["decision"])
        if (added != set(old["added_item_ids"]) or missed != set(old["missed_mail_ids"])
                or skipped != old.get("skipped", False)):
            raise store.MailError("decision_conflict")
        return json.loads(trial["receipt"])
    result = view(db, acc)
    if added - {i["item_id"] for i in result["items"]} or missed - {m["mail_id"] for m in result["unextracted"]}:
        raise store.MailError("invalid_request")
    # The UI preselects every unexpired item; an unchanged selection is a weaker label.
    changed = not skipped and added != {i["item_id"] for i in result["items"] if not i["expired"]}
    now, saved = time.time(), []
    for row in result_rows(db, trial["trial_id"]):
        items = [i for i in json.loads(row["items"]) if i["item_id"] in added]
        if items:
            source = publication_source(acc, json.loads(row["header"]), row["mail_id"], row["received"])
            plan = PublishPlan(db, acc["user_id"], source, now, decision="confirmed", legacy_category=row["category"])
            for item in items:
                if not db.execute("""UPDATE recognition_candidates SET state='pending'
                        WHERE id=? AND user_id=? AND state='ignored'""", (item["storage_id"], acc["user_id"])).rowcount:
                    continue
                saved_request = db.execute("""SELECT b.request FROM recognition_candidates c JOIN recognition_batches b
                    USING(user_id,request_id) WHERE c.id=? AND c.user_id=?""", (item["storage_id"], acc["user_id"])).fetchone()
                recognition.publish_results(db, acc["user_id"], json.loads(saved_request[0]), ApiError, source="邮箱",
                                            candidate_id=item["storage_id"], mail_plan=plan)
            saved.extend(plan.added_ids)
            plan.record_trial_counts()
        if row["mail_id"] in missed:
            db.execute("UPDATE mail_trial_messages SET missed='pending',retry_at=? WHERE mail_id=?", (now, row["mail_id"]))
    version = db.execute("SELECT version FROM workspace WHERE user_id=? AND name='tasks'", (acc["user_id"],)).fetchone()
    decision = dict(added_item_ids=sorted(added), missed_mail_ids=sorted(missed), skipped=skipped,
                    selection_changed=changed, decided_at=store.timestamp(now))
    usage.record(db, acc["user_id"], "mail_trial_decided",
                 metadata=dict(account_id=acc["account_id"], skipped=skipped, selection_changed=changed))
    receipt = dict(decision=decision, added_task_ids=saved, tasks_version=version[0] if version else 0)
    db.execute("UPDATE mail_trials SET decision=?,receipt=? WHERE trial_id=?",
               (json.dumps(decision), json.dumps(receipt), trial["trial_id"]))
    if not skipped:
        mail_history.save_run(db, acc, mail_history.trial_id(trial), "trial", decision["decided_at"])
        mail_history.remember(db, acc, mail_history.trial_id(trial), "trial", decision["decided_at"])
    db.commit()
    if missed:
        sync.launch(path, acc["account_id"], ApiError, force_missed)
    return receipt


def discard_sensitive(db, acc, row):
    # A prior version may have cached this original. Apply today's privacy
    # rules before admitting a replay, including recovery after a restart.
    if row["l1"] != "blocked" and not sensitive_mail(json.loads(row["header"]), row["body"]):
        return False
    with db:
        db.execute("BEGIN IMMEDIATE")
        sync.guard(db, acc)
        db.execute("DELETE FROM mail_trial_messages WHERE mail_id=? AND trial_id=?", (row["mail_id"], row["trial_id"]))
    return True


def force_missed(path, aid, ApiError):
    with connection(path) as db:
        acc = db.execute("SELECT * FROM mail_accounts WHERE account_id=?", (aid,)).fetchone()
        if not acc:
            return
        trial = store.trial(db, acc)
        pending = db.execute("""SELECT * FROM mail_trial_messages WHERE trial_id=?
            AND missed='pending' ORDER BY uid DESC""", (trial["trial_id"],)).fetchall()
        for row in pending:
            if row["retry_at"] > time.time():
                continue
            mid = row["mail_id"]
            with db:
                db.execute("BEGIN IMMEDIATE")
                sync.guard(db, acc)
                if row["missed_attempts"] >= 3:
                    db.execute("UPDATE mail_trial_messages SET missed='failed' WHERE mail_id=?", (mid,))
                    continue
                db.execute("UPDATE mail_trial_messages SET missed_attempts=missed_attempts+1 WHERE mail_id=?", (mid,))
            if row["header"] is None:
                # The original could not be screened. Only the same mailbox UID may be recovered.
                try:
                    with snapshot_inbox(db, acc, trial, path, ApiError) as inbox:
                        _, entry = next(inbox.read_headers([row["uid"]], lambda: sync.guard(db, acc)))
                        row = cache_original(db, acc, row, entry, inbox, spec.DEFAULTS, set())
                except store.MailError:
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        sync.guard(db, acc)
                        fail_missed(db, mid)
                    continue
            if row is not None and not discard_sensitive(db, acc, row):
                recognize(path, acc, row, ApiError, missed=True)
