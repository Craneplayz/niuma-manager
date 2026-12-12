"""Content-free administrator counts and the owner's test-environment diagnostics."""
import time
from collections import Counter
from urllib.parse import parse_qs, urlsplit

import runtime_environment
import usage
from contracts import mail_import as spec
from mail_store import MailError, account, timestamp


REASONS = ("auto_reply", "ignored_sender", "category_ignored", "sensitive", "no_items", "has_items", "expired", "failed")


def recent(db, uid, aid):
    if runtime_environment.environment() not in ("development", "test"):
        raise MailError("not_found")
    account(db, uid, aid)
    rows = db.execute("""SELECT d.subject,d.sender_address,m.received,m.reason,m.attempts
        FROM mail_debug d JOIN mail_messages m USING(mail_id,user_id,account_id)
        WHERE d.account_id=? AND d.user_id=? AND m.reason IS NOT NULL
        ORDER BY m.received DESC,m.uid DESC LIMIT 200""", (aid, uid))
    return dict(messages=[dict(subject=r["subject"], sender_address=r["sender_address"], received_at=timestamp(r["received"]),
                               reason=r["reason"], attempts=r["attempts"]) for r in rows])


def stats(handler, db, uid, ApiError):
    if not usage.admin(uid, db):
        raise ApiError(403, "此账号没有后台访问权限")
    query = parse_qs(urlsplit(handler.path).query, keep_blank_values=True)
    try:
        days = int(query.get("days", ["14"])[0])
        if days < 1:
            raise ValueError()
        end = time.time()
        start = end - days * 86400
        period = {"from": timestamp(start), "to": timestamp(end)}
    except (OverflowError, OSError, ValueError):
        raise MailError("invalid_request") from None
    if not db.in_transaction:
        db.execute("BEGIN")
    states = dict(db.execute("SELECT state,count(*) FROM mail_accounts GROUP BY state"))
    accounts = {k: states.get(k, 0) for k in ("active", "paused_auth", "paused_volume")}
    accounts["bound"] = sum(accounts.values())
    reasons = dict.fromkeys(REASONS, 0)
    totals = Counter()
    rows = db.execute("""SELECT event,json_extract(metadata,'$.reason'),json_extract(metadata,'$.flagged'),sum(quantity)
        FROM usage_events WHERE event GLOB 'mail_*' AND julianday(occurred_at) BETWEEN julianday(?) AND julianday(?)
        GROUP BY 1,2,3""", (period["from"], period["to"]))
    for event, reason, flagged, count in rows:
        totals[event] += count
        totals[event, bool(flagged)] += count
        if event == "mail_processed" and reason in reasons:
            reasons[reason] = count
    items = dict(added=totals["mail_item_added"], flagged=totals["mail_item_added", True], kept=totals["mail_item_kept"],
                 deleted_flagged=totals["mail_item_deleted", True], deleted_unflagged=totals["mail_item_deleted", False],
                 duplicates_skipped=totals["mail_duplicate_skipped"])
    return dict(contract_version=spec.VERSION, range=period, accounts=accounts,
                mails=dict(processed=sum(reasons.values()), by_reason=reasons), items=items,
                trials=trial_counts(db, period), learned_ignores=totals["mail_sender_learned"],
                model_calls=totals["mail_model_call"])


def trial_counts(db, period):
    row = db.execute("""SELECT count(*),sum(json_extract(metadata,'$.skipped')),
        sum(NOT json_extract(metadata,'$.skipped') AND NOT json_extract(metadata,'$.selection_changed'))
        FROM usage_events WHERE event='mail_trial_decided' AND julianday(occurred_at) BETWEEN julianday(?) AND julianday(?)""",
        (period["from"], period["to"])).fetchone()
    reruns = db.execute("""SELECT count(*) FROM mail_reruns
        WHERE julianday(started,'unixepoch') BETWEEN julianday(?) AND julianday(?)""",
        (period["from"], period["to"])).fetchone()[0]
    return dict(reruns=reruns, decided=row[0], skipped=row[1] or 0, default_accepted=row[2] or 0)
