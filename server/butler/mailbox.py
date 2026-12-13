"""User-facing mail preferences. Binding, consent and credentials stay in the mail page."""

import re

import mail_feedback
import mail_profile
import mail_store
import mail_sync
from contracts import mail_import as spec
from server import mail_history

from . import dates
from .store import digest, reply

MAIL = dict(target="mail", label="管理邮箱")
CATEGORIES = {
    "course_change": "课程变动|考试变动|课程和考试的变动|调课|改教室",
    "course_work": "作业|课程|考试|选课|测验",
    "admin": "行政|校务|奖学金|宿舍",
    "personal": "私信|单独联系|个人联系|约见",
    "result": "成绩|结果|录取",
    "talk": "讲座|论坛|学术报告",
    "activity": "活动|比赛|志愿",
    "survey": "问卷|调研",
    "recruit": "招聘|招新|实习",
    "digest": "汇总|周报|摘要|订阅",
    "receipt": "回执|自动回复",
    "code_platform": "代码|github|开发工具",
}
STAGES = {"本科": "undergraduate", "硕士": "master", "博士": "phd", "其他": "other"}
STAGE_NAMES = {v: k for k, v in STAGES.items()}


def categories(text, enabled):
    patch = {}
    for key, pattern in CATEGORIES.items():
        if re.search(pattern, text):
            patch[key] = enabled
            text = re.sub(pattern, "", text)
    return patch


def intent(text, toggle):
    if not re.search("邮箱|邮件|发件人", text):
        return None
    if re.search("忽略的发件人|忽略列表|发件人黑名单|发件人列表|忽略发件人", text):
        return dict(op="mail_ignored")
    remove = re.search(
        r"(?:恢复|取消忽略|不再忽略|移出黑名单)(?:第)?(" + dates.NUMBER + r")(?:个|位|名)(?:邮件)?发件人",
        text,
    )
    if remove:
        return dict(op="mail_ignored", index=dates.number(remove[1]))
    if re.search(
        "同步状态|连接状态|导入状态|邮箱状态|连接情况|查看绑定|哪些邮箱|上次检查|上次同步|同步了吗|多久检查",
        text,
    ):
        return dict(op="mail_status")
    if re.search("邮箱|邮件", text) and re.search("识别|导入|提取|过滤|偏好|身份|设置", text):
        if re.search(
            r"(?:查看|查查|看看|哪些|目前|当前|现在|什么|开了吗|关了吗|是否|有没有)", text
        ) and re.search("偏好|类型|设置|识别哪些|提取哪些|身份|开了吗|关了吗", text):
            return dict(op="mail_profile")
        identity = {}
        if re.search("设置|设为|改成|改为|改到|身份|偏好", text):
            year = re.search(
                r"((?:20|21)[0-9]{2})(?:年入学|级|年级)|(?:入学年(?:份)?)(?:设为|改成|改为|是|为|:)?((?:20|21)[0-9]{2})",
                text,
            )
            if year:
                identity["entry_year"] = int(year[1] or year[2])
            stage = re.search("本科|硕士|博士", text)
            if stage:
                identity["stage"] = STAGES[stage[0]]
            dept = re.search("(?:院系|学院|系别)(?:改为|改成|设为|设置为|为|是|:)([^,。]+)", text)
            if dept:
                identity["department"] = dept[1].strip('「」"《》“”')
            note = re.search("(?:备注|补充说明|额外要求)(?:改为|改成|设为|设置为|为|是|:)(.+)", text)
            if identity or note:
                patch = {"identity": identity}
                if note:
                    patch["notes"] = note[1]
                label = "、".join(
                    filter(
                        None,
                        [
                            STAGE_NAMES.get(identity.get("stage")),
                            str(identity["entry_year"]) + "级" if "entry_year" in identity else "",
                            identity.get("department"),
                            "识别备注“" + note[1] + "”" if note else "",
                        ],
                    )
                )
                return dict(
                    op="mail_profile",
                    patch=patch,
                    tentative=True,
                    description="把邮件识别偏好更新为" + label + "。只对以后收到的邮件生效",
                )
        if toggle is not None:
            patch = categories(text, toggle)
            if patch:
                return dict(op="mail_profile", patch=dict(types=patch))
        if re.search(
            "邮件偏好|邮箱偏好|识别偏好|识别设置|邮件类型|邮箱类型|识别类型|邮箱识别$|邮件识别$", text
        ):
            return dict(op="mail_profile")
    return None


