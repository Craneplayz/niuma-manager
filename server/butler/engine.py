"""One conversation, one authenticated user, one idempotent business commit per turn."""

import json
import re
import time

import wechat_media

from . import (
    actions,
    alarm_edits,
    catalog,
    classes,
    dates,
    events,
    focus_alerts,
    intent,
    language,
    learning,
    lessons,
    preferences,
    recall,
    selection,
    sources,
    statements,
)
from .store import (
    Turn,
    CAN_UNDO,
    VALIDATORS,
    account_lock,
    digest,
    encode,
    item,
    prune,
    read_state,
    reply,
    save_message,
    token,
    version,
)

TASK_OPS = set(selection.ACTIONS) | {
    "create",
    "create_batch",
    "duplicates",
    "more",
    "list",
    "list_all",
    "apply_proposal",
    "apply_notice",
}
SOURCE_OPS = {
    "file",
    "import",
    "sync",
    "stop_sync",
    "history",
    "sync_status",
    "retry",
    "mail",
    "mail_status",
    "mail_ignored",
    "public",
    "public_list",
}
PREF_OPS = {
    "prefs",
    "avatar",
    "nickname",
    "availability",
    "schedule",
    "mail_profile",
    "push",
    "completion",
    "memory",
}
PENDING_INPUT = {
    "class_preview",
    "choose_lesson",
    "lesson_day",
    "choose",
    "notice_target",
    "duplicate_choice",
    "split_reply",
    "supply_date",
    "supply_time",
    "reminder_time",
    "nudge_time",
    "request_title",
    "request_import",
    "request_avatar",
}


def validate(body, kind, error):
    if not VALIDATORS[kind].is_valid(body):
        raise error(400, "管家请求格式有误，请刷新后再试。")
    if kind == "turn" and not (
        body["text"].strip() or body.get("files") or body.get("timetable") or body.get("undo")
    ):
        raise error(400, "请输入消息或选择文件。")


def time_change(turn, row, scope):
    """Only the immediately preceding, unmixed change can be '刚才那次改时间'."""
    if not row or not 0 <= time.time() - row["created"] < 600:
        return False
    change = json.loads(row["inverse"])
    if scope not in ("time", change["kind"]):
        return False
    if change["kind"] == "tasks":
        return (
            change.keys() == {"kind", "changes"}
            and bool(change["changes"])
            and all(item.get("fields") == ["due"] for item in change["changes"])
            and json.loads(row["payload"]).get("gesture") == "calendar"
        )
    if change["kind"] != "rule" or change.keys() != {"kind", "remove", "restore"}:
        return False
    prior = json.loads(change["restore"]["spec"])
    current = turn.db.execute(
        "SELECT spec FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, change["remove"])
    ).fetchone()
    return bool(current and prior["event"] == "clock" and json.loads(current["spec"])["event"] == "clock")


def undo(turn, message_id=None, *, time_scope=None):
    turn.begin()
    query = f"SELECT m.* FROM butler_messages m WHERE m.user_id=? AND {CAN_UNDO}"
    args = [turn.uid]
    if message_id is not None:
        query += " AND id=?"
        args.append(message_id)
    if time_scope:
        query += " AND m.id=(SELECT max(id) FROM butler_messages WHERE user_id=?)"
        args.append(turn.uid)
    row = turn.db.execute(query + " ORDER BY id DESC LIMIT 1", args).fetchone()
    if time_scope and not time_change(turn, row, time_scope):
        return reply("上一条回执里没有能单独撤回的改时操作。请找到对应回执，核对后再点“撤回”。", "ask")
    if not row:
        return reply("暂时没有可撤回的改动。")
    change = json.loads(row["inverse"])
    if change["kind"] == "tasks":
        answer = actions.undo(turn, change)
        if time_scope and len(change["changes"]) == 1:
            due = change["changes"][0]["previous"].get("due")
            answer["text"] += "截止时间已恢复到 " + actions.stamp(due) + "。" if due else "已恢复为未设日期。"
    elif change["kind"] == "timetable":
        answer = classes.apply(turn, change, undo=True)
    elif change["kind"] == "rule":
        answer = events.undo(turn, change)
    elif change["kind"] == "duplicates":
        answer = actions.duplicates(turn, change, True)
    else:
        answer = preferences.undo(turn, change)
    turn.inverse = None
    turn.db.execute("UPDATE butler_messages SET inverse=NULL WHERE user_id=? AND id=?", (turn.uid, row["id"]))
    return dict(answer, gesture="undo")


