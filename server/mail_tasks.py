"""Mail publication decisions applied by the shared recognition transaction."""
import json
import os
import re
import unicodedata
from collections import Counter
from datetime import datetime, time, timedelta, timezone

from contracts import mail_import as spec
from server import same_event
import mail_profile
import mail_feedback
import usage
import recognition
from mail_store import digest, timestamp


BEIJING = timezone(timedelta(hours=8))
CHANGES = ("update", "postpone", "cancel")
CHANNELS = {"教学网": "teaching_web", "微信": "wechat", "一句话添加": "manual", "邮箱": "email"}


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
                  senderName=mail["sender_name"], senderAddress=mail["sender_address"],
                  subject=mail["subject"], receivedAt=timestamp(received))
    return dict(origin=origin, threads=sorted(thread_keys(mail)))


def threshold():
    return float(os.environ.get("NIUMA_MAIL_DICE_THRESHOLD", "0.6"))


def thread_binding(account_id, message_hash):
    return digest(json.dumps([account_id, message_hash]))


def matching_action(draft, candidate):
    """Trial and publication use the same evidence without extending the stored draft."""
    return dict(draft, source="email", notice_type=candidate["notice_type"],
                target_reference=candidate.get("target_reference"), role=candidate["deadline"].get("role"),
                valid_until=candidate.get("valid_until"))


def saved_action(task):
    # Workspace source labels are for display. An unfamiliar label must
    # not count as independent confirmation from another channel.
    label = task.get("source")
    source = CHANNELS.get(label) if isinstance(label, str) else None
    return dict(task, source="email" if task.get("mailOrigin") else source)


def prior_actions(db, user, task):
    """Original titles may contain a topic missing from the surviving short title."""
    ids = {h["storageId"] for h in task.get("recognitionHistory") or []
           if isinstance(h, dict) and isinstance(h.get("storageId"), str)}
    if not ids:
        return []
    rows = db.execute("""SELECT candidate FROM recognition_candidates
        WHERE user_id=? AND state='applied' AND id IN (SELECT value FROM json_each(?))""",
                      (user, json.dumps(sorted(ids)))).fetchall()
    if len(rows) != len(ids):
        return None
    actions = []
    for row in rows:
        card = json.loads(row[0])
        deadline = card.get("deadline") or {}
        actions.append(dict(title=card.get("title"), course=card.get("course_or_project"),
                            due=deadline.get("value"), role=deadline.get("role"),
                            content_type=card.get("content_type", "task"),
                            notice_type=card.get("notice_type", "create")))
    return actions


def match(db, user, draft, hashes, change=False, extra=(), thread=(), exclude=(), request_id=None, account_id=None,
          preview=False):
    thread = set(thread)
    legacy = set()
    for key in hashes:
        scoped = thread_binding(account_id, key)
        for row in db.execute("SELECT task_id,message_hash FROM mail_threads WHERE user_id=? AND message_hash IN (?,?)",
                              (user, scoped, key)):
            (thread if row[1] == scoped else legacy).add(row[0])
    row = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (user,)).fetchone()
    tasks = [*(json.loads(row[0]) if row else []), *extra]
    # Old indexes lacked a mailbox scope. Only use legacy rows with a known matching origin.
    thread.update(t["id"] for t in tasks if t["id"] in legacy and account_id and
                  isinstance(t.get("mailOrigin"), dict) and t["mailOrigin"].get("accountId") == account_id)
    eligible = (saved_action(t) for t in tasks if t["id"] not in exclude and not (request_id and any(
        h.get("requestId") == request_id for h in (t.get("recognitionHistory") or []) if isinstance(h, dict))))
    return best_match(eligible, draft, change, thread, preview=preview,
                      history=lambda task: prior_actions(db, user, task))


# The new deadline is never a tie breaker. Only an explicitly labelled
# original date in the target reference can select an occurrence.
ORIGINAL_DATE = re.compile(
    r"(?:原定于?|原截止(?:日期|时间)?[为是]?|原本于|originally due)\s*[:：]?\s*"
    r"(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})(?!\d)日?(?:截止)?的?", re.I)


def change_reference(draft):
    text = draft.get("target_reference") or ""
    dates = ORIGINAL_DATE.findall(text)
    if not dates:
        return draft, None
    if len(dates) != 1:
        return None, None
    try:
        day = datetime(*map(int, dates[0])).date().isoformat()
    except ValueError:
        return None, None
    return dict(draft, target_reference=ORIGINAL_DATE.sub("", text).strip() or None), day


def unique_best(candidates):
    if not candidates:
        return None
    highest = max(rank for rank, _ in candidates)
    winners = {task_id for rank, task_id in candidates if rank == highest}
    return next(iter(winners)) if len(winners) == 1 else None


def previous_change(task):
    return task.get("relatedTaskId") or any(
        isinstance(row, dict) and row.get("noticeType") in CHANGES for row in task.get("recognitionHistory") or [])


