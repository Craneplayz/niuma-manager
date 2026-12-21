"""Mail publication decisions applied by the shared recognition transaction."""
import json
import os
import unicodedata
from collections import Counter
from datetime import datetime, time, timedelta, timezone

from contracts import mail_import as spec
import mail_profile
import mail_feedback
import usage
import recognition
from mail_filters import decode_sender_name
from mail_store import digest, timestamp


BEIJING = timezone(timedelta(hours=8))
CHANGES = ("update", "postpone", "cancel")


def due_at(due):
    if not due:
        return None
    day = datetime.fromisoformat(due["date"]).date()
    clock = time.fromisoformat(due["time"]) if due["precision"] == "datetime" else time(23, 59)
    return datetime.combine(day, clock, BEIJING).timestamp()


def title_score(left, right):
    def normalize(text):
        width = "".join(unicodedata.normalize("NFKC", c) if unicodedata.east_asian_width(c) == "F" else c
                        for c in text)
        return "".join(c for c in width.lower()
                       if not c.isspace() and not unicodedata.category(c).startswith("P"))
    a, b = normalize(left), normalize(right)
    if a == b:
        return float(bool(a))
    x, y = (Counter(zip(text, text[1:])) for text in (a, b))
    return 2 * sum((x & y).values()) / max(1, sum(x.values()) + sum(y.values()))


def thread_keys(mail):
    return {digest(ref) for ref in [mail["message_id"], *mail["references"]] if ref}


def publication_source(acc, mail, mid, received):
    origin = dict(accountId=acc["account_id"], mailId=mid, address=acc["address"],
                  senderName=decode_sender_name(mail["sender_name"]), senderAddress=mail["sender_address"],
                  subject=mail["subject"], receivedAt=timestamp(received))
    return dict(origin=origin, threads=sorted(thread_keys(mail)))


def same_date(left, right):
    return (left.get("due") or {}).get("date") == (right.get("due") or {}).get("date")


def threshold():
    return float(os.environ.get("NIUMA_MAIL_DICE_THRESHOLD", "0.6"))


def match(db, user, draft, hashes, change=False, extra=(), thread=(), exclude=(), request_id=None):
    thread = set(thread)
    for key in hashes:
        thread.update(r[0] for r in db.execute("SELECT task_id FROM mail_threads WHERE user_id=? AND message_hash=?", (user, key)))
    row = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (user,)).fetchone()
    tasks = [*(json.loads(row[0]) if row else []), *extra]
    eligible = (t for t in tasks if t["id"] not in exclude and not (request_id and any(
        h.get("requestId") == request_id for h in (t.get("recognitionHistory") or []) if isinstance(h, dict))))
    return best_match(eligible, draft, change, thread)


def best_match(tasks, draft, change, thread):
    minimum = threshold()
    candidates = []
    for task in tasks:
        if task.get("recycleBin") or task.get("status") == "cancelled":
            continue
        if not change and not same_date(task, draft):
            continue
        same_thread = task["id"] in thread
        score = title_score(draft["title"], task.get("title", ""))
        if same_thread or score >= minimum:
            candidates.append((same_thread, score, task["id"]))
    return max(candidates)[2] if candidates else None


def request_for(mail_id, mail, body, quality, received, profile=None, header_type=None):
    input_id = "mail:" + mail_id
    published = dict(value=timestamp(received), precision="datetime", basis="source")
    context = dict(input_id=input_id + ":header", platform="email", source_url=None, source_label="邮件头",
                   timezone="Asia/Shanghai", published_at=published,
                   text="\n".join((mail["subject"], decode_sender_name(mail["sender_name"]),
                                   mail["date"] or timestamp(received))))
    signals = dict(bulk=mail.get("bulk") if mail.get("bulk") in ("list", "bulk") else None,
                   auto=mail.get("auto") if mail.get("auto") in ("auto-replied", "auto-generated") else None,
                   unsubscribe=bool(mail.get("unsubscribe")), to_count=mail.get("to_count"))
    profile = profile or mail_profile.empty()
    record = dict(mail_profile={k: profile[k] for k in ("identity", "types", "notes")}, input_id=input_id, platform="email", source_item_id=mail_id, text=body or mail["subject"],
                  text_quality=quality, source_label="邮箱", source_url=None, published_at=published,
                  collected_at=timestamp(received), timezone="Asia/Shanghai", timezone_basis="source",
                  context=[context], course_or_project=None, upstream_hints=dict(header_type=header_type, headers=signals))
    return dict(contract_version="0.2", request_id=input_id + ":v2", records=[record])


