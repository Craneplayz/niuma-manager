"""Reuse stored mail candidates and detach their workspace links when unbinding."""
from collections import defaultdict
import json
import time

import mail_feedback
import mail_store
import mail_tasks
import recognition
import task_bulk
import task_operations
import usage
from server import event_store


def ignored_items(db, user):
    # A skipped trial or a quiet check can have recoverable items without a visible run.
    # Trial members also exist before confirmation and for rounds superseded by a rerun.
    rows = db.execute("""SELECT c.id,c.version,c.candidate,
            coalesce(r.account_id,json_extract(b.request,'$.mail_source.origin.accountId')) account_id,
            coalesce(r.address,json_extract(b.request,'$.mail_source.origin.address')) address
        FROM recognition_candidates c
        JOIN recognition_batches b USING(user_id,request_id)
        JOIN mail_import_members m USING(user_id,request_id)
        LEFT JOIN mail_import_runs r USING(user_id,import_id)
        LEFT JOIN recognition_import_records i ON i.user_id=c.user_id AND i.request_id=c.request_id
        WHERE c.user_id=? AND c.state='ignored' AND m.import_id IS NOT NULL
          AND coalesce(r.archived,0)=0 AND coalesce(i.archived,0)=0
          AND (r.import_id IS NOT NULL OR m.import_id NOT LIKE 'mail:trial:%' OR EXISTS (
              SELECT 1 FROM mail_trials t WHERE t.user_id=c.user_id AND t.decision IS NOT NULL
                AND m.import_id='mail:trial:' || t.trial_id || ':' || t.run))
        ORDER BY c.rowid DESC""", (user,))
    items = []
    for row in rows:
        item = dict(id=row["id"], version=row["version"], state="ignored", candidate=json.loads(row["candidate"]))
        if row["account_id"]:
            item["importMail"] = dict(accountId=row["account_id"], address=row["address"] or "")
        items.append(item)
    return items


def stored_source(db, user, request, known=None):
    """Read the private delivery snapshot. Older imports have separate trial or sync records."""
    if "mail_source" in request:
        return request["mail_source"]
    record = request["records"][0]
    mid = record["source_item_id"]
    trial = db.execute("""SELECT m.header,m.received,m.category,t.address,
        coalesce(m.added_account,(SELECT a.account_id FROM mail_admissions a
            WHERE a.user_id=m.user_id AND a.mail_id=m.mail_id ORDER BY a.day LIMIT 1),b.account_id,'') account_id
        FROM mail_trial_messages m JOIN mail_trials t USING(user_id,trial_id)
        LEFT JOIN mail_accounts b ON b.user_id=t.user_id AND b.address=t.address
        WHERE m.user_id=? AND m.mail_id=?""", (user, mid)).fetchone()
    if trial and trial["header"]:
        source = mail_tasks.publication_source(trial, json.loads(trial["header"]), mid, trial["received"])
        return dict(source, category=trial["category"])
    message = db.execute("""SELECT m.account_id,m.received,m.category,m.message_hash,b.address,d.sender_address
        FROM mail_messages m LEFT JOIN mail_accounts b USING(user_id,account_id)
        LEFT JOIN mail_debug d USING(user_id,account_id,mail_id)
        WHERE m.user_id=? AND m.mail_id=?""", (user, mid)).fetchone()
    if not message:
        return None
    # Production did not retain the full sender address of an ignored scheduled item.
    # The delivered context contains the subject and the sender's display name.
    header = (record["context"][0]["text"] + "\n\n").split("\n", 2)
    origin = dict(accountId=message["account_id"], address=message["address"] or "", mailId=mid,
                  senderName=header[1], senderAddress=message["sender_address"] or "", subject=header[0],
                  receivedAt=mail_store.timestamp(message["received"]))
    if known:
        origin.update(known)
    if not origin["address"]:
        binding = db.execute("""SELECT t.address FROM mail_admissions a
            JOIN mail_trial_messages m USING(user_id,mail_id) JOIN mail_trials t USING(user_id,trial_id)
            WHERE a.user_id=? AND a.account_id=? LIMIT 1""", (user, origin["accountId"])).fetchone()
        if binding:
            origin["address"] = binding[0]
    return dict(origin=origin, category=message["category"],
                threads=[message["message_hash"]] if message["message_hash"] else [])


def reopen(db, user, request, cid, ApiError):
    # A second tab may have archived the run after the list was read. An
    # already ignored candidate would not have changed its version on archive.
    rid = request["request_id"]
    recognition.require_unarchived_import(db, user, rid, ApiError)
    if db.execute("""SELECT 1 FROM mail_import_members m JOIN mail_import_runs r USING(user_id,import_id)
                     WHERE m.user_id=? AND m.request_id=? AND r.archived=1""", (user, rid)).fetchone():
        raise ApiError(409, "这次导入已归档，请刷新导入记录")
    source = stored_source(db, user, request)
    if source is None:
        raise ApiError(409, '该邮件的来源记录已不可用')
    plan = mail_tasks.PublishPlan(db, user, source, time.time(), decision="confirmed", reopen=True)
    recognition.publish_results(db, user, request, ApiError, source="邮箱", candidate_id=cid, mail_plan=plan)
    mid = source["origin"]["mailId"]
    counts = (plan.tasks, plan.notices, plan.duplicates, user, mid)
    if not db.execute("""UPDATE mail_messages SET tasks=tasks+?,notices=notices+?,duplicates=duplicates+?
                         WHERE user_id=? AND mail_id=?""", counts).rowcount:
        plan.record_trial_counts()


