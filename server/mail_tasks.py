"""Mail publication decisions applied by the shared recognition transaction."""
import json
import os
import re
import unicodedata
from collections import Counter
from datetime import datetime, time, timedelta, timezone

from contracts import mail_import as spec
from server import event_store, same_event
import mail_profile
import mail_feedback
import usage
import recognition
from mail_filters import decode_sender_name
from mail_store import digest, timestamp


BEIJING = timezone(timedelta(hours=8))
CHANGES = same_event.CHANGES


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


def mark_rebuilt_mail(fact, origin, threads):
    """An IMAP UID reset can replay the exact same dateless, unthreaded mail."""
    if (not threads and not fact.get("due") and fact.get("proof") and
            origin.get("accountId") and origin.get("senderAddress") and origin.get("receivedAt")):
        fact["mail_replay"] = event_store.digest([
            origin["accountId"], origin["senderAddress"], origin["receivedAt"], origin.get("subject"), fact["proof"],
        ])


def threshold():
    return float(os.environ.get("NIUMA_MAIL_DICE_THRESHOLD", "0.6"))


def thread_binding(account_id, message_hash):
    return digest(json.dumps([account_id, message_hash]))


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


def preview_matcher(db, user, hashes, *, extra, thread, account_id):
    """One read-only workspace and thread lookup per trial message."""
    row = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (user,)).fetchone()
    registry = event_store.Registry(db, user, [*(json.loads(row[0]) if row else []), *extra])
    targets = thread | thread_targets(registry, db, user, account_id, hashes)

    def match(fact, exclude):
        return best_match(registry, fact, False, targets, exclude,
                          preview=True, history=lambda task: prior_actions(db, user, task))
    return match


def thread_targets(registry, db, user, account_id, hashes):
    targets = set()
    for key in hashes:
        scoped = thread_binding(account_id, key)
        for tid, stored in db.execute("SELECT task_id,message_hash FROM mail_threads WHERE user_id=? AND message_hash IN (?,?)",
                                      (user, scoped, key)):
            # Legacy hashes lacked a mailbox scope. Require a matching visible origin.
            origin = registry.tasks.get(tid, {}).get("mailOrigin")
            if stored == scoped or (account_id and isinstance(origin, dict) and origin.get("accountId") == account_id):
                targets.add(registry.root(tid))
    return targets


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


def previous_change(task):
    return task.get("relatedTaskId") or any(
        isinstance(row, dict) and row.get("noticeType") in CHANGES for row in task.get("recognitionHistory") or [])


def event_at(due, valid_until):
    # This can be the end of an event. Never turn it into a submission deadline.
    if not due and valid_until:
        local = datetime.fromisoformat(valid_until.replace("Z", "+00:00")).astimezone(BEIJING)
        return dict(date=local.date().isoformat(), precision="datetime", time=local.strftime("%H:%M"))