def clear(turn):
    turn.begin()
    turn.context = {}
    for table in ("butler_messages", "butler_outbox", "butler_jobs"):
        turn.db.execute(f"DELETE FROM {table} WHERE user_id=?", (turn.uid,))
    return reply("对话和撤回记录已清空，偏好与提醒规则还在。", "done")


def run(turn, plan, *, confirmed=False):
    op = plan["op"]
    if op == "unclear":
        return reply(plan["message"], "ask")
    if op == "wechat_status":
        from .weixin import report

        return report(turn, plan.get("topic"))
    if op == "recall":
        return recall.summary(turn, plan)
    if op == "timetable":
        return classes.manage(turn, plan)
    if op == "lesson_day":
        return turn.ask(plan["prompt"], plan, suggestions=["明天", "每次早八", "取消"])
    if op == "choose_lesson":
        return lessons.choose(turn, plan)
    if op == "free":
        from . import study

        return study.free(turn, plan)
    if op == "agenda":
        from . import agenda

        return agenda.summary(turn, plan)
    if op == "review":
        return learning.summary(turn, plan)
    if op == "memory" and plan.get("audit"):
        summary = preferences.summary(turn)
        summary["text"] = "我没有完整的操作人记录。这是当前设置。"
        return summary
    if op == "material_help":
        import manual_materials

        if not manual_materials.enabled():
            return reply("这个环境暂时不收附件。你可以先发“识别”加原文。", "guide")
        return reply(
            "可以发 JPG、PNG、PDF 或 DOCX，最多 10 份，每份 20 MB。教务 XLS 课表请单独发，最大 512 KB。",
            "guide",
            links=[dict(target="history", label="查看识别结果")],
        )
    if op == "help":
        return catalog.help_message()
    if op == "guide":
        answer = catalog.guide(plan["text"])
        if answer.get("links") and answer["links"][0]["target"] == "calendar":
            day, _, _ = dates.extract(plan["text"], turn.now)
            if day:
                answer["links"][0]["date"] = day
        return answer
    if op == "undo":
        return undo(turn, turn.body.get("undo"), time_scope=plan.get("timeScope"))
    if op in ("request_title", "request_import"):
        prompt = (
            "任务叫什么，什么时候截止？"
            if op == "request_title"
            else "把要识别的原文贴过来，或发截图和文件。"
        )
        return turn.ask(prompt, plan, suggestions=["取消"])
    if (
        plan.get("tentative")
        and not confirmed
        and op != "mail"
        and (op not in TASK_OPS or op in ("focus", "link_focus", "feedback", "block", "decompose", "plan"))
    ):
        if op == "mail_profile":
            from mail_profile import get

            plan = dict(plan, expected=digest(get(turn.db, turn.uid)))
        if op in ("focus", "link_focus", "feedback", "block", "decompose", "plan"):
            plan = dict(plan, version=turn.snapshot["version"])
        return turn.ask("我理解的是“" + plan["description"] + "”，这样做吗？", plan)
    if op == "clear":
        return clear(turn)
    if op in ("watch", "unwatch", "rules"):
        return events.manage(turn, plan)
    if op in TASK_OPS:
        return actions.run(turn, plan, confirmed=confirmed)
    if op in SOURCE_OPS:
        return sources.run(turn, plan, confirmed=confirmed)
    if op in PREF_OPS:
        return preferences.configure(turn, plan, confirmed=confirmed)
    return reply("我还不确定你想做什么，可以给我任务名、日期或设置项吗？", "ask")