def legacy_type(category, kind):
    if category == "course_admin":
        return "course_change" if kind == "notice" else "course_work"
    return {"school_admin": "admin", "promotion": "digest", "activity": "activity",
            "code_platform": "code_platform"}.get(category, "other")


def item_timing(candidate, draft, now):
    # Already-saved v1 candidates only carry a deadline.
    due = due_at(draft["due"])
    valid = candidate.get("valid_until", timestamp(due))
    expired = valid is not None and datetime.fromisoformat(valid.replace("Z", "+00:00")).timestamp() < now - (86400 if due is not None else 0)
    return dict(valid_until=valid, expired=expired)


def result_outcome(result, expired):
    if result["tasks"]:
        return ("expired" if expired == len(result["tasks"]) else "has_items"), None
    for warning in result["record_results"][0]["warnings"]:
        if warning.startswith(spec.IGNORED_TYPE_PREFIX):
            kind = warning[len(spec.IGNORED_TYPE_PREFIX):]
            if kind in spec.TYPES and kind != "other":
                return "category_ignored", kind
    return "no_items", None


class PublishPlan:
    def __init__(self, db, user, source, now, *, decision=None, legacy_category=None):
        self.decision, self.legacy_category = decision, legacy_category or source.get("category")
        self.db, self.user, self.now = db, user, now
        self.origin, self.threads = source["origin"], source["threads"]
        self.expired = self.duplicates = self.tasks = self.notices = 0
        self.added_ids = []
        self.matched = set()

    def __call__(self, row, candidate, draft):
        if self.decision is None and item_timing(candidate, draft, self.now)["expired"]:
            self.expired += 1
            return None
        change = candidate["notice_type"] in CHANGES
        target = match(self.db, self.user, draft, self.threads, change, exclude=self.matched, request_id=row["request_id"])
        category = candidate.get("type") or legacy_type(self.legacy_category, candidate["content_type"])
        fields = dict(mailOrigin=dict(self.origin, type=category))
        draft["content_type"] = spec.TYPES[category][3]
        if draft["due"] is None and candidate.get("valid_until"):
            local = datetime.fromisoformat(candidate["valid_until"].replace("Z", "+00:00")).astimezone(BEIJING)
            fields["eventAt"] = dict(date=local.date().isoformat(), precision="datetime", time=local.strftime("%H:%M"))
        if change and target:
            fields["relatedTaskId"] = target
        if self.decision == "missed" or self.decision is None and candidate["needs_review"]:
            fields["reviewPending"] = True
        return fields, None if change else target

    def record_trial_counts(self):
        self.db.execute("""UPDATE mail_trial_messages SET added_account=?,tasks=tasks+?,notices=notices+?,
            duplicates=duplicates+? WHERE user_id=? AND mail_id=?""",
            (self.origin["accountId"], self.tasks, self.notices, self.duplicates, self.user, self.origin["mailId"]))

    def link(self, task_id, merge_id, draft, fields):
        self.matched.add(task_id)  # Independent items in this mail cannot consume the same target.
        for key in self.threads:
            self.db.execute("INSERT OR IGNORE INTO mail_threads VALUES(?,?,?)", (self.user, key, task_id))
        if merge_id:
            usage.record(self.db, self.user, "mail_duplicate_skipped", metadata=dict(account_id=self.origin["accountId"]))
            self.duplicates += 1
            return
        self.added_ids.append(task_id)
        urgent = None
        if draft["content_type"] == "notice":
            self.notices += 1
        else:
            self.tasks += 1
            stamp = due_at(draft["due"])
            if self.decision is None and stamp is not None and self.now <= stamp <= self.now + 48 * 3600:
                urgent = stamp
        origin = fields["mailOrigin"]
        mail_feedback.added(self.db, self.user, task_id, origin, origin["type"], bool(fields.get("reviewPending")),
                            draft["content_type"], urgent, self.decision == "confirmed")
