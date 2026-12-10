"""Mail publication decisions applied by the shared recognition transaction."""
import json
import os
import unicodedata
from collections import Counter
from datetime import datetime, time, timedelta, timezone

import mail_feedback
import usage
import recognition
from mail_store import digest, timestamp


BEIJING = timezone(timedelta(hours=8))
CHANGES = ("update", "postpone", "cancel")


def due_at(due):
    if not due:
        return None
    day = datetime.fromisoformat(due["date"]).date()
    clock = time.fromisoformat(due["time"]) if due["precision"] == "datetime" else time.max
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
    return {ref for ref in [mail["message_id"], *mail["references"]] if ref}


def same_date(left, right):
    return (left.get("due") or {}).get("date") == (right.get("due") or {}).get("date")


def threshold():
    return float(os.environ.get("NIUMA_MAIL_DICE_THRESHOLD", "0.6"))


def match(db, user, draft, mail, change=False, extra=(), thread=()):
    hashes = [digest(ref) for ref in thread_keys(mail)]
    thread = set(thread)
    for key in hashes:
        thread.update(r[0] for r in db.execute("SELECT task_id FROM mail_threads WHERE user_id=? AND message_hash=?", (user, key)))
    row = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (user,)).fetchone()
    return best_match([*(json.loads(row[0]) if row else []), *extra], draft, change, thread)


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


def request_for(mail_id, mail, body, quality, received):
    input_id = "mail:" + mail_id
    published = dict(value=timestamp(received), precision="datetime", basis="source")
    context = dict(input_id=input_id + ":header", platform="email", source_url=None, source_label="邮件头",
                   timezone="Asia/Shanghai", published_at=published,
                   text="\n".join((mail["subject"], mail["sender_name"], mail["date"] or timestamp(received))))
    record = dict(input_id=input_id, platform="email", source_item_id=mail_id, text=body or mail["subject"],
                  text_quality=quality, source_label="邮箱", source_url=None, published_at=published,
                  collected_at=timestamp(received), timezone="Asia/Shanghai", timezone_basis="source",
                  context=[context], course_or_project=None, upstream_hints=None)
    return dict(contract_version="0.2", request_id=input_id, records=[record])


class PublishPlan:
    def __init__(self, db, acc, mail, mail_id, received, now, *, category, decision=None):
        self.decision, self.category = decision, category
        self.db, self.user, self.mail, self.now = db, acc["user_id"], mail, now
        self.origin = dict(accountId=acc["account_id"], mailId=mail_id, address=acc["address"],
                           senderName=mail["sender_name"], senderAddress=mail["sender_address"],
                           subject=mail["subject"], receivedAt=timestamp(received))
        self.expired = self.duplicates = self.tasks = self.notices = 0
        self.added_ids = []

    def __call__(self, row, candidate, draft):
        deadline = due_at(draft["due"])
        if self.decision is None and deadline is not None and deadline < self.now - 86400:
            self.expired += 1
            return None
        change = candidate["notice_type"] in CHANGES
        target = match(self.db, self.user, draft, self.mail, change)
        fields = dict(mailOrigin=self.origin)
        draft["content_type"] = "notice" if change else candidate["content_type"]
        if change and target:
            fields["relatedTaskId"] = target
        if self.decision == "missed" or self.decision is None and (change or candidate["needs_review"] or candidate["review_reasons"]):
            fields["reviewPending"] = True
        return fields, None if change else target

    def link(self, task_id, merge_id, draft, fields):
        for ref in thread_keys(self.mail):
            self.db.execute("INSERT OR IGNORE INTO mail_threads VALUES(?,?,?)", (self.user, digest(ref), task_id))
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
        mail_feedback.added(self.db, self.user, task_id, self.origin, self.category, bool(fields.get("reviewPending")),
                            draft["content_type"], urgent, self.decision == "confirmed")