def disambiguate(turn, plan, answer):
    op = plan["op"]
    if re.search(
        "查看|查查|查询|看看|多少|什么时候|怎么|如何|是否|打开|进度|几号|资料|详情|告诉我|先看|我想看|列出|为什么|删除|改期|修改|换成|改成|提交|改到|标为|别选|不要|不对|不是要|刚才|[?？吗呢么]|有没有",
        answer,
    ) or re.search("[?？]$", turn.text):
        return None
    if op == "duplicate_choice":
        if answer in ("不是重复", "分开", "两件事", "不同", "不是同一件事"):
            i, action = 0, "different"
        elif re.fullmatch(r"(?:合并)?(?:保留|留下|选)?第?[一二12][个项条]?", answer):
            i, action = (1 if re.search("二|2", answer) else 0), "merge"
        else:
            return None
        return run(
            turn, dict(op="duplicates", keeper=plan["ids"][i], other=plan["ids"][1 - i], action=action)
        )
    scope = re.sub(
        "^(?:要|选择|我说的是|我指的是|就是|选|保留|那就|是|帮我选|我要|就)|(?:那门课的|那门课|那门|的那一份|这份|那份|那个|那项|这个|这一项|那一项|吧|的)$",
        "",
        answer,
    )
    if re.fullmatch(dates.NUMBER, scope):
        scope = "第" + scope + "项"
    if not scope:
        return None
    chosen, meta, error = selection.select(turn, dict(op="list_all", scope=scope), subset=plan["ids"])
    if error or not chosen:
        return None
    if op == "notice_target" and len(chosen) == 1:
        return run(turn, dict(op="notice", ids=[plan["notice"]], target=chosen[0]["id"]))
    if op == "choose":
        action = plan["action"]
        if len(chosen) > 1 and (action["op"] in actions.ONE or not meta["broad"]):
            return actions.choose(turn, action, chosen)
        return run(turn, dict(action, ids=[t["id"] for t in chosen]))
    return None