def change_target(tasks, draft, thread):
    reference, original_day = change_reference(draft)
    if reference is None:
        return None
    # Thread membership has already been resolved inside this user's mail index.
    incoming = dict(reference, source="email", thread_id="linked",
                    notice_type=reference.get("notice_type") or "update")
    action = same_event.features(incoming)
    strong, thread_only = [], []
    for task in tasks:
        if previous_change(task):
            continue
        linked = task["id"] in thread
        existing = dict(title=task.get("title"), course=task.get("course"), due=task.get("due"),
                        content_type=task.get("content_type", "task"), source="email",
                        thread_id="linked" if linked else None)
        prior = same_event.features(existing)
        if original_day and prior.day != original_day:
            continue
        decision, reason = same_event.compare_actions(prior, action, existing, incoming)
        if decision == "same":
            if not (linked or original_day) and same_event.RECURRING.search(prior.text):
                continue
            same_course = bool(prior.course.name and prior.course.name == action.course.name)
            strong.append(((linked, same_course), task["id"]))
        elif (linked and reason == "shared_source" and not incoming.get("target_reference")
              and not action.numbers and len(action.text) <= 3):
            # A brief reply may omit the original subject. A longer,
            # non-matching subject can instead name another deliverable.
            thread_only.append((True, task["id"]))
    if strong:
        if thread_only and not any(rank[0] for rank, _ in strong):
            return None
        return unique_best(strong)
    return unique_best(thread_only)


def activity_time(item):
    # Without a deadline, the trial's validity limit becomes eventAt on
    # publication. It may represent the end of an event. Never use it as due.
    if not item.get("due"):
        value = item.get("eventAt") or item.get("valid_until")
        if value:
            return same_event.when(value)


def best_match(tasks, draft, change, thread, *, history=None, preview=False, minimum=None):
    active = (task for task in tasks if not task.get("recycleBin") and task.get("status") != "cancelled")
    if change:
        return change_target(active, draft, thread)
    # A raw Dice score can be highest for two distinct objects. Only
    # consider legacy replay for the same normalized action or a short reply.
    minimum = threshold() if minimum is None else minimum
    incoming = same_event.features(draft)
    activity = activity_time(draft)
    candidates = []
    contextual = False
    for task in active:
        if previous_change(task) or activity_time(task) != activity:
            continue
        existing = same_event.features(task)
        if existing.day and incoming.day and existing.day != incoming.day:
            continue
        decision, reason = same_event.compare_actions(existing, incoming, task, draft)
        if reason == "numbered_topic":
            # Skipped trial items have no durable history. Keep the only
            # detailed subject until confirmation can save its evidence.
            if preview and same_event.numbered_subject(incoming, draft) == "topic":
                return None
            prior = history(task) if history else []
            if prior is None or any(same_event.compare(fact, draft)[0] != "same" for fact in prior):
                continue
            contextual = True
        if existing.day != incoming.day:
            # A unique named event can absorb an undated reminder, never
            # discard the only deadline when the saved task has none.
            if reason != "named_event" or (incoming.day and draft.get("content_type", "task") == "task"):
                continue
        same_thread = task["id"] in thread
        score = title_score(draft["title"], task.get("title", ""))
        # R11 replay can lack Message-IDs. A dated short title that lacks
        # a course also needs the same exact clock and a specific subject.
        timed = (((activity and all(activity)) or (existing.clock and existing.clock == incoming.clock))
                 and len(existing.text) >= 4 and not same_event.GENERIC.fullmatch(existing.text))
        # Two undated registrations or appearances can be different sessions.
        # An identical mail subject cannot supply the missing occurrence.
        undated_task = not incoming.day and not activity and incoming.role == "deadline"
        replay = (reason == "insufficient_context" and (undated_task or timed)
                  and (score >= minimum or same_thread))
        reply = (undated_task and same_thread and reason == "title"
                 and not existing.numbers and not incoming.numbers
                 and not existing.course.name and not incoming.course.name)
        if decision == "same" or replay or reply:
            candidates.append(((decision == "same", same_thread, 0 if decision == "same" else score), task["id"]))
    if contextual and sum(rank[0] for rank, _ in candidates) > 1:
        return None
    return unique_best(candidates)


def request_for(mail_id, mail, body, quality, received, profile=None, header_type=None):
    input_id = "mail:" + mail_id
    published = dict(value=timestamp(received), precision="datetime", basis="source")
    context = dict(input_id=input_id + ":header", platform="email", source_url=None, source_label="邮件头",
                   timezone="Asia/Shanghai", published_at=published,
                   text="\n".join((mail["subject"], mail["sender_name"], mail["date"] or timestamp(received))))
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
        action = matching_action(draft, candidate)
        target = match(self.db, self.user, action, self.threads, change,
                       exclude=self.matched, request_id=row["request_id"], account_id=self.origin["accountId"])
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
            self.db.execute("INSERT OR IGNORE INTO mail_threads VALUES(?,?,?)",
                            (self.user, thread_binding(self.origin["accountId"], key), task_id))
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
