"""Mail import receipts. Recognition keeps its own evidence and retry state."""
import json
import re
from datetime import datetime, timezone

from contracts.mail_import import is_import
from contracts.recognition_errors import describe
from server import recognition_diagnostics as diagnostics


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mail_import_runs(
        user_id TEXT NOT NULL, import_id TEXT NOT NULL, account_id TEXT NOT NULL, address TEXT NOT NULL,
        run TEXT NOT NULL, imported_at TEXT NOT NULL, unbound INTEGER NOT NULL DEFAULT 0,
        archived INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(user_id,import_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS mail_import_members(
        user_id TEXT NOT NULL, request_id TEXT NOT NULL, import_id TEXT, error TEXT,
        PRIMARY KEY(user_id,request_id))""")
    db.execute("CREATE INDEX IF NOT EXISTS mail_import_members_run ON mail_import_members(user_id,import_id)")


def trial_id(trial):
    return f"mail:trial:{trial['trial_id']}:{trial['run']}"


def save_run(db, acc, import_id, kind, imported_at, *, unbound=False):
    db.execute("""INSERT INTO mail_import_runs(user_id,import_id,account_id,address,run,imported_at,unbound)
        VALUES(?,?,?,?,?,?,?) ON CONFLICT(user_id,import_id) DO NOTHING""",
        (acc["user_id"], import_id, acc["account_id"], acc["address"], kind, imported_at, unbound))


def remember(db, acc, import_id, kind, started, error=None):
    """One pointer per binding, including the latest check without a history row."""
    receipt = dict(import_id=import_id, run=kind, imported_at=started, error_code=error)
    db.execute("UPDATE mail_accounts SET last_import=? WHERE user_id=? AND account_id=?",
               (json.dumps(receipt), acc["user_id"], acc["account_id"]))


def last_import(db, acc):
    if not acc["last_import"]:
        return None
    receipt = json.loads(acc["last_import"])
    key = (acc["user_id"], receipt["import_id"])
    run = db.execute("""SELECT account_id,archived FROM mail_import_runs WHERE user_id=? AND import_id=?""", key).fetchone()
    if run and (run["archived"] or run["account_id"] != acc["account_id"]):
        return None
    # Empty checks do not fill the permanent history. Only the current receipt
    # can be opened explicitly, and it is never linked to an older result.
    receipt.update(listed=bool(run), added=0, updated=0, failed=0, failure_reason=None)
    if not run:
        return receipt
    # Merges also resolve as 'create'. Count actual publications once per mail,
    # even when one message has several candidates or a second recognition pass.
    totals = db.execute("""WITH per_mail AS (
        SELECT m.user_id, substr(json_extract(c.candidate,'$.input_id'),length('mail:')+1) AS mail_id,
            count(CASE WHEN json_extract(c.resolution,'$.action') IN ('update','postpone','cancel') THEN 1 END) AS updated
        FROM mail_import_members m JOIN recognition_candidates c USING(user_id,request_id)
        WHERE m.user_id=? AND m.import_id=? AND c.state='applied'
        GROUP BY m.user_id,mail_id)
        SELECT coalesce(sum(coalesce(s.tasks+s.notices, t.tasks+t.notices)),0), coalesce(sum(updated),0)
        FROM per_mail LEFT JOIN mail_messages s USING(user_id,mail_id)
        LEFT JOIN mail_trial_messages t USING(user_id,mail_id)""", key).fetchone()
    failed, first = db.execute("""SELECT count(*),min(json_extract(error,'$.failure.reason'))
        FROM mail_import_members WHERE user_id=? AND import_id=? AND error IS NOT NULL""", key).fetchone()
    receipt.update(added=totals[0], updated=totals[1], failed=failed, failure_reason=first)
    return receipt


def attach(db, user, request_id, import_id):
    # Members can precede their run. Preview rounds and entirely quiet checks
    # have no visible run, but their original recognition evidence stays intact.
    db.execute("""INSERT INTO mail_import_members(user_id,request_id,import_id) VALUES(?,?,?)
        ON CONFLICT(user_id,request_id) DO UPDATE SET import_id=excluded.import_id""", (user, request_id, import_id))


def updated_task(db, user, request_id):
    return db.execute("""SELECT 1 FROM recognition_candidates WHERE user_id=? AND request_id=?
        AND state='applied' AND json_extract(resolution,'$.action') IN ('update','postpone','cancel') LIMIT 1""",
        (user, request_id)).fetchone() is not None


def check_error(db, acc, check, mail_id, error=None):
    import_id, started = check
    save_run(db, acc, import_id, "check", started)
    save_error(db, acc["user_id"], import_id, mail_id, error)


def save_error(db, user, import_id, mail_id, error):
    # A later attempt can replace the raw batch or succeed without ever having
    # saved a failed batch. Give this check its own durable, content-free receipt.
    detail = diagnostics.compact(error) if error else describe(dict(code="agent_unavailable", retryable=True))
    detail = dict(detail, input_id="mail:" + mail_id)
    rid = f"{import_id}:error:{mail_id}"
    db.execute("""INSERT INTO mail_import_members(user_id,request_id,import_id,error) VALUES(?,?,?,?)
        ON CONFLICT(user_id,request_id) DO UPDATE SET error=excluded.error""",
        (user, rid, import_id, json.dumps(detail)))


def clear_trial_error(db, user, import_id, mail_id):
    db.execute("DELETE FROM mail_import_members WHERE user_id=? AND request_id=? AND error IS NOT NULL",
               (user, f"{import_id}:error:{mail_id}"))


def fields(row):
    return dict(importId=row["import_id"], importedAt=row["imported_at"], importSource="邮箱", importKind="mail",
                importMail=dict(accountId=row["account_id"], address=row["address"], run=row["run"],
                                unbound=bool(row["unbound"])))


def extra_batches(db, user):
    # An explicitly confirmed trial can contain only header-filtered messages.
    # It still has a receipt while any requested follow-up recognition is pending.
    rows = db.execute("""SELECT r.*, m.request_id, m.error FROM mail_import_runs r
        LEFT JOIN mail_import_members m USING(user_id,import_id)
        WHERE r.user_id=? AND r.archived=0 AND (m.error IS NOT NULL OR (m.request_id IS NULL AND r.run='trial'))
        ORDER BY r.imported_at DESC, m.rowid DESC""", (user,))
    for row in rows:
        rid = row["request_id"] or row["import_id"]
        error = diagnostics.hydrate(db, user, json.loads(row["error"])) if row["error"] else None
        records, outcomes = [], []
        if error:
            mid = error["input_id"]
            records.append(dict(input_id=mid, platform="email", source_label="邮箱", source_url=None,
                                source_item_id=mid.removeprefix("mail:"), text="", text_quality="missing",
                                published_at=dict(value=None, precision="unknown", basis="unknown"),
                                collected_at=None, timezone=None, timezone_basis="unknown",
                                course_or_project=None, context=[], upstream_hints=None))
            outcomes.append(dict(input_id=mid, status="failed", task_ids=[], warnings=[]))
        yield dict(request=dict(contract_version="0.2", request_id=rid, records=records),
                   result=dict(contract_version="0.2", request_id=rid, status="failed" if error else "no_tasks",
                               record_results=outcomes, tasks=[], errors=[error] if error else []),
                   demo=False, items=[], sourceSyncManaged=False, **fields(row))


def archive(db, user, ids):
    """Resolve either a displayed member or a run ID, within the caller's owner transaction."""
    rows = db.execute("""WITH wanted(id) AS (SELECT value FROM json_each(?))
        SELECT id,m.import_id FROM wanted JOIN mail_import_members m ON m.user_id=? AND m.request_id=id
            JOIN mail_import_runs r ON r.user_id=m.user_id AND r.import_id=m.import_id
        UNION ALL SELECT id,r.import_id FROM wanted JOIN mail_import_runs r ON r.user_id=? AND r.import_id=id""",
        (json.dumps(ids), user, user)).fetchall()
    for group in {row[1] for row in rows}:
        db.execute("UPDATE mail_import_runs SET archived=1 WHERE user_id=? AND import_id=?", (user, group))
        db.execute("""UPDATE recognition_candidates SET state='ignored',version=version+1 WHERE user_id=?
            AND state='pending' AND request_id IN
            (SELECT request_id FROM mail_import_members WHERE user_id=? AND import_id=?)""", (user, user, group))
    return {row[0] for row in rows}


def _old_bindings(db):
    accounts = {(r["user_id"], r["account_id"]): r for r in db.execute(
        "SELECT user_id,account_id,address,bound_at,last_check FROM mail_accounts")}
    addresses = {key: row["address"] for key, row in accounts.items()}
    # Both origins survive unbinding. Never attribute an old run to a new
    # binding just because its owner reused the same address.
    for user, aid, address in db.execute("""SELECT DISTINCT t.user_id,coalesce(m.added_account,a.account_id),t.address
        FROM mail_trials t JOIN mail_trial_messages m USING(user_id,trial_id)
        LEFT JOIN mail_admissions a USING(user_id,mail_id)"""):
        if aid:
            addresses[user, aid] = address
    for user, value in db.execute("""SELECT user_id,value FROM workspace WHERE name='tasks'
        AND value LIKE '%"mailOrigin"%'"""):
        for task in json.loads(value):
            origin = task.get("mailOrigin") if isinstance(task, dict) else None
            if isinstance(origin, dict) and isinstance(origin.get("accountId"), str) and isinstance(origin.get("address"), str):
                addresses.setdefault((user, origin["accountId"]), origin["address"])
    # Old bindings were deleted on removal, but trials keep every distinct
    # owner/address. A sole historical address is unambiguous even after task deletion.
    for user, address in db.execute("SELECT user_id,min(address) FROM mail_trials GROUP BY user_id HAVING count(*)=1"):
        for (aid,) in db.execute("SELECT DISTINCT account_id FROM mail_messages WHERE user_id=?", (user,)):
            addresses.setdefault((user, aid), address)
    return accounts, addresses


def _confirmed_trials(db, accounts):
    trials = db.execute("""SELECT t.* FROM mail_trials t LEFT JOIN mail_import_runs r
        ON r.user_id=t.user_id AND r.import_id='mail:trial:' || t.trial_id || ':' || t.run
        WHERE t.decision IS NOT NULL AND coalesce(json_extract(t.decision,'$.skipped'),0)=0
        AND r.import_id IS NULL""")
    for trial in trials:
        user, tid, address = trial["user_id"], trial["trial_id"], trial["address"]
        at = json.loads(trial["decision"])["decided_at"]
        decided = datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()
        active = next((a for a in accounts.values() if a["user_id"] == user and a["address"] == address
                       and a["bound_at"] <= decided), None)
        if active:
            aid = active["account_id"]
        else:
            # Prefer evidence from the selection, then the binding that ran
            # the preview. An ambiguous older binding keeps the trial identity.
            rows = db.execute("""SELECT m.added_account,a.account_id FROM mail_trial_messages m
                LEFT JOIN mail_admissions a USING(user_id,mail_id) WHERE m.user_id=? AND m.trial_id=?""", (user, tid))
            selected, admitted = set(), set()
            for added, original in rows:
                if added and (user, added) not in accounts:
                    selected.add(added)
                if original and (user, original) not in accounts:
                    admitted.add(original)
            known = selected or admitted
            aid = next(iter(known)) if len(known) == 1 else tid
        save_run(db, dict(user_id=user, account_id=aid, address=address), trial_id(trial), "trial", at,
                 unbound=active is None)


def backfill(db):
    # Schema creation and the migration marker commit together with the
    # receipts. A restart after an interrupted upgrade repeats the whole step.
    db.execute("CREATE TABLE IF NOT EXISTS import_history_migrations(version INTEGER PRIMARY KEY)")
    if db.execute("SELECT 1 FROM import_history_migrations WHERE version=1").fetchone():
        return
    accounts, addresses = _old_bindings(db)
    _confirmed_trials(db, accounts)
    # Only v1/v2 mailbox workers use these request IDs. Check the actual
    # source as well, since older manual clients chose their own request IDs.
    rows = db.execute("""SELECT b.user_id,b.request_id,b.request,b.result,i.import_id,i.created_at,i.archived
        FROM recognition_batches b LEFT JOIN recognition_import_records i USING(user_id,request_id)
        LEFT JOIN mail_import_members m USING(user_id,request_id)
        WHERE b.request_id GLOB 'mail:*' AND m.request_id IS NULL ORDER BY b.rowid DESC""")
    for row in rows:
        request = json.loads(row["request"])
        record = next((r for r in request.get("records", []) if is_import(r)), None)
        if not record:
            continue
        user, rid = row["user_id"], row["request_id"]
        mid = record.get("source_item_id") or record["input_id"].removeprefix("mail:")
        trial = db.execute("SELECT trial_id FROM mail_trial_messages WHERE user_id=? AND mail_id=?", (user, mid)).fetchone()
        if trial:
            match = re.search(r":trial:(\d+)(?::missed)?$", rid)
            run = int(match[1]) if match else 1
            group = f"mail:trial:{trial['trial_id']}:{run}"
            attach(db, user, rid, group)
            continue
        msg = db.execute("""SELECT account_id,admitted,tasks,notices FROM mail_messages
            WHERE user_id=? AND mail_id=?""", (user, mid)).fetchone()
        aid = msg["account_id"] if msg else "unknown"
        acc = accounts.get((user, aid))
        binding = dict(user_id=user, account_id=aid, address=addresses.get((user, aid), ""))
        at = row["created_at"] or record.get("collected_at") or ""
        kind, group = "legacy", "mail:legacy:" + aid
        if row["import_id"] and row["import_id"] != rid:
            kind, group = "check", f"mail:check:{aid}:{row['import_id']}"
        elif acc and acc["last_check"] is not None and msg["admitted"] is not None and msg["admitted"] >= acc["last_check"]:
            # Old versions retained only the latest check start. Never bucket
            # unrelated older checks by delivery day or nearby timestamps.
            at = datetime.fromtimestamp(acc["last_check"], timezone.utc).isoformat().replace("+00:00", "Z")
            kind, group = "check", f"mail:check:{aid}:{at}"
        result = json.loads(row["result"])
        if result.get("status") == "failed":
            # A retry can reuse the request ID after upgrade. Preserve the
            # original error in its check, respecting any earlier archive.
            attach(db, user, rid, None)
            if not row["archived"]:
                save_run(db, binding, group, kind, at, unbound=not acc)
                save_error(db, user, group, mid, next(iter(result.get("errors", [])), None))
            continue
        attach(db, user, rid, group)
        if row["archived"]:
            continue
        if (result.get("errors") or result.get("status") in ("failed", "partial_success")
                or (msg and (msg["tasks"] or msg["notices"])) or updated_task(db, user, rid)
                or (not msg and result.get("tasks"))):
            save_run(db, binding, group, kind, at, unbound=not acc)
    db.execute("INSERT INTO import_history_migrations(version) VALUES(1)")