def linked_sources(db, user, tasks):
    # Only read candidates actually linked from this user's workspace. A merged entry
    # has no mailOrigin on the task when its original creator was another source.
    ids = {h.get("storageId") for t in tasks for h in (t.get("recognitionHistory") or []) if isinstance(h, dict)}
    if not ids:
        return {}
    origins = {t["mailOrigin"].get("mailId"): t["mailOrigin"] for t in tasks if isinstance(t.get("mailOrigin"), dict)}
    rows = db.execute("""SELECT id,request_id,json_extract(candidate,'$.sources[0].platform') platform,
        json_extract(candidate,'$.sources[0].label') label,json_extract(candidate,'$.type') kind,
        json_extract(candidate,'$.content_type') content_type,json_extract(candidate,'$.input_id') input_id
        FROM recognition_candidates WHERE user_id=? AND id IN (SELECT value FROM json_each(?))""",
        (user, json.dumps(list(ids))))
    linked, mail_rows = {}, {}
    for row in rows:
        rid = row["request_id"]
        if row["platform"] != "email" or not (row["input_id"] or "").startswith("mail:"):
            label = {"teaching_web": "教学网", "manual": "一句话添加", "wechat": "微信"}.get(row["platform"])
            linked[row["id"]] = dict(label=label or row["label"] or "文本识别")
            continue
        mail_rows.setdefault(rid, []).append(row)
    if not mail_rows:
        return linked
    # The current snapshot is small, even when the original message is large.
    # Only legacy requests need the original fields to reconstruct the source.
    batches = db.execute("""SELECT request_id, json_extract(request,'$.mail_source') source,
        CASE WHEN json_type(request,'$.mail_source') IS NULL THEN request END legacy
        FROM recognition_batches WHERE user_id=? AND request_id IN (SELECT value FROM json_each(?))""",
        (user, json.dumps(list(mail_rows))))
    for batch in batches:
        members = mail_rows[batch["request_id"]]
        if batch["legacy"] is not None:
            source = stored_source(db, user, json.loads(batch["legacy"]), origins.get(members[0]["input_id"][5:]))
        else:
            source = json.loads(batch["source"]) if batch["source"] else None
        if source:
            for row in members:
                kind = row["kind"] or mail_tasks.legacy_type(source.get("category"), row["content_type"])
                linked[row["id"]] = dict(label="邮箱", origin=dict(source["origin"], type=kind), threads=source["threads"])
    return linked


def from_account(origin, account):
    return isinstance(origin, dict) and (origin.get("accountId") == account["account_id"] or origin.get("address") == account["address"])


def detach_shared(db, user, task, remaining, removed, sources, primary_removed):
    task["recognitionHistory"] = remaining
    kept = [sources.get(h.get("storageId"), {}) for h in remaining if isinstance(h, dict)]
    if primary_removed:
        old = task.pop("mailOrigin")
        replacement = next((s["origin"] for s in kept if s.get("origin")), None)
        db.execute("DELETE FROM mail_feedback_items WHERE user_id=? AND task_id=? AND account_id=?",
                   (user, task["id"], old.get("accountId")))
        if replacement:
            task["mailOrigin"] = replacement
            if not db.execute("SELECT 1 FROM mail_feedback_items WHERE user_id=? AND task_id=?",
                              (user, task["id"])).fetchone():
                mail_feedback.remember(db, user, task["id"], replacement["accountId"],
                                       replacement["senderAddress"], replacement["type"])
        elif task.get("source") == "邮箱":
            task["source"] = next((s["label"] for s in kept if s.get("label")), "导入记录")
    def keys(source):
        for key in source.get("threads", []):
            yield key  # legacy index
            yield mail_tasks.thread_binding(source["origin"]["accountId"], key)

    removed_keys = {key for cid in removed for key in keys(sources.get(cid, {}))}
    kept_keys = {key for source in kept for key in keys(source)}
    if not task.get("mailOrigin") and not any("origin" in source for source in kept):
        db.execute("DELETE FROM mail_threads WHERE user_id=? AND task_id=?", (user, task["id"]))
    else:
        db.executemany("DELETE FROM mail_threads WHERE user_id=? AND task_id=? AND message_hash=?",
                       ((user, task["id"], key) for key in removed_keys - kept_keys))
    db.executemany("""UPDATE recognition_candidates SET state='ignored',version=version+1,resolution=NULL
        WHERE user_id=? AND id=? AND state='applied'""", ((user, cid) for cid in removed))