def profile(turn, plan):
    patch = plan.get("patch")
    if patch:
        turn.begin()
    current = mail_profile.get(turn.db, turn.uid)
    consent = current.get("consent_version") == spec.CONSENT
    if not consent:
        return reply("请先在邮箱页面阅读并确认收取范围，之后可以让我调整识别偏好。", "guide", links=[MAIL])
    if not patch:
        selected = "、".join(spec.TYPES[k][0] for k, on in current["types"].items() if on)
        ignored = "、".join(spec.TYPES[k][0] for k, on in current["types"].items() if not on)
        identity = current["identity"]
        parts = [
            STAGE_NAMES.get(identity["stage"]),
            str(identity["entry_year"] or ""),
            identity["department"],
        ]
        return reply(
            "邮件识别会沿用这些偏好。",
            details=[
                "识别　" + (selected or "无"),
                "略过　" + (ignored or "无"),
                "身份　" + (" · ".join(filter(None, parts)) or "未设置"),
                "备注　" + (current["notes"] or "未设置"),
            ],
            links=[MAIL],
        )
    if plan.get("expected") and plan["expected"] != digest(current):
        raise turn.error(409, "邮箱识别偏好已有新改动，请重新核对。")
    try:
        previous = {k: current[k] for k in ("identity", "types", "notes")}
        if mail_profile.merge(previous, patch) == previous:
            return reply("已经是这个设置了。", links=[MAIL])
        result = mail_profile.save(turn.db, turn.uid, dict(patch, consent_version=spec.CONSENT))
    except mail_store.MailError:
        raise turn.error(400, "请核对邮件识别偏好。院系最多 40 字，备注最多 300 字。") from None
    turn.inverse = dict(kind="mail_profile", patch=previous, expected=digest(result))
    lines = [spec.TYPES[k][0] + "　" + ("开启" if v else "关闭") for k, v in patch.get("types", {}).items()]
    return reply(
        "已更新邮件识别偏好，对新邮件生效。", "done", details=lines, links=[MAIL], changed=["sources"]
    )


def ignored(turn, plan, confirmed):
    rows = mail_feedback.ignored(turn.db, turn.uid, "GET", False, {})["senders"]
    chosen = plan.get("index")
    if not chosen or chosen < 1 or chosen > len(rows):
        turn.show_list("ignored", [digest(r) for r in rows[:20]])
        return reply(
            f"忽略列表里有 {len(rows)} 个发件人。",
            links=[MAIL],
            details=[f"{i}. {r['sender_address']}" for i, r in enumerate(rows[:20], 1)],
            suggestions=["取消忽略第1个发件人"] if rows else [],
        )
    record = rows[chosen - 1]
    shown = turn.displayed("ignored")
    if chosen > len(shown) or digest(record) != shown[chosen - 1]:
        return reply("先核对最新的发件人列表吧。", "ask", suggestions=["查看忽略的发件人"])
    if not confirmed:
        return turn.ask("以后重新检查来自 " + record["sender_address"] + " 的邮件吗？", plan)
    turn.begin()
    rows = mail_feedback.ignored(turn.db, turn.uid, "GET", False, {})["senders"]
    if record not in rows:
        raise turn.error(409, "发件人列表已变化，请重新查看。")
    raw = turn.db.execute(
        """SELECT * FROM mail_ignored WHERE user_id=? AND account_id=? AND sender_address=?""",
        (turn.uid, record["account_id"], record["sender_address"]),
    ).fetchone()
    mail_feedback.ignored(
        turn.db, turn.uid, "POST", True, {k: record[k] for k in ("account_id", "sender_address")}
    )
    turn.remember([])
    turn.inverse = dict(kind="mail_sender", record=dict(raw))
    return reply("已取消忽略，对后续新邮件生效。", "done", links=[MAIL], changed=["sources"])


def restore_sender(turn, inverse):
    record = inverse["record"]
    aid = record["account_id"]
    sender = record["sender_address"]
    if (
        not turn.db.execute(
            "SELECT 1 FROM mail_accounts WHERE user_id=? AND account_id=?", (turn.uid, aid)
        ).fetchone()
        or turn.db.execute(
            "SELECT 1 FROM mail_ignored WHERE user_id=? AND account_id=? AND sender_address=?",
            (turn.uid, aid, sender),
        ).fetchone()
    ):
        raise turn.error(409, "邮箱或发件人列表已有变化。")
    turn.db.execute(
        """INSERT INTO mail_ignored(user_id,account_id,sender_address,source,created_at)
                       VALUES(?,?,?,?,?)""",
        (turn.uid, aid, sender, record["source"], record["created_at"]),
    )


