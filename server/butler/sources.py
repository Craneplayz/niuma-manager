"""Dispatch existing recognition and sync jobs, then observe durable business results."""

from datetime import datetime
import json
import re
import time

from contracts import public_import, source_sync
import manual_materials
import public_sources
import recognition
import source_jobs
import task_operations
import text_jobs

from . import dates, delivery, mailbox
from .store import TZ, account, item, muted, preferences, reply, save_message

HISTORY = dict(target="history", label="查看导入记录")
TEACHING = dict(target="teaching", label="教学网同步")
MAIL = dict(target="mail", label="管理邮箱")
PUBLIC = dict(target="public", label="公开活动")
ACTIVE = {"queued", "running", "crawling", "recognizing"}
FAILED = {"failed", "partial_success", "partial_failed", "interrupted", "stopped"}
REPORT_FAILURES = FAILED - {"stopped"}
STATES = {
    "success": "识别完成",
    "succeeded": "完成",
    "no_tasks": "没有发现任务",
    "queued": "等待中",
    "running": "处理中",
    "crawling": "正在获取",
    "recognizing": "识别中",
    "partial_success": "部分失败",
    "partial_failed": "部分失败",
    "stopped": "已停止",
    "failed": "失败",
    "interrupted": "中断",
}
FILE_TYPES = {
    "image/png",
    "image/jpeg",
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def history_link(kind, key):
    # Imports with attachments have a job id for retries and a different
    # recognition request id for the shared "文本与文件" history section.
    if not key or kind not in ("text", "teaching", "file", "mail", "public"):
        return HISTORY
    return dict(target="history", label="查看这次导入", focus="text" if kind == "file" else kind, record=key)


class MaterialReply:
    """Only the existing manual-materials adapter can consume this response."""

    command = "POST"
    headers = {}

    def __init__(self, path):
        self.media_db_path = path

    def reply(self, status, result):
        self.result = result


def material_request(turn, refs):
    rid = "material:" + turn.operation
    missing = dict(value=None, precision="unknown", basis="unknown")
    attachments = []
    for i, ref in enumerate(refs):
        row = turn.db.execute(
            "SELECT * FROM wechat_assets WHERE ref=? AND user_id=?", (ref, turn.uid)
        ).fetchone()
        if not row or row["mime_type"] not in FILE_TYPES:
            raise turn.error(400, "找不到这份材料或格式不支持，请重新上传 PNG、JPG、PDF 或 DOCX。")
        attachments.append(
            dict(
                asset_id="file:" + str(i),
                file_ref=ref,
                origin="unknown",
                original_published_at=missing,
                status="available",
                content_mode="file",
                errors=[],
                **{k: row[k] for k in ("file_name", "mime_type", "size_bytes", "sha256")},
            )
        )
    stamp = turn.now.isoformat(timespec="seconds")
    groups = [attachments] if turn.text else [[a] for a in attachments]
    records = [
        dict(
            input_id=rid + ":" + str(i),
            text=turn.text,
            text_quality="complete" if turn.text else "missing",
            platform="wechat",
            published_at=missing,
            collected_at=stamp,
            timezone="Asia/Shanghai",
            timezone_basis="caller_default",
            source_url=None,
            source_label="用户主动上传的文件",
            source_item_id=None,
            course_or_project=None,
            context=[],
            upstream_hints=None,
            attachments=group,
        )
        for i, group in enumerate(groups)
    ]
    return dict(contract_version="0.3.1", request_id=rid, records=records)


def materials(turn, refs=(), retry=None):
    if not manual_materials.enabled():
        return reply("这里还没有启用文件识别。可以先发文字。", "error")
    turn.begin()
    capture = MaterialReply(turn.path)
    path = "/api/materials/imports"
    if retry:
        path += "/" + retry + "/retry"
        body = dict(retry_id=turn.operation)
    else:
        body = material_request(turn, refs)
    manual_materials.route(
        capture, turn.db, turn.uid, path, body, turn.path.parent, after_commit=turn.after_commit
    )
    turn.track("file", capture.result["job_id"])
    return reply(
        "材料已送去重新识别。" if retry else f"收到了 {len(refs)} 份材料，识别完就告诉你。",
        "queued",
        links=[HISTORY],
    )


def text_import(turn, text):
    stamp = turn.now.isoformat(timespec="seconds")
    rid = "butler:" + turn.operation
    record = dict(
        input_id="manual:" + rid,
        text=text,
        text_quality="complete",
        platform="manual",
        published_at=dict(value=stamp, precision="datetime", basis="upstream_unverified"),
        collected_at=stamp,
        timezone="Asia/Shanghai",
        timezone_basis="caller_default",
        source_url=None,
        source_label="文本导入",
        source_item_id=None,
        course_or_project=None,
        context=[],
        upstream_hints=None,
    )
    turn.begin()
    text_jobs.create(
        turn.db, turn.uid, dict(contract_version="0.2", request_id=rid, records=[record]), turn.error
    )
    turn.track("text", rid)
    turn.after_commit.append(lambda: text_jobs.dispatch(turn.path, turn.error))
    return reply("文字收到了，正在识别任务和时间。", "queued", links=[history_link("text", rid)])


def teaching(turn, parent=None):
    turn.begin()
    if not source_jobs.credential(turn.db, turn.uid):
        return reply(
            "还没连接教学网。请在教学网账号页亲自填写，连接后我就能同步。",
            "guide",
            links=[dict(target="credentials", label="连接教学网")],
        )
    body = dict(contract_version=source_sync.VERSION, operation_id=turn.operation, consent=True)
    kwargs = {}
    if parent:
        old = source_jobs.get(turn.db, turn.uid, parent, turn.error)
        stored = turn.db.execute(
            "SELECT credential FROM source_sync_runs WHERE run_id=? AND user_id=?", (parent, turn.uid)
        ).fetchone()
        if not stored or stored[0] != source_jobs.credential(turn.db, turn.uid):
            raise turn.error(409, "教学网连接已经变化，请重新同步。")
        if old["records"]:
            records, targets = source_jobs.recovery_records(turn.db, turn.uid, old, None, turn.error)
            kwargs = dict(trigger="retry", records=records, parent=parent, recovery_targets=targets)
    if not kwargs:
        body.update(sources=["teaching_web"])
    run = source_jobs.start(turn.db, turn.uid, body, turn.error, **kwargs)
    rid = run["run_id"]
    turn.track("teaching", rid)
    turn.after_commit.append(lambda: source_jobs.launch(turn.path, turn.uid, rid, turn.error))
    return reply(
        "已开始重试教学网失败项。" if parent else "教学网正在同步，有结果就告诉你。",
        "queued",
        links=[history_link("teaching", rid)],
    )


def latest_check(db, uid):
    row = db.execute("SELECT snapshot FROM source_sync_checks WHERE user_id=?", (uid,)).fetchone()
    return json.loads(row[0]) if row else {}


def recent(db, uid):
    entries = []
    for run in source_jobs.history(db, uid)[:12]:
        failed = (
            run["state"] in FAILED
            and not run.get("recovered_by")
            and (
                not run["records"]
                or any(source_jobs.can_retry(r) or source_jobs.needs_collection(r) for r in run["records"])
            )
        )
        entries.append(
            (
                "teaching",
                run["run_id"],
                run["updated_at"],
                "教学网",
                run["state"],
                failed,
                [r["label"] for r in run["records"] if r.get("added") or r["state"] == "failed"][:4],
            )
        )
    for row in db.execute(
        """SELECT j.request_id,j.state,j.updated_at FROM text_import_jobs j
         LEFT JOIN recognition_import_records r ON r.user_id=j.user_id AND r.request_id=j.request_id
         WHERE j.user_id=? AND coalesce(r.archived,0)=0 ORDER BY j.updated_at DESC,j.rowid DESC LIMIT 15""",
        (uid,),
    ):
        entries.append(("text", row[0], row[2], "文字", row[1], row[1] in FAILED, []))
    if manual_materials.enabled():
        for row in db.execute(
            """SELECT j.id,j.status,json_extract(j.request,'$.records[0].collected_at'),j.attempts
             FROM wechat_jobs j JOIN manual_material_jobs m ON j.id=m.job_id
             WHERE j.user_id=? ORDER BY j.rowid DESC LIMIT 15""",
            (uid,),
        ):
            entries.append(("file", row[0], row[2], "文件", row[1], row[1] in FAILED and row[3] < 3, []))
    for row in db.execute(
        """SELECT import_id,imported_at,source_label,added FROM public_import_history
                           WHERE user_id=? ORDER BY imported_at DESC LIMIT 8""",
        (uid,),
    ):
        entries.append(
            (
                "public",
                row[0],
                row[1],
                row[2],
                "succeeded",
                False,
                [e["title"] for e in json.loads(row[3])[:4]],
            )
        )
    for row in db.execute(
        """SELECT import_id,imported_at FROM mail_import_runs
                           WHERE user_id=? AND archived=0 ORDER BY imported_at DESC LIMIT 8""",
        (uid,),
    ):
        total, failed = db.execute(
            "SELECT count(*), count(error) FROM mail_import_members WHERE user_id=? AND import_id=?",
            (uid, row[0]),
        ).fetchone()
        state = "succeeded" if not failed else "failed" if total == failed else "partial_failed"
        entries.append(("mail", row[0], row[1], "邮箱", state, False, []))

    def instant(entry):
        try:
            return datetime.fromisoformat(entry[2].replace("Z", "+00:00")).timestamp()
        except (ValueError, AttributeError, OverflowError):
            return 0

    return sorted(entries, key=instant, reverse=True)


def chosen_import(turn, plan, rows):
    # Read back the stable source and id from the last displayed list. A new
    # sync may have been inserted at the top while the student was replying.
    index = plan.get("index")
    shown = turn.displayed("imports")
    if not index or index < 1 or index > len(shown):
        return None
    return next((r for r in rows if list(r[:2]) == shown[index - 1]), None)


def clarify_import():
    return reply(
        "刚才的列表里没有这一条，或记录已经变化。请重新查看导入记录。",
        "ask",
        suggestions=["查看导入记录", "查看失败项"],
        links=[HISTORY],
    )


def import_summary(turn, row):
    kind, key, stamp, name, state, retry, names = row
    record = key
    if kind == "file":
        receipt = turn.db.execute(
            "SELECT request_id FROM wechat_jobs WHERE user_id=? AND id=?", (turn.uid, key)
        ).fetchone()
        record = receipt[0] if receipt else None
    requests = {record} if kind in ("text", "file") and record else set()
    if kind == "mail":
        requests = {
            row[0]
            for row in turn.db.execute(
                "SELECT request_id FROM mail_import_members WHERE user_id=? AND import_id=? AND error IS NULL",
                (turn.uid, key),
            )
        }
    tasks = matching_tasks(turn.tasks, requests) if requests else []
    if kind == "public":
        saved = turn.db.execute(
            "SELECT added FROM public_import_history WHERE user_id=? AND import_id=?", (turn.uid, key)
        ).fetchone()
        ids = {e["task_id"] for e in json.loads(saved[0])} if saved else set()
        tasks = [t for t in turn.tasks if not t.get("recycleBin") and t["id"] in ids]
    if tasks:
        names = [t["title"] for t in tasks[:3]]
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(TZ).strftime("%m-%d %H:%M")
    except (ValueError, AttributeError, OverflowError):
        when = ""
    text = f"{when}　{name}　{STATES.get(state, '已记录')}"
    return text, names, tasks, history_link(kind, record)


def list_history(turn, plan):
    rows = recent(turn.db, turn.uid)
    if plan.get("source"):
        rows = [r for r in rows if r[0] == plan["source"]]
    if plan.get("failed"):
        rows = [r for r in rows if r[4] in FAILED]
    if plan.get("index") is not None:
        record = chosen_import(turn, plan, rows)
        if not record:
            return clarify_import()
        summary, names, tasks, link = import_summary(turn, record)
        return reply(
            f"第 {plan['index']} 条　" + summary,
            items=[item(t) for t in tasks[:8]],
            details=[] if tasks else names,
            links=[link],
            suggestions=[f"重试第{plan['index']}条"] if record[5] else [],
        )
    rows = rows[:10]
    turn.show_list("imports", [list(r[:2]) for r in rows])
    if not rows:
        return reply("没有找到相应的导入记录。", links=[HISTORY])
    details = []
    suggestions = []
    for i, row in enumerate(rows, 1):
        line, names, _, target = import_summary(turn, row)
        if i == 1:
            link = target
        details.append(f"{i}. " + line + ("　" + "、".join(names) if names else ""))
        if row[5] and len(suggestions) < 3:
            suggestions.append(f"重试第{i}条")
    if link is not HISTORY:
        link["label"] = "查看第一条记录"
    return reply(
        "最近的导入记录在这里。说“看看第几条”可以核对详情。",
        details=details,
        links=[link],
        suggestions=suggestions,
    )


def retry_target(message):
    """A short reply to an identified teaching result never retries a different source."""
    if message.get("role") != "assistant" or message.get("kind") not in ("event", "answer"):
        return None
    if "重试教学网失败项" not in message.get("suggestions", []):
        return None
    return next(
        (
            link.get("record")
            for link in message.get("links", [])
            if link["target"] == "history" and link.get("focus") == "teaching"
        ),
        None,
    )


def retry_request(text):
    return bool(
        re.fullmatch(
            r"(?:请|帮我|再|那就|好,?)*(?:重试(?:一下|一次|教学网失败项)?|再试试|试一次|再试一下)(?:吧|好|谢谢)?[。.!]*",
            dates.norm(text),
        )
    )


def retry(turn, plan, confirmed):
    if not plan.get("job") and not plan.get("index") and retry_request(turn.text):
        row = turn.db.execute(
            "SELECT payload,created FROM butler_messages WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (turn.uid,),
        ).fetchone()
        if row and (key := retry_target(json.loads(row["payload"]))):
            if not 0 <= time.time() - row["created"] < 600:
                return reply("这次同步结果已经超过十分钟。请先核对导入记录再重试。", "ask", links=[HISTORY])
            plan = dict(plan, source="teaching", job=key)
    rows = [r for r in recent(turn.db, turn.uid) if not plan.get("source") or r[0] == plan["source"]]
    if plan.get("index") is not None:
        record = chosen_import(turn, plan, rows)
        if not record:
            return clarify_import()
        if not record[5]:
            return reply("这一条目前不能重试。其他记录没有改动。", links=[import_summary(turn, record)[3]])
        rows = [record]
    failed = [r for r in rows if r[5]]
    if plan.get("job"):
        failed = [r for r in failed if r[1] == plan["job"]]
    if not failed:
        return reply("没有找到可以重试的失败项。", links=[HISTORY])
    kind, key, _, label, *_ = failed[0]
    if len(failed) > 1 and not confirmed:
        shown = failed[:10]
        turn.show_list("imports", [list(r[:2]) for r in shown])
        return turn.ask(
            f"有多次失败，先重试最近一次{label}导入吗？",
            dict(plan, job=key, source=kind),
            links=[HISTORY],
            details=[f"{i}. " + import_summary(turn, r)[0] for i, r in enumerate(shown, 1)],
            suggestions=["确认", "重试第2条", "取消"],
        )
    if kind == "file":
        return materials(turn, retry=key)
    if kind == "teaching":
        return teaching(turn, parent=key)
    turn.begin()
    recognition.require_unarchived_import(turn.db, turn.uid, key, turn.error)
    if not turn.db.execute(
        """UPDATE text_import_jobs SET state='queued',attempt=attempt+1,error=NULL,updated_at=?
                            WHERE user_id=? AND request_id=? AND state IN ('failed','partial_success','stopped','interrupted')""",
        (text_jobs.stamp(), turn.uid, key),
    ).rowcount:
        raise turn.error(409, "这条记录的状态已变化，请重新查看导入记录。")
    turn.after_commit.append(lambda: text_jobs.dispatch(turn.path, turn.error))
    turn.track("text", key)
    return reply("已重新提交这段文字，结果会出现在这里。", "queued", links=[history_link("text", key)])


def matching_tasks(tasks, request_ids):
    return [
        t
        for t in tasks
        if not t.get("recycleBin")
        and any(
            isinstance(h, dict) and h.get("requestId") in request_ids
            for h in t.get("recognitionHistory") or []
        )
    ]


def public_list(turn, plan):
    row = turn.db.execute(
        """SELECT * FROM public_source_runs WHERE user_id=? AND state='succeeded'
                            ORDER BY rowid DESC LIMIT 1""",
        (turn.uid,),
    ).fetchone()
    if not row:
        return reply(
            "还没获取活动。要看看哪个学院？",
            "ask",
            suggestions=["获取计算机学院讲座", "获取生科活动", "获取教育学院活动"],
        )
    events = json.loads(row["result"])["events"][:10]
    if not events:
        return reply("这次没有可加入的活动。", links=[PUBLIC])
    if plan.get("index"):
        options = turn.context.get("public", {})
        if options.get("run") != row["id"] or plan["index"] > len(options["ids"]) or plan["index"] < 1:
            return reply("活动列表有变化，请重新查看。", suggestions=["查看活动结果"])
        turn.begin()
        body = dict(
            contract_version=public_import.VERSION,
            tasks_version=turn.snapshot["version"],
            event_ids=[options["ids"][plan["index"] - 1]],
        )
        result = public_sources.import_events(turn.db, turn.uid, row["id"], body, turn.error)
        if not result["added"]:
            return reply("这场活动已经在清单里，没重复添加。")
        added = [
            t for t in task_operations.workspace(turn.db, turn.uid)["value"] if t["id"] in result["added"]
        ]
        from .actions import snapshot_inverse

        turn.inverse = snapshot_inverse([], added)
        turn.remember(added)
        return reply("已将这场活动加入通知。", "done", items=list(map(item, added)), changed=["tasks"])
    turn.remember([])
    turn.context["public"] = dict(run=row["id"], ids=[e["id"] for e in events])
    return reply(
        "想去哪个？可以说“加入第 2 个活动”。",
        details=[f"{i}. {e['title']}　{(e['start_time'] or '')[:16]}" for i, e in enumerate(events, 1)],
        links=[PUBLIC],
        suggestions=["加入第1个活动"],
    )


def run(turn, plan, confirmed=False):
    op = plan["op"]
    if op == "file":
        return materials(turn, turn.body["files"])
    if op == "import":
        return text_import(turn, plan["text"])
    if op == "sync":
        return teaching(turn)
    if op == "retry":
        return retry(turn, plan, confirmed)
    if op == "history":
        return list_history(turn, plan)
    if op == "public_list":
        return public_list(turn, plan)
    if op == "public":
        turn.begin()
        body = dict(
            contract_version=public_import.VERSION, operation_id=turn.operation, source_id=plan["source"]
        )
        row = public_sources.start_run(turn.db, turn.uid, body, turn.error)
        turn.track("public", row["id"])
        turn.after_commit.append(lambda: public_sources.launch(turn.path, turn.uid, row))
        return reply("已开始获取" + public_import.SOURCES[plan["source"]] + "。", "queued", links=[PUBLIC])
    if op == "mail":
        return mailbox.check(turn, plan, confirmed)
    if op == "mail_status":
        return mailbox.status(turn)
    if op == "mail_ignored":
        return mailbox.ignored(turn, plan, confirmed)
    if op == "stop_sync":
        turn.begin()
        active = list(source_jobs.active_runs(turn.db, turn.uid))
        for sync in active:
            source_jobs.stop(turn.db, sync)
        return reply(
            "已请求停止本轮教学网同步。" if active else "没有正在执行的教学网同步。", links=[TEACHING]
        )
    active = list(source_jobs.active_runs(turn.db, turn.uid))
    last = latest_check(turn.db, turn.uid)
    if active:
        return reply("教学网正在同步，还没有最终结果。", links=[TEACHING])
    if last:
        if last["state"] in REPORT_FAILURES:
            report = teaching_report(turn.db, turn.uid, last["run_id"])
            if report:
                return reply(
                    report["text"],
                    details=[last["updated_at"]],
                    links=report["links"],
                    suggestions=report.get("suggestions"),
                )
        return reply(
            "最近一次教学网同步" + STATES.get(last["state"], "已结束") + "。",
            details=[last["updated_at"]],
            links=[HISTORY],
        )
    return reply("还没有教学网检查记录。", links=[TEACHING])


def sync_issue(run):
    """Only use public failure codes. Provider text may contain sensitive details."""
    error = run.get("error") or {}
    return {
        "teaching_login_failed": "教学网登录没有成功。请先确认能在学校网站登录，再检查教学网连接。",
        "teaching_credentials": "请先到教学网账号页检查连接。",
        "teaching_verification_required": "教学网需要本人验证。请先在学校网站完成验证。",
        "teaching_unreachable": "暂时连不上学校网站。可以稍后重试。",
        "teaching_timeout": "教学网响应超时，已保存的任务还在。回复“重试”可以再同步一次。",
        "teaching_page_failed": "教学网页面没能打开。可以稍后重试，或直接发通知原文。",
        "teaching_export_failed": "暂时读不到教学网返回的内容。可以先发通知原文。",
    }.get(error.get("user_code"), "")


def teaching_report(db, uid, key):
    row = db.execute(
        "SELECT state,snapshot FROM source_sync_runs WHERE user_id=? AND run_id=?", (uid, key)
    ).fetchone()
    if not row or row["state"] in ACTIVE:
        return None
    run = json.loads(row["snapshot"])
    counts = run.get("counts", {})
    state = row["state"]
    failed = state in REPORT_FAILURES
    lines = [r["label"] for r in run["records"] if r.get("added") or r["state"] == "failed"][:6]
    links = [history_link("teaching", key)]
    problem = sync_issue(run) if failed else ""
    manual = (run.get("error") or {}).get("user_code") in (
        "teaching_login_failed",
        "teaching_verification_required",
        "teaching_credentials",
    )
    if manual and failed:
        links.insert(0, dict(target="credentials", label="检查教学网连接"))
    if problem and not run["records"]:
        message = problem
    else:
        message = f"教学网同步{STATES.get(state, '已结束')}，新增 {counts.get('added', 0)} 项。" + problem
    return reply(
        message,
        "event",
        details=lines,
        gesture="explain" if failed else "announce",
        links=links,
        changed=["tasks"],
        suggestions=["重试教学网失败项"] if failed and not manual else [],
    )


def claim_result(db, uid, key, stamp):
    # A tracked job, an explicit subscription and a later suggestion can all
    # observe the same completed run. Claim it in the same transaction as the notice.
    return bool(
        db.execute("INSERT OR IGNORE INTO butler_seen VALUES(?,?,?)", (uid, "result:" + key, stamp)).rowcount
    )


def observe(db, uid, job):
    kind, key = job["kind"], job["job_id"]
    if kind == "mail":
        return mailbox.observe(db, uid, job)
    if kind == "teaching":
        return teaching_report(db, uid, key)
    if kind == "public":
        row = db.execute("SELECT * FROM public_source_runs WHERE user_id=? AND id=?", (uid, key)).fetchone()
        if not row or row["state"] in ACTIVE:
            return None
        if row["state"] == "failed":
            return reply("本次没有成功获取公开活动，请稍后重试。", "event", gesture="explain", links=[PUBLIC])
        n = len(json.loads(row["result"])["events"])
        return reply(f"找到 {n} 场公开活动。", "event", suggestions=["查看活动结果"], links=[PUBLIC])
    if kind == "file" and manual_materials.enabled():
        row = db.execute(
            "SELECT status,request_id FROM wechat_jobs WHERE user_id=? AND id=?", (uid, key)
        ).fetchone()
    elif kind == "text":
        row = db.execute(
            "SELECT state,request_id FROM text_import_jobs WHERE user_id=? AND request_id=?", (uid, key)
        ).fetchone()
    else:
        return None
    if not row or row[0] in ACTIVE:
        return None
    rows = matching_tasks(task_operations.workspace(db, uid)["value"], {row[1]})
    failed = row[0] in FAILED
    if failed:
        message = "有一部分没能识别，已保存的内容还在。" if rows else "识别没能完成，请在导入记录查看原因。"
    elif rows:
        message = f"识别完了，有 {len(rows)} 条相关任务或通知。"
    else:
        message = "识别完了，没有需要新增的任务。"
    return reply(
        message,
        "event",
        gesture="explain" if failed else "announce",
        items=[item(t) for t in rows[:8]],
        links=[history_link(kind, row[1])],
        changed=["tasks"],
        suggestions=[("重试文件失败项" if kind == "file" else "重试文字失败项")] if failed else [],
    )


def collect(db, uid, *, now=None):
    for job in db.execute(
        "SELECT * FROM butler_jobs WHERE user_id=? ORDER BY created LIMIT 20", (uid,)
    ).fetchall():
        result = observe(db, uid, job)
        if not result and time.time() - job["created"] < 86400:
            continue
        if not result:
            result = reply(
                "没有查到这次导入的最终结果，请在导入记录里核对。",
                "event",
                gesture="explain",
                links=[HISTORY],
            )
        clock = now or datetime.now(TZ)
        prefs = preferences(account(db, uid))
        silent = muted(prefs, clock)
        if silent:
            result["silent"] = True
        claim_result(db, uid, job["job_id"], clock.timestamp())
        purpose = "" if job["channel"] == "wechat" else "result"
        save_message(
            db,
            uid,
            "system",
            result,
            send=not purpose or delivery.enabled(prefs, purpose) and not silent,
            purpose=purpose,
        )
        db.execute(
            "DELETE FROM butler_jobs WHERE user_id=? AND kind=? AND job_id=?",
            (uid, job["kind"], job["job_id"]),
        )