def follow_up(turn, pending, answer):
    plan = pending["plan"]
    op = plan["op"]
    yes = intent.YES.fullmatch(answer)
    adjust = None
    if not yes and op not in PENDING_INPUT:
        if op == "watch" and "lessonVersion" in plan:
            adjust = alarm_edits.proposed_change(answer)
        if not adjust:
            return None
    if pending["expires"] < time.time() or pending["generation"] != turn.generation:
        return reply("上次的问题已经过期，麻烦重新说一次。", "ask")
    if "version" in plan and plan["version"] != version(turn.db, turn.uid) and op not in ("prefs", "push"):
        return reply(
            "清单已经变化，这次没有修改。请重新选择要处理的内容。", "error", suggestions=["查看任务清单"]
        )
    if op in ("choose", "request_title", "notice_target", "duplicate_choice") and statements.protect(
        turn, None
    ):
        return None
    if adjust:
        return alarm_edits.revise_lesson(turn, plan, adjust)
    if op == "class_preview":
        return classes.correct(turn, plan, answer, yes)
    if op == "lesson_day":
        if yes:
            turn.context["pending"] = pending
            return reply(plan["prompt"], "ask", suggestions=["明天", "每次早八", "取消"])
        selected = lessons.supply_day(turn, plan, answer)
        return interpreted(turn, selected) if selected else None
    if op == "choose_lesson":
        if yes:
            return lessons.choose(turn, plan)
        selected = lessons.choose_answer(turn, plan, answer)
        return interpreted(turn, selected) if selected else None
    if op == "request_avatar":
        return None
    if op == "nudge_time":
        from . import nudges

        if re.fullmatch(rf"(?:{nudges.WHEN}|{dates.SPAN})", answer):
            action = dict(plan["action"], when=answer)
            if re.search("[?？]", turn.text):
                action["tentative"] = True
            return run(turn, action)
        return None
    if op == "reminder_time":
        proposed = plan["action"]
        if yes:
            return run(turn, proposed, confirmed=True)
        match = re.fullmatch(r"(?:改成|改到|就|选|换成)?" + dates.CLOCK + r"(?:吧|就好)?", answer)
        if not match:
            return None
        period = match[1] or ("" if match[3] and match[2].startswith("0") else proposed.get("period", ""))
        clock = dates.parse_clock(match, period)
        proposed = dict(proposed, period=period)
        if "proposedClock" in proposed:
            action = dict(proposed, proposedClock=dict(proposed["proposedClock"], time=clock))
        else:
            text = proposed["text"].rsplit(" ", 1)[0] + " " + clock
            action = dict(proposed, text=text)
        if re.search("[?？]", turn.text):
            return turn.ask(
                f"改成 {clock} 提醒你吗？",
                dict(op="reminder_time", action=action),
                details=[
                    events.proposed_label(action["proposedClock"], proposed["label"])
                    if "proposedClock" in action
                    else proposed.get("label") or proposed["text"]
                ],
            )
        return run(turn, action, confirmed=True)
    if op in ("supply_time", "supply_date"):
        if re.search(r"[?？]\s*$", turn.text):
            turn.context["pending"] = pending
            return reply("我先不改。请直接回复确定的时间或“取消”。", "ask")
        proposed = dict(plan["action"])
        if op == "supply_time":
            period = proposed.pop("period", "")
            if (
                answer in ("只留日期", "不用具体时间", "只记日期")
                and proposed.get("date")
                and not proposed.get("lead", 0) % 1440
            ):
                return run(turn, dict(proposed, time=None, dateOnly=True))
            match = re.fullmatch(
                r"(?:就|定在|改成|改到|按)?" + dates.CLOCK + r"(?:吧|截止|交|钟|就好)?", answer
            )
            if match:
                return run(turn, dict(proposed, time=dates.parse_clock(match, period)))
        else:
            day, clock, rest, period = dates.due_parts(answer, turn.now)
            if day and not rest:
                proposed["date"] = day
                if clock:
                    proposed.pop("period", None)
                    proposed["time"] = clock
                elif period:
                    proposed["period"] = period
                return run(turn, proposed)
        return None
    if op in ("choose", "duplicate_choice", "notice_target"):
        return disambiguate(turn, plan, answer)
    if op == "split_reply":
        if re.search("查看|查询|打开|删除|改期|新建|撤回|关闭|开启|专注|同步", answer):
            return None
        conversation = plan["conversation"] + [dict(role="user", content=turn.text)]
        return run(turn, dict(op="decompose", ids=plan["ids"], conversation=conversation))
    if op in ("request_import", "request_title"):
        if (
            yes
            or re.match(
                "查看|看看|给我看|打开|查询|取消|撤回|删除|新建|同步|设置|开始专注|结束专注|关闭|开启|重试|别|换个|怎么|不想|不要|不用",
                answer,
            )
            or re.search(r"有哪些|什么|[吗么呢？?]$", turn.text)
        ):
            return None
        if not answer:
            return None
        if op == "request_import":
            return run(turn, dict(op="import", text=turn.text))
        return run(turn, intent.create("新建任务 " + turn.text, turn.now))
    if yes:
        return run(turn, plan, confirmed=True)
    return None


def interpreted(turn, plan):
    if intent.needs_confirmation(turn.text, plan):
        plan = dict(plan, tentative=True, description=plan.get("description") or turn.text)
    return run(turn, plan)