def status(turn):
    accounts = turn.db.execute(
        "SELECT * FROM mail_accounts WHERE user_id=? ORDER BY bound_at,account_id", (turn.uid,)
    ).fetchall()
    turn.show_list("mailboxes", [acc["account_id"] for acc in accounts])
    if not accounts:
        return reply("还没有绑定邮箱。请在邮箱页面亲自完成连接。", "guide", links=[MAIL])
    lines = []
    for i, acc in enumerate(accounts, 1):
        last = mail_history.last_import(turn.db, acc)
        state = {
            "active": "已开启",
            "paused_auth": "需要在网页更新授权",
            "paused_volume": "邮件较多，已暂停",
        }.get(acc["state"], "待确认")
        local, _, host = acc["address"].rpartition("@")
        hint = f"（{local[:1]}***@{host}）" if host else ""
        line = f"邮箱 {i}{hint}　{state}"
        if last:
            line += "，" + (
                "上次检查未成功"
                if last.get("error_code")
                else f"上次新增 {last['added']} 项，更新 {last['updated']} 项，失败 {last['failed']} 项"
            )
        lines.append(line)
    return reply(
        f"已连接 {len(accounts)} 个邮箱。",
        details=lines,
        links=[MAIL],
        suggestions=["检查邮箱", "查看邮件识别偏好"],
    )


def check(turn, plan, confirmed):
    if confirmed:
        turn.begin()
    active = [
        r[0]
        for r in turn.db.execute(
            """SELECT account_id FROM mail_accounts
               WHERE user_id=? AND state='active' ORDER BY bound_at,account_id""",
            (turn.uid,),
        )
    ]
    choice = plan.get("index")
    if choice is not None:
        shown = turn.displayed("mailboxes")
        if not 1 <= choice <= len(shown):
            return reply("请先看看邮箱列表，按显示的编号选择。", "ask", suggestions=["查看邮箱状态"])
        if shown[choice - 1] not in active:
            return reply(
                "这个邮箱不在可检查的列表里。请重新查看状态。",
                "ask",
                suggestions=["查看邮箱状态"],
                links=[MAIL],
            )
        active = [shown[choice - 1]]
    if not active:
        return reply("没有可检查的邮箱，请在网页核对授权或暂停状态。", links=[MAIL])
    if not confirmed:
        target = f"列表里第 {choice} 个邮箱" if choice else f"{len(active)} 个已启用的邮箱"
        return turn.ask(
            f"现在检查{target}，按现有设置处理新邮件和仍可重试的邮件吗？", dict(plan, accounts=active)
        )
    if plan.get("accounts") != active:
        raise turn.error(409, "邮箱列表已变化，请重新确认。")
    for aid in active:
        account = turn.db.execute(
            "SELECT * FROM mail_accounts WHERE account_id=? AND user_id=?", (aid, turn.uid)
        ).fetchone()
        turn.track("mail", aid, baseline=last_check(account))
        turn.after_commit.append(lambda aid=aid: mail_sync.launch(turn.path, aid, turn.error))
    return reply("已请求检查邮箱，完成后会在这里告诉你结果。", "queued", links=[MAIL])


def last_check(account):
    # The IMAP worker writes the check's *start* time at completion. If it was
    # already running when the user asked, the timestamp can predate our job.
    return digest([account["last_check"], account["last_import"]])


def observe(db, uid, job):
    acc = db.execute(
        "SELECT * FROM mail_accounts WHERE user_id=? AND account_id=?", (uid, job["job_id"])
    ).fetchone()
    if not acc:
        return reply("邮箱连接已变化，本次不再等待。", "event", gesture="explain", links=[MAIL])
    if acc["state"] == "paused_auth":
        return reply("邮件检查暂停，请在网页更新邮箱授权。", "event", gesture="explain", links=[MAIL])
    if acc["state"] == "paused_volume":
        return reply("待处理邮件较多，请在邮箱页核对后继续。", "event", gesture="explain", links=[MAIL])
    if last_check(acc) == job["baseline"] or (
        not job["baseline"] and (acc["last_check"] or 0) < job["created"]
    ):
        return None
    result = mail_history.last_import(db, acc)
    if not result or result["error_code"]:
        return reply(
            "邮箱检查未成功，请检查连接状态。",
            "event",
            gesture="explain",
            links=[MAIL],
            suggestions=["查看邮箱状态"],
        )
    text = f"邮箱已检查，新增 {result['added']} 项，更新 {result['updated']} 项。"
    if result["failed"]:
        text += f"还有 {result['failed']} 项没能处理。"
    link = (
        dict(target="history", focus="mail", record=result["import_id"], label="查看这次导入")
        if result["listed"]
        else MAIL
    )
    return reply(
        text, "event", gesture="explain" if result["failed"] else "announce", links=[link], changed=["tasks"]
    )