def select_matches(registry, tid, draft, change, thread, exclude, *, history=None, preview=False, minimum=None):
    """Supply trusted mail context to the same grouped facts and decisions used by all publishers."""
    reference, original_day = change_reference(draft) if change else (draft, None)
    if reference is None:
        return []
    if change and not reference.get("notice_type"):
        reference = dict(reference, notice_type="update")
    eligible = [key for key in registry.publication_targets(reference) if key not in exclude and not (
        draft.get("request_id") and any(h.get("requestId") == draft["request_id"] for h in event_store.history(registry.tasks[key])))]

    minimum = threshold() if minimum is None else minimum
    # A group can also match a later fact with a different reason. Remember
    # every numbered link before the registry chooses its best evidence.
    topic_targets = set()

    def compare(other, prior, incoming, left, right):
        linked = other in thread
        if prior.change:
            # Only the registry's exact proof replay can coalesce two notices.
            return same_event.compare_actions(prior, incoming, left, right)
        if previous_change(registry.tasks[other]):
            return "different", "previous_change"
        if change:
            if original_day and prior.day != original_day:
                return "different", "date"
            if linked:
                left, right = (dict(fact, source="email", thread_id="linked") for fact in (left, right))
            decision, reason = same_event.compare_actions(prior, incoming, left, right)
            if not (linked or original_day) and same_event.RECURRING.search(prior.text):
                return "review", "recurrence_without_date"
            if (linked and reason == "shared_source" and not right.get("target_reference")
                    and not incoming.numbers and len(incoming.text) <= 3):
                return "same", "short_reply"
            return decision, reason
        if prior.day and incoming.day and prior.day != incoming.day:
            return "different", "date"
        decision, reason = same_event.compare_actions(prior, incoming, left, right)
        if reason == "numbered_topic":
            topic_targets.add(other)
        if prior.day != incoming.day and reason != "named_event":
            return "different", "date"
        # Replay needs equivalent action text. A shared thread alone cannot hide another task.
        activity = event_store.activity_time(right)
        timed = (activity and all(activity)) or (prior.clock and prior.clock == incoming.clock)
        undated_task = not incoming.day and not activity and incoming.role == "deadline"
        # "作业" and "提交报告" can recur even inside a single mail thread.
        # The legacy replay path must never promote these generic subjects.
        if (reason == "insufficient_context" and undated_task and left.get("mail_replay")
                and left["mail_replay"] == right.get("mail_replay")):
            return "same", "mail_replay"
        if (reason == "insufficient_context" and (undated_task or timed)
                and all(len(a.text) >= 4 and not same_event.GENERIC.fullmatch(a.text) for a in (prior, incoming))
                and (linked or title_score(right["title"], left.get("title", "")) >= minimum)):
            return "same", "mail_replay"
        return decision, reason

    candidates = [item for item in registry.matches(tid, [reference], others=eligible, compare=compare)
                  if item["decision"] == "same" and (change or item["relation"] != "change")]
    replay = [item for item in candidates if item["reason"] == "repeated_evidence"]
    if replay:
        return replay
    topics = topic_targets.intersection(item["task_id"] for item in candidates)
    if topics:
        # Thread affinity cannot disambiguate different topics sharing a number.
        strong = [item for item in candidates if item["reason"] != "mail_replay"]
        if len(strong) > 1:
            return []
        # A discarded preview would lose the only detailed subject.
        if preview and same_event.numbered_subject(same_event.features(reference), reference) == "topic":
            return []
        if history:
            for key in topics:
                prior = history(registry.tasks[key])
                if prior is None or any(same_event.compare(fact, reference)[0] != "same" for fact in prior):
                    return []
    direct = [item for item in candidates if item["reason"] != "short_reply"]
    if direct and len(direct) < len(candidates) and not any(item["task_id"] in thread for item in direct):
        return []
    course = same_event.features(reference).course.name

    def rank(item):
        key = item["task_id"]
        exact_course = bool(change and course and any(f.course.name == course for _, f in registry.prepared(key)))
        return (item["reason"] != "mail_replay", key in thread, exact_course)

    ranked = direct or candidates
    highest = max(map(rank, ranked), default=None)
    return [item for item in ranked if rank(item) == highest]


def best_match(tasks, draft, change, thread, exclude=(), *, history=None, preview=False, minimum=None):
    """Preview and offline evaluation share publication eligibility and ambiguity handling."""
    registry = tasks if isinstance(tasks, event_store.Registry) else event_store.Registry(None, None, tasks)
    choices = select_matches(registry, None, draft, change, thread, exclude,
                             history=history, preview=preview, minimum=minimum)
    if len(choices) != 1:
        return None
    choice = choices[0]
    if not event_store.loses_deadline(registry.tasks[choice["task_id"]], draft, choice["reason"]):
        return choice["task_id"]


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
    def __init__(self, db, user, source, now, *, decision=None, legacy_category=None, reopen=False):
        self.reopen = reopen
        self.decision, self.legacy_category = decision, legacy_category or source.get("category")
        self.db, self.user, self.now = db, user, now
        self.origin, self.threads = source["origin"], source["threads"]
        self.expired = self.duplicates = self.tasks = self.notices = 0
        self.added_ids = []
        self.matched = set()

    def __call__(self, candidate, draft):
        if self.decision is None and item_timing(candidate, draft, self.now)["expired"]:
            self.expired += 1
            return None
        category = candidate.get("type") or legacy_type(self.legacy_category, candidate["content_type"])
        fields = dict(mailOrigin=dict(self.origin, type=category))
        draft["content_type"] = spec.TYPES[category][3]
        if activity := event_at(draft.get("due"), candidate.get("valid_until")):
            fields["eventAt"] = activity
        if self.decision == "missed" or self.decision is None and candidate["needs_review"]:
            fields["reviewPending"] = True
        return fields

    def mark_replay(self, fact):
        mark_rebuilt_mail(fact, self.origin, self.threads)

    def select(self, registry, tid, fact):
        thread = thread_targets(registry, self.db, self.user, self.origin["accountId"], self.threads)
        return select_matches(registry, tid, fact, fact.get("notice_type") in CHANGES, thread, self.matched,
                              history=lambda task: prior_actions(self.db, self.user, task))

    def record_trial_counts(self):
        self.db.execute("""UPDATE mail_trial_messages SET added_account=?,tasks=tasks+?,notices=notices+?,
            duplicates=duplicates+? WHERE user_id=? AND mail_id=?""",
            (self.origin["accountId"], self.tasks, self.notices, self.duplicates, self.user, self.origin["mailId"]))

    def link(self, task_id, merge_id, draft, fields):
        self.matched.add(merge_id or task_id)  # Independent items in this mail cannot consume the same target.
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