def respond_to(turn, pending):
    """Resolve only the assistant's saved facts. Never reparse text from a quoted message."""
    previous = turn.context
    turn.context = {}
    mid = turn.body["replyTo"]
    stored = turn.db.execute(
        "SELECT payload,inverse FROM butler_messages WHERE user_id=? AND id=?", (turn.uid, mid)
    ).fetchone()
    message = json.loads(stored[0]) if stored else {}
    if message.get("role") != "assistant":
        return reply("我没找到引用的管家消息。请重新查询或说一下任务名。", "ask")
    turn.reply_to = mid
    answer = dates.norm(turn.text).strip(intent.TRIM)
    if intent.NO.fullmatch(answer) or intent.declines_action(turn.text):
        return reply("好，这次不改。")
    if request := intent.undo_request(turn.text):
        if request["op"] == "undo":
            return undo(turn, mid, time_scope=request.get("timeScope"))
        return run(turn, request)
    if message["kind"] == "ask":
        if pending and pending.get("messageId") == mid and not re.search("[?？]", turn.text):
            turn.context = previous
            result = follow_up(turn, pending, answer)
            if result:
                return result
            turn.context["pending"] = pending
            return reply("请回复这条问题的具体选项，或说“取消”。", "ask")
        return reply("这条提问已不能确认。请重新告诉我要办什么。", "ask")
    if sources.retry_request(turn.text) and (key := sources.retry_target(message)):
        return run(turn, dict(op="retry", source="teaching", job=key))
    cards = message.get("items", [])
    if not cards and message.get("reminderTime") and message.get("gesture") == "remind":
        inverse = json.loads(stored["inverse"] or "{}")
        key = inverse.get("remove") if inverse.get("kind") == "rule" else None
        if (
            not key
            or not turn.db.execute(
                "SELECT 1 FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, key)
            ).fetchone()
        ):
            return reply("引用的提醒已经变化或到点，请重新查看提醒规则。", "ask")
        plan = statements.protect(turn, alarm_edits.request(turn, answer, reference=key))
        if plan and plan["op"] in ("unwatch", "watch", "unclear"):
            return interpreted(turn, plan)
        return reply("引用的提醒没有改动。可以说“改到七点半”或“取消这条提醒”。", "ask")
    if not cards or intent.YES.fullmatch(answer):
        return reply("请直接告诉我要处理哪项任务、怎么处理。这次没有做改动。", "ask")
    by_id = {task["id"]: task for task in turn.tasks}
    rows = []
    for card in cards:
        task = by_id.get(card["id"])
        if not task or any(card.get(k) != v for k, v in item(task).items()):
            return reply(
                "引用的任务已变化，请先核对最新清单。这次没有修改。", "ask", suggestions=["查看任务清单"]
            )
        rows.append(task)
    turn.remember(rows)
    plan = statements.protect(turn, intent.parse(turn))
    if plan and plan["op"] == "unclear":
        return run(turn, plan)
    if (
        not plan
        or plan["op"] not in selection.ACTIONS
        and plan["op"] not in ("list", "list_all")
        or plan.get("ids")
        or plan["op"] == "focus"
        and plan.get("mode") != "start"
    ):
        return reply("我只会处理引用里的任务。可以说“把它勾掉”或“第二项往后推一天”。", "ask")
    if not plan.get("scope") and plan["op"] in selection.ACTIONS:
        plan = dict(plan, scope="它")
    return interpreted(turn, dict(plan, within=[t["id"] for t in rows]))


