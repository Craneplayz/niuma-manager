"""Replay labelled trials against the current mail pipeline, without publishing or saving results."""
import argparse
import json
import logging
import os
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime

import recognition
import usage
from contracts import mail_import as spec
from mail_admin import REASONS
from mail_filters import SECRET_SUBJECT, header_filter, sensitive_body
from mail_tasks import CHANGES, best_match, due_at, same_date, thread_keys, threshold, title_score
from mail_trial import request, rows
from runtime_environment import database_path


def matches(label, draft):
    return same_date(label, draft) and title_score(label["title"], draft["title"]) >= threshold()


def matched_count(labels, drafts):
    # One prediction can explain one selection. Reassign overlapping matches so order cannot affect A1.
    owners = {}
    def assign(index, visited):
        for n, draft in enumerate(drafts):
            if n in visited or not matches(labels[index], draft):
                continue
            visited.add(n)
            if n not in owners or assign(owners[n], visited):
                owners[n] = index
                return True
        return False
    return sum(assign(n, set()) for n in range(len(labels)))


def replay(row, categories, ignored, counts, at):
    from app import ApiError
    mail = json.loads(row["header"])
    reason, _ = header_filter(mail, categories, ignored)
    if row["reason"] == "sensitive" or reason == "sensitive" or sensitive_body(row["body"]):
        return "sensitive", []
    if reason:
        return reason, []
    req = request(row)
    try:
        def admitted():
            counts["model_calls"] += 1
            record = req["records"][0]
            counts["sensitive_to_ai"] += int(bool(SECRET_SUBJECT.search(mail["subject"]) or sensitive_body(record["text"])))
        result = recognition.validate_result(req, recognition.recognize(req, ApiError, on_admitted=admitted))
        if result["status"] == "failed":
            return "failed", []
        if categories.get(spec.category(result["record_results"][0].get("mail_category"))) == "ignore":
            return "category_ignored", []
        drafts = []
        for candidate in result["tasks"]:
            draft, _ = recognition.candidate_draft(candidate, req["records"][0], "邮箱")
            deadline = due_at(draft["due"])
            drafts.append(dict(draft, expired=deadline is not None and deadline < at - 86400,
                               change=candidate["notice_type"] in CHANGES))
    except Exception:
        return "failed", []
    reason = "no_items" if not drafts else "expired" if all(d["expired"] for d in drafts) else "has_items"
    return reason, drafts