def detach_merges(db, user, task, account, removed, sources, merges):
    """Retire detached auto sources, including their copies inside outer undo snapshots."""
    removed = set(removed)
    for row, backup in merges:
        child = backup["task"]
        stored = child.get("recognitionHistory", [])
        remaining = [h for h in stored if h.get("storageId") not in removed]
        primary = from_account(child.get("mailOrigin"), account)
        if primary and row["action"] == "auto" and not remaining:
            # Auto children are unpublished provisional IDs. They never held user edits.
            db.execute("DELETE FROM event_decisions WHERE user_id=? AND id=?", (user, row["id"]))
            db.execute("DELETE FROM mail_threads WHERE user_id=? AND task_id=?", (user, child["id"]))
        elif primary or remaining != stored:
            # Keep manually merged content reversible without restoring detached mail.
            detach_shared(db, user, child, remaining, removed, sources, primary)
            backup["appended"] = [h for h in backup["appended"] if h["storageId"] not in removed]
            db.execute("UPDATE event_decisions SET backup=? WHERE user_id=? AND id=?",
                       (json.dumps(backup), user, row["id"]))
    db.execute("""DELETE FROM event_sources WHERE user_id=? AND
                  json_extract(fact,'$.storage_id') IN (SELECT value FROM json_each(?))""",
               (user, json.dumps(list(removed))))
    # The keeper can outlive its original source. Promote the next automatic
    # source in place so undo cannot turn that last source into a second task.
    if task.get("recognitionHistory"):
        cid = task["recognitionHistory"][0].get("storageId")
        promoted = db.execute("""SELECT d.id,d.other FROM event_decisions d JOIN event_sources s
            ON d.user_id=s.user_id AND d.other=s.task_id WHERE d.user_id=? AND d.keeper=?
            AND d.action='auto' AND json_extract(s.fact,'$.storage_id')=?
            AND NOT EXISTS(SELECT 1 FROM event_sources WHERE user_id=d.user_id AND task_id=d.keeper)""",
            (user, task["id"], cid)).fetchone()
        if promoted:
            db.execute("DELETE FROM event_decisions WHERE user_id=? AND id=?", (user, promoted["id"]))
            db.execute("UPDATE event_sources SET task_id=? WHERE user_id=? AND task_id=?",
                       (task["id"], user, promoted["other"]))
            db.execute("UPDATE OR IGNORE mail_threads SET task_id=? WHERE user_id=? AND task_id=?",
                       (task["id"], user, promoted["other"]))
            db.execute("DELETE FROM mail_threads WHERE user_id=? AND task_id=?", (user, promoted["other"]))


def trash_from_account(db, account, ApiError):
    user = account["user_id"]
    with task_operations.task_write(db, user, ApiError, record_usage=False) as (workspace, _):
        return detach_account(db, account, workspace["value"])


def detach_account(db, account, tasks):
    user = account["user_id"]
    registry = event_store.Registry(db, user, tasks)
    merges = defaultdict(list)
    for row in db.execute("SELECT * FROM event_decisions WHERE user_id=? AND action IN ('merge','auto')", (user,)):
        merges[registry.root(row["keeper"])].append((row, json.loads(row["backup"])))
    sources = linked_sources(db, user, tasks + [b["task"] for group in merges.values() for _, b in group])
    deleted_at = mail_store.timestamp(time.time())
    before_trash, after_trash = [], []
    for task in tasks:
        primary = task.get("mailOrigin")
        primary_removed = from_account(primary, account)
        history = task.get("recognitionHistory") or []
        remaining, removed = [], []
        for entry in history:
            cid = entry.get("storageId") if isinstance(entry, dict) else None
            info = sources.get(cid)
            # Older clients can retain a request link after the candidate is gone.
            same_request = (not info and primary_removed and isinstance(entry, dict) and primary.get("mailId")
                            and (entry.get("requestId") or "").startswith("mail:" + primary["mailId"] + ":"))
            if same_request or from_account((info or {}).get("origin"), account):
                removed.append(cid)
            else:
                remaining.append(entry)
        if not primary_removed and not removed:
            continue
        if primary_removed:
            other_source = task.get("source") not in (None, "", "邮箱")
        else:
            # A manual task may have no source label and only one (merged) mail link.
            other_source = bool(primary) or task.get("source") != "邮箱"
        group = merges.get(task["id"], [])
        if remaining or other_source or any(not from_account(b["task"].get("mailOrigin"), account) for _, b in group):
            detach_shared(db, user, task, remaining, removed, sources, primary_removed)
            detach_merges(db, user, task, account, removed, sources, group)
        elif not task.get("recycleBin"):
            before_trash.append(dict(task))
            task.update(task_bulk.trash_fields(task, deleted_at))
            after_trash.append(task)
    if before_trash:
        usage.workspace_changes(db, user, before_trash, after_trash)
    return len(after_trash)