def process(turn):
    if not (
        turn.body.get("replyTo")
        or turn.body.get("files")
        or turn.body.get("undo")
        or turn.body.get("update")
        or turn.body.get("timetable")
    ):
        page = re.fullmatch(r"(?:查看)?(?:完整)?明细(?:第)?([0-9]{1,3})(?:页)?", dates.norm(turn.text))
        if page:
            from .weixin import more_details

            return more_details(turn, int(page[1]))
    turn.context.pop("detailSource", None)
    pending = turn.context.pop("pending", None)
    if turn.body.get("update"):
        update = turn.body["update"]
        if "preferences" in update:
            return preferences.store_prefs(turn, update["preferences"])
        if "removeRule" in update:
            return events.manage(turn, dict(op="unwatch", id=update["removeRule"]))
        return clear(turn)
    if turn.body.get("undo"):
        return undo(turn, turn.body["undo"])
    if catalog.PRIVATE.search(turn.text):
        return catalog.guide(turn.text, private=True)
    if turn.body.get("replyTo"):
        return respond_to(turn, pending)
    if turn.body.get("timetable"):
        if intent.declines_action(turn.text) or intent.NO.fullmatch(dates.norm(turn.text)):
            return reply("好，课表没有导入。")
        return classes.upload(turn)
    if turn.body.get("files"):
        if intent.declines_action(turn.text) or intent.NO.fullmatch(dates.norm(turn.text)):
            return reply("好，这些附件没有送去识别。")
        expects_photo = (
            pending
            and pending["plan"]["op"] == "request_avatar"
            and pending["expires"] >= time.time()
            and pending["generation"] == turn.generation
        )
        if (expects_photo and not turn.text) or intent.avatar_command(dates.norm(turn.text)):
            return run(turn, dict(op="avatar"))
        if pending and pending["plan"]["op"] == "request_avatar" and not turn.text:
            return reply("更换头像的请求已过期，请重新发起。这张图片没有送去识别。", "ask")
        return run(turn, dict(op="file"))
    answer = dates.norm(turn.text).strip(intent.TRIM)
    if re.search("[?？]\\s*$", turn.text) and intent.YES.fullmatch(answer):
        if pending:
            turn.context["pending"] = pending
        return reply(
            "我先不执行。要继续，请回复“确认”或“取消”。" if pending else "当前没有等待确认的操作。", "ask"
        )
    if pending and intent.declines_action(turn.text) and not re.match(intent.IMPORT, turn.text, re.S):
        return reply("这次没有做改动。")
    if intent.NO.fullmatch(answer):
        return reply("好，这次不改。")
    if pending and (request := intent.undo_request(turn.text)):
        return run(turn, request)
    if pending:
        follow = follow_up(turn, pending, answer)
        if follow:
            return follow
    if intent.YES.fullmatch(answer):
        if pending and pending["plan"]["op"] in PENDING_INPUT:
            turn.context["pending"] = pending
            return reply("还需要你告诉我具体选项或内容，暂时没有修改。", "ask")
        return reply("当前没有等待确认的操作。")
    plan = statements.protect(turn, intent.parse(turn))
    if not plan:
        plan = statements.protect(turn, language.interpret(turn))
    if not plan:
        return reply(
            "我没听准。可以给我一个任务名，或把想改的设置和新值一起发来。",
            "ask",
            suggestions=["查看今天的任务", "你能做什么", "查看提醒规则"],
        )
    event = turn.context.get("fromEvent")
    if event and plan["op"] in selection.ACTIONS:
        focus_reply = (
            event["focus"] and plan["op"] == "focus" and plan.get("mode") == "start" and not plan.get("scope")
        )
        reference = re.search(
            "|".join((selection.SINGLE, selection.GROUP, selection.ORDINAL)), plan.get("scope", "")
        )
        if focus_reply or reference:
            age = turn.now.timestamp() - event["at"]
            if event["version"] != turn.snapshot["version"] or age > 1800:
                turn.remember([])
                return reply(
                    "这条提醒已有变化或过了半小时，先核对一下当前任务吧。",
                    "ask",
                    suggestions=["看看近期任务", "今天要做什么"],
                )
            if focus_reply:
                plan = dict(plan, scope="这项任务")
            turn.context.pop("fromEvent", None)
    return interpreted(turn, plan)