def evaluate(db, user=None):
    own_read = not db.in_transaction
    if own_read:
        db.execute("BEGIN")
    trials = db.execute("""SELECT t.*,a.account_id,a.categories FROM mail_trials t
        LEFT JOIN mail_accounts a USING(user_id,address) WHERE t.decision IS NOT NULL
        AND (? IS NULL OR t.user_id=?) ORDER BY t.started_at,t.trial_id""", (user, user)).fetchall()
    reasons, counts = dict.fromkeys(REASONS, 0), Counter()
    samples, labels_by_user = [], defaultdict(list)
    for trial in trials:
        decision = json.loads(trial["decision"])
        if decision.get("skipped"):
            # A skipped trial was never reviewed, so its items are not negative labels.
            counts["skipped_trials"] += 1
            continue
        counts["default_accepted_trials"] += int(decision.get("selection_changed") is False and not decision["missed_mail_ids"])
        selected, missed = set(decision["added_item_ids"]), set(decision["missed_mail_ids"])
        categories = json.loads(trial["categories"]) if trial["categories"] else spec.DEFAULTS
        ignored = {r[0] for r in db.execute("SELECT sender_address FROM mail_ignored WHERE account_id=?", (trial["account_id"],))}
        messages = rows(db, trial["trial_id"])
        reasons["sensitive"] += trial["total"] - len(messages)  # These originals were never retained.
        at = trial["started_at"] or datetime.fromisoformat(decision["decided_at"].replace("Z", "+00:00")).timestamp()
        for row in messages:
            labels = [i for i in json.loads(row["items"]) if i["item_id"] in selected]
            uid = trial["user_id"]
            labels_by_user[uid].extend(labels)
            samples.append((uid, row, labels, row["mail_id"] in missed, categories, ignored, at))

    feedback = dict(db.execute("""SELECT event,sum(quantity) FROM usage_events WHERE event IN
        ('mail_item_added','mail_item_kept','mail_item_edited','mail_item_deleted')
        AND (? IS NULL OR actor=?) GROUP BY event""", (user, usage.actor(user) if user else None)))
    if own_read:
        db.rollback()  # Release the read snapshot before the first network call.

    tasks, threads, used_labels = defaultdict(list), defaultdict(lambda: defaultdict(set)), defaultdict(set)
    for uid, row, labels, missed, categories, ignored, at in samples:
        reason, drafts = replay(row, categories, ignored, counts, at)
        reasons[reason] += 1
        if labels or missed:
            counts["positive_mails"] += 1
            counts["missed_mails"] += int((missed and not drafts) or matched_count(labels, drafts) < len(labels))

        refs = thread_keys(json.loads(row["header"]))
        eligible = [d for d in drafts if not d["expired"]]
        counts["proposed_items"] += len(eligible)
        counts["unselected_items"] += len(eligible) - matched_count(labels, eligible)
        for draft in eligible:
            related = set().union(*(threads[uid][ref] for ref in refs))
            target = best_match(tasks[uid], draft, draft["change"], related)
            if not draft["change"] and target is not None:
                for ref in refs:
                    threads[uid][ref].add(target)
                counts["duplicates_skipped"] += 1
                continue
            task_id = str(len(tasks[uid]))
            tasks[uid].append(dict(draft, id=task_id))
            for ref in refs:
                threads[uid][ref].add(task_id)
            if not draft["change"]:
                anchors = {label["item_id"] for label in labels_by_user[uid] if matches(label, draft)}
                counts["simulated_creates"] += 1
                counts["duplicate_creates"] += int(bool(anchors & used_labels[uid]))
                used_labels[uid].update(anchors)

    def rate(n, d):
        return counts[n] / counts[d] if counts[d] else None
    keys = ("model_calls", "positive_mails", "missed_mails", "proposed_items", "unselected_items",
            "duplicates_skipped", "simulated_creates", "duplicate_creates", "sensitive_to_ai")
    return dict(A1_definition=f"按正例邮件计。标为其实有事仍无识别项，或至少一个已选项未命中，均按一封漏检。"
                f"每个已选项单独匹配一个结果，规范化标题 Dice ≥ {threshold():g}，截止日期相同或都无截止日期。",
                labelled_trials=len(trials) - counts["skipped_trials"], skipped_trials=counts["skipped_trials"],
                default_accepted_trials=counts["default_accepted_trials"], mails=sum(reasons.values()), **{k: counts[k] for k in keys},
                missed_rate=rate("missed_mails", "positive_mails"), false_add_rate=rate("unselected_items", "proposed_items"),
                duplicate_rate=rate("duplicate_creates", "simulated_creates"), by_reason=reasons,
                feedback={k: feedback.get("mail_item_" + k, 0) for k in ("added", "kept", "edited", "deleted")})


def main(argv=None):
    parser = argparse.ArgumentParser(description="在服务器本地只读重放已标注的邮件试跑，输出汇总。")
    parser.add_argument("--user", help="只评测该应用账号 ID")
    args = parser.parse_args(argv)
    old_level = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        with closing(sqlite3.connect(database_path().resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            with open(os.devnull, "w") as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
                result = evaluate(db, args.user)
    except Exception:
        print(json.dumps({"error": "无法读取评测数据或执行评测"}, ensure_ascii=False))
        return 1
    finally:
        logging.disable(old_level)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result["by_reason"]["failed"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