def display(body):
    if body.get("undo"):
        return "撤回这次改动"
    if body.get("update"):
        return "更新管家偏好" if "preferences" in body["update"] else "取消一条提醒"
    if catalog.PRIVATE.search(body.get("text", "")):
        return "账号安全操作（内容不记录）"
    text = body["text"].strip()
    if body.get("timetable"):
        return (text + "\n" if text else "") + "已发送一份 XLS 课表"
    if body.get("files"):
        text = (text + "\n" if text else "") + f"已发送 {len(body['files'])} 个附件"
    return text


def execute(db, uid, body, error, *, channel="web", guard=None, now=None, kind="turn"):
    validate(body, kind, error)
    if body["owner"] != uid:
        raise error(409, "账号已经切换，请刷新后再试。")
    with account_lock(uid):
        if guard:
            guard(db)
        key = body["turnId"]
        fingerprint = digest([channel, {k: v for k, v in body.items() if k != "revision"}])
        prior = db.execute(
            "SELECT fingerprint FROM butler_receipts WHERE user_id=? AND turn_id=?", (uid, key)
        ).fetchone()
        if prior:
            if prior[0] != fingerprint:
                raise error(409, "这条消息的内容发生了变化。请重新发送。")
            return read_state(db, uid)
        turn = Turn(db, uid, body, error, channel=channel, guard=guard, now=now)
        if turn.revision != body["revision"]:
            raise error(409, "另一端有新对话，请先看最新消息再发送。")
        db.commit()  # Release the initialization lock before model admission.
        try:
            answer = process(turn)
        except (error, wechat_media.MediaError) as exc:
            db.rollback()
            if exc.status in (401, 403):
                raise
            turn.after_commit.clear()
            turn.inverse = None
            turn.context.pop("pending", None)
            reason = exc.message if exc.status < 500 else "这次服务暂时没有返回可用结果，稍后可以重试。"
            answer = reply(reason, "error")
        except (ValueError, OverflowError):
            db.rollback()
            turn.after_commit.clear()
            turn.inverse = None
            turn.context.pop("pending", None)
            answer = reply("日期、时间或数值没有看懂。请核对一下，暂时没有修改。", "ask")
        turn.begin()
        if (
            answer["kind"] == "done"
            and "rules" in answer.get("changed", [])
            and len(turn.reminder_times) == 1
        ):
            answer["reminderTime"] = next(iter(turn.reminder_times))
            if "tasks" not in answer["changed"]:
                answer.setdefault("gesture", "remind")
        if answer.get("kind") == "done" and turn.prefs["tone"] == "温柔":
            answer["text"] = "好啦，" + answer["text"]
        if turn.prefs["tone"] == "简短" and answer["kind"] == "answer" and answer.get("items"):
            answer.pop("suggestions", None)
        if (
            turn.prefs["address"]
            and answer["kind"] in ("answer", "done")
            and not turn.context.get("detailSource")
        ):
            answer["text"] = turn.prefs["address"] + "，" + answer["text"]
        fresh = token()
        db.execute("INSERT INTO butler_receipts VALUES(?,?,?,?)", (uid, key, fingerprint, time.time()))
        if not (
            body.get("update", {}).get("clear")
            or answer["text"].endswith("对话和撤回记录已清空，偏好与提醒规则还在。")
        ):
            save_message(db, uid, channel, reply(display(body), "text", replyTo=turn.reply_to), role="user")
        mid = save_message(db, uid, channel, answer, inverse=turn.inverse, send=channel == "wechat")
        focus_alerts.track_reply(turn, mid, answer)
        if lesson := turn.displayed("lesson"):
            lesson.setdefault("messageId", mid)
        if answer["kind"] == "ask" and turn.context.get("pending"):
            turn.context["pending"]["messageId"] = mid
        db.execute(
            "UPDATE butler_accounts SET context=?,revision=?,seen=CASE WHEN ? THEN ? ELSE seen END WHERE user_id=?",
            (encode(turn.context), fresh, channel == "web", mid, uid),
        )
        prune(db, uid)
        state = read_state(db, uid)
        db.commit()
        for dispatch in turn.after_commit:
            dispatch()
        return state
