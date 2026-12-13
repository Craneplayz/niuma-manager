"""Personalization, actual app preferences and focus rounds."""

from copy import deepcopy
from datetime import datetime
import math
import re
import time

import account_avatar
import wechat_media
import push_reminders
import push_schedule
import source_schedule
import task_operations
from contracts import source_sync
from . import delivery, focus_alerts, mailbox

from .store import TZ, VALIDATORS, digest, encode, item, reply, version, workspace

AVAILABLE = dict(startTime="19:00", endTime="22:00", weekdays=[1, 2, 3, 4, 5])
NAMES = dict(
    morning="每日开场",
    evening="每日收尾",
    deadline="临期提醒",
    tips="主动建议",
    custom="自定义提醒",
    wechat="微信主动提醒",
    **{field: "微信 · " + delivery.CATEGORIES[key] for key, field in delivery.FIELDS.items()},
    morningAt="开场时间",
    quiet="每日免打扰",
    quietStart="免打扰开始",
    quietEnd="免打扰结束",
    snoozeUntil="临时免打扰结束",
    eveningAt="收尾时间",
    address="称呼",
    tone="说话方式",
    focusMinutes="默认专注分钟",
    stepMinutes="每步分钟",
    split="拆解习惯",
    notes="记住的偏好",
)
DEFAULT_FOCUS = dict(duration=1500, remaining=1500, running=False, endsAt=0, taskId="")
FOCUS_LINK = dict(target="focus", label="查看计时")
PUSH_LINK = dict(target="push", label="本机通知设置")


def brief(minutes):
    if minutes and minutes % 1440 == 0:
        return f"{minutes // 1440} 天"
    if minutes and minutes % 60 == 0:
        return f"{minutes // 60} 小时"
    return f"{minutes} 分钟"


def reminder_text(schedule):
    timed = "、".join(brief(m) for m in schedule["timedMinutes"])
    days = "、".join(f"提前 {n} 天" if n else "当天" for n in schedule["dateDays"])
    return [
        "有时刻的作业　" + ("提前 " + timed if timed else "不提醒"),
        "只有日期的作业　" + (days + " " + schedule["dateTime"] if days else "不提醒"),
    ]


def summary(turn):
    enabled = lambda flag: "开" if flag else "关"
    avail = workspace(turn.db, turn.uid, "availability", AVAILABLE)[0]
    schedule = source_schedule.view(turn.db, turn.uid)
    preference = workspace(turn.db, turn.uid, "preferences", {})[0]
    it = turn.prefs
    lines = [
        f"称呼　{it['address'] or '你'}　语气　{it['tone']}",
        f"专注 {it['focusMinutes']} 分钟，拆分时每步约 {it['stepMinutes']} 分钟",
        f"学习时段　{avail['startTime']}–{avail['endTime']}　周"
        + "、".join("日一二三四五六"[d] for d in avail["weekdays"]),
        f"开场 {it['morningAt']}（{enabled(it['morning'])}）　收尾 {it['eveningAt']}（{enabled(it['evening'])}）",
        f"临期提醒 {enabled(it['deadline'])}　主动建议 {enabled(it['tips'])}　自定义 {enabled(it['custom'])}　微信提醒 {enabled(it['wechat'])}",
        delivery.describe(it),
        f"完成后询问用时　{enabled(preference.get('askCompletionMinutes'))}",
        "定时同步　" + (f"每 {brief(schedule['interval_minutes'])}" if schedule["enabled"] else "关"),
    ]
    lines.append(f"每日免打扰 {enabled(it['quiet'])}　{it['quietStart']}–{it['quietEnd']}")
    if it["snoozeUntil"] > turn.now.timestamp():
        lines.append("临时免打扰至 " + datetime.fromtimestamp(it["snoozeUntil"], TZ).strftime("%m-%d %H:%M"))
    lines.extend(reminder_text(push_schedule.read(turn.db, turn.uid)))
    if it["split"]:
        lines.append("拆解偏好　" + it["split"])
    lines.extend(f"{i}. {note}" for i, note in enumerate(it["notes"], 1))
    return reply(
        "我会按这些习惯帮你。时间都按北京时间。",
        details=lines,
        links=[dict(target="memory", label="编辑记忆"), dict(target="butler", label="管家设置")],
    )


def store_prefs(turn, patch, *, restoring=False):
    values = dict(turn.prefs, **patch)
    if (
        not VALIDATORS["preferences"].is_valid(values)
        or not 1 <= values["focusMinutes"] <= 99
        or not 1 <= values["stepMinutes"] <= 240
        or len(values["address"]) > 24
        or len(values["split"]) > 200
        or any(
            not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", values[k])
            for k in ("morningAt", "eveningAt", "quietStart", "quietEnd")
        )
        or len(values["notes"]) > 20
        or any(not s.strip() or len(s) > 200 for s in values["notes"])
    ):
        raise turn.error(
            400, "请检查称呼、偏好和时间。专注限 1–99 分钟，步骤限 1–240 分钟，最多记 20 条偏好。"
        )
    if values["quiet"] and values["quietStart"] == values["quietEnd"]:
        raise turn.error(400, "免打扰的开始和结束时间不能相同。")
    if values["morningAt"] >= values["eveningAt"]:
        raise turn.error(400, "收尾时间应晚于开场。请按北京时间调整。")
    turn.begin()
    before = {k: v for k, v in turn.prefs.items() if values[k] != v}
    channel_tip = ""
    selected = set(delivery.FIELDS.values())
    forwarding = selected.intersection(before) if before else patch if set(patch) <= selected else ()
    if values["wechat"] and (
        "wechat" in before or set(patch) == {"wechat"} or any(values[field] for field in forwarding)
    ):
        from . import weixin

        state = weixin.status(turn.db, turn.uid)
        if state["status"] != "connected":
            channel_tip = (
                "微信尚未连通，先在网页提醒。"
                if state["enabled"]
                else "当前环境还没开启微信直聊，先在网页提醒。"
            )
    links = [dict(target="wechat", label="查看微信直聊")] if channel_tip else []
    if not before:
        return (
            reply("微信提醒已开启。" + channel_tip, links=links)
            if channel_tip
            else reply("已经是这个设置了。")
        )
    turn.prefs = values
    turn.db.execute("UPDATE butler_accounts SET preferences=? WHERE user_id=?", (encode(values), turn.uid))
    if "custom" in before and values["custom"]:
        from .events import resume_rules

        resume_rules(turn)
    delivery.prune(turn)
    for field in ("morning", "evening"):
        if field + "At" in before:
            turn.db.execute("DELETE FROM butler_outbox WHERE user_id=? AND purpose=?", (turn.uid, field))
    turn.inverse = dict(kind="prefs", old=before, expected={k: values[k] for k in before})

    def display(k, value):
        if k == "snoozeUntil":
            return (
                datetime.fromtimestamp(value, TZ).strftime("%m-%d %H:%M")
                if value > turn.now.timestamp()
                else "未开启"
            )
        if isinstance(value, bool):
            return "开" if value else "关"
        if isinstance(value, list):
            return str(len(value)) + " 条"
        return str(value) if value else "未设置"

    changes = [f"{NAMES[k]}　{display(k, v)} → {display(k, values[k])}" for k, v in before.items()]
    if restoring:
        return reply(
            "已恢复原来的设置。" + channel_tip, "done", details=changes, links=links, changed=["preferences"]
        )
    summary = "记好了。" if len(changes) > 1 else "已更新" + changes[0] + "。"
    if len(changes) > 1 and set(before) <= {"morning", "evening", "morningAt", "eveningAt"}:
        summaries = [
            NAMES[k] + (" " + values[k + "At"] if values[k] else "关闭")
            for k in ("morning", "evening")
            if k in before or k + "At" in before
        ]
        summary = "已更新" + "、".join(summaries) + "。"
    if selected.intersection(before):
        if len(changes) > 1:
            summary = delivery.describe(values)
        elif not values["wechat"]:
            summary += "微信主动提醒总开关仍关闭。"
    if values["quiet"] and any(k.startswith("quiet") for k in before):
        summary = f"每天 {values['quietStart']} 至 {values['quietEnd']} 免打扰。主动提醒只留在对话里。"
    if values["snoozeUntil"] > turn.now.timestamp() and "snoozeUntil" in before:
        summary = "临时免打扰至 " + display("snoozeUntil", values["snoozeUntil"]) + "，主动提醒只留在对话里。"
    return reply(
        summary + channel_tip,
        "done",
        links=links,
        details=changes if len(changes) > 1 else [],
        changed=["preferences"],
    )


def write(turn, name, value, default, *, expected=None):
    turn.begin()
    prior, rev = workspace(turn.db, turn.uid, name, default)
    if expected is not None and expected != rev:
        raise turn.error(409, "这项设置有新改动，我保留了新值。")
    if value == prior:
        return False
    turn.db.execute(
        """INSERT INTO workspace VALUES(?,?,?,?)
                       ON CONFLICT(user_id,name) DO UPDATE SET value=excluded.value,version=excluded.version""",
        (turn.uid, name, encode(value), rev + 1),
    )
    turn.inverse = dict(kind="workspace", name=name, old=prior, version=rev + 1)
    return True


def focus(turn, plan, linked):
    turn.begin()
    current, rev = workspace(turn.db, turn.uid, "focus", {})
    if plan.get("timerRevision", rev) != rev:
        raise turn.error(409, "计时已在另一处更改，这次没有动。请先查看当前专注计时。")
    old = dict(DEFAULT_FOCUS, **current)
    state = deepcopy(old)
    now_ms = int(time.time() * 1000)
    remaining = (
        min(old["duration"], max(0, math.ceil((old["endsAt"] - now_ms) / 1000)))
        if old["running"]
        else old["remaining"]
    )
    mode = plan.get("mode", "start")
    active = old["running"] and remaining > 0
    paused = not old["running"] and remaining > 0 and old["endsAt"] > 0
    if mode == "status":
        if active or paused:
            elapsed = max(0, old["duration"] - remaining)
            return reply(
                ("正在专注" if active else "专注已暂停")
                + f"，已计时 {elapsed // 60} 分 {elapsed % 60} 秒"
                + f"，还剩 {remaining // 60} 分 {remaining % 60} 秒。",
                links=[FOCUS_LINK],
            )
        return reply("现在没有进行中的专注。", suggestions=["开始专注"])
    if plan.get("endMessage"):
        blocked = focus_alerts.blocked(turn, plan, rev, remaining)
        if blocked:
            return blocked
    if mode == "notify":
        if not active and not paused:
            return reply("这轮专注已经结束，暂时没设提醒。", "ask")
        text, links = focus_alerts.add(turn, plan, rev)
        return reply(
            text,
            "done",
            changed=["rules"],
            gesture="remind",
            links=[FOCUS_LINK, *links],
            suggestions=["查看提醒规则"],
        )
    if mode == "start":
        if active or paused:
            return reply(
                "还有一轮专注没结束，先结束它再开始新的一轮吧。",
                "ask",
                suggestions=["结束专注", "查看专注计时"],
                links=[FOCUS_LINK],
            )
        duration = plan.get("minutes", turn.prefs["focusMinutes"]) * 60
        if not 1 <= duration <= 5999:
            raise turn.error(400, "专注时长请设在 1 到 99 分钟之间。")
        state = dict(
            duration=duration,
            remaining=duration,
            endsAt=now_ms + duration * 1000,
            running=True,
            taskId=linked["id"] if linked else "",
            settledSecondsByTask=old.get("settledSecondsByTask", {}),
        )
        text = (f"《{linked['title']}》" if linked else "") + f"已开始专注 {duration // 60} 分钟。"
    elif mode == "link" and linked and (active or paused):
        state.update(taskId=linked["id"], remaining=remaining)
        text = f"本轮专注已关联《{linked['title']}》。"
    elif mode == "pause" and active:
        state.update(remaining=remaining, running=False, endsAt=now_ms)
        text = f"已暂停，还剩 {remaining // 60} 分 {remaining % 60} 秒。"
    elif mode == "resume" and paused:
        state.update(running=True, endsAt=now_ms + remaining * 1000)
        text = "已继续专注。"
    elif mode == "end" and (active or paused):
        state.update(remaining=0, running=False, endsAt=now_ms, elapsedSeconds=old["duration"] - remaining)
        text = f"本轮已结束，专注了 {state['elapsedSeconds'] // 60} 分 {state['elapsedSeconds'] % 60} 秒。"
    else:
        return reply("当前计时状态不适合这个操作。", links=[FOCUS_LINK])
    task = next((t for t in turn.tasks if t["id"] == state["taskId"]), None)
    if state["taskId"] and (not task or task.get("recycleBin") or task.get("status") == "cancelled"):
        if mode in ("start", "link", "resume"):
            raise turn.error(409, "任务已经不可用，请重新选一项。")
        state["taskId"] = ""
        task = None
    task_operations.check_snapshot(turn.db, turn.uid, turn.expected, version(turn.db, turn.uid), turn.error)
    if write(turn, "focus", state, {}, expected=rev):
        import focus_history

        focus_history.record(turn.db, turn.uid, rev + 1, current, state, task)
        focus_alerts.focus_changed(turn.db, turn.uid, rev + 1, current, state, now_ms / 1000)
    # Elapsed time is real; reversing it must not manufacture study minutes.
    turn.inverse = None
    changed = ["focus"]
    links = [FOCUS_LINK]
    if plan.get("endMessage"):
        note, more = focus_alerts.add(turn, plan, rev + 1)
        text += note
        links.extend(more)
        changed.append("rules")
    return reply(
        text,
        "done",
        items=[item(task)] if task else [],
        links=links,
        details=["撤回只取消提醒，计时会继续。"] if plan.get("endMessage") else [],
        changed=changed,
        gesture="stretch" if mode == "end" else "timer",
        focusMinutes=state["duration"] // 60 if mode == "start" else None,
        suggestions=["暂停专注", "结束专注"]
        if state["running"]
        else ["继续专注"]
        if state["remaining"]
        else [],
    )


def record_minutes(turn, snapshot, task_id, minutes, expected):
    """Reuse the same feedback write for stand-alone and combined completions."""
    import completion_minutes

    if not completion_minutes.valid_minutes(minutes):
        raise turn.error(400, "请告诉我实际用了多少分钟。")
    prior, _ = workspace(turn.db, turn.uid, "feedback", [])
    completion_minutes._minutes(
        turn.db,
        turn.uid,
        task_id,
        snapshot,
        dict(actualMinutes=minutes, feedbackVersion=expected),
        turn.error,
    )
    current, _ = workspace(turn.db, turn.uid, "feedback", [])
    return dict(
        kind="minutes",
        task=task_id,
        old=[[i, r] for i, r in enumerate(prior) if r.get("taskId") == task_id],
        expected=digest([r for r in current if r.get("taskId") == task_id]),
    )


def restore_minutes(turn, inverse):
    """Undo just this task. Independent feedback belongs to its own receipt."""
    entries, rev = workspace(turn.db, turn.uid, "feedback", [])
    task_id = inverse["task"]
    saved = [r for r in entries if r.get("taskId") == task_id]
    if digest(saved) != inverse["expected"]:
        raise turn.error(409, "这项任务的实际用时后来改过了，原有记录和任务都保留。")
    restored = [r for r in entries if r.get("taskId") != task_id]
    for index, row in inverse["old"]:
        restored.insert(index, row)
    write(turn, "feedback", restored, [], expected=rev)


def feedback(turn, task, minutes):
    turn.begin()
    with task_operations.task_write(turn.db, turn.uid, turn.error, expected=turn.expected) as (snapshot, _):
        turn.inverse = record_minutes(
            turn, snapshot, task["id"], minutes, version(turn.db, turn.uid, "feedback")
        )
    return reply(
        f"已为《{task['title']}》记录 {minutes} 分钟。", "done", items=[item(task)], changed=["feedback"]
    )


def schedule_sync(turn, plan, confirmed):
    old = source_schedule.view(turn.db, turn.uid)
    if plan.get("revision", old["revision"]) != old["revision"]:
        raise turn.error(409, "定时同步设置已变化，请重新设置。")
    enabled = plan["enabled"]
    interval = plan.get("interval", old["interval_minutes"])
    if not 15 <= interval <= 10080:
        raise turn.error(400, "同步间隔最短 15 分钟，最长 7 天。")
    if enabled and not old["available"]:
        return reply(
            "当前环境还没启用定时同步，仍可以单次同步。",
            "error",
            links=[dict(target="teaching", label="教学网同步")],
        )
    if enabled and not confirmed:
        return turn.ask(
            f"每 {brief(interval)} 读取一次教学网，发送新增内容给识别服务，直到你关闭。要开启吗？",
            dict(plan, revision=old["revision"]),
        )
    turn.begin()
    body = dict(
        contract_version=source_sync.VERSION,
        revision=old["revision"],
        consent=enabled,
        enabled=enabled,
        interval_minutes=interval,
        sources=["teaching_web"],
    )
    result = source_schedule.save(turn.db, turn.uid, body, turn.error)
    turn.inverse = dict(
        kind="schedule", enabled=old["enabled"], interval=old["interval_minutes"], revision=result["revision"]
    )
    return reply(
        "已设为每 " + brief(interval) + " 同步教学网。" if enabled else "已关闭教学网定时同步。",
        "done",
        changed=["sources"],
    )


def avatar(turn, plan, confirmed):
    if not confirmed:
        current = account_avatar.read(turn.db, turn.uid)
        if plan.get("reset"):
            if not current:
                return reply("已经在用默认头像了。")
            question = "恢复默认头像吗？"
        else:
            from manual_materials import enabled

            if not enabled():
                return reply(
                    "这里还不能接收图片，请在账户页上传。",
                    "guide",
                    links=[dict(target="avatar", label="更换头像")],
                )
            files = turn.body.get("files", [])
            if not files:
                return turn.ask(
                    "把想用的图片发过来吧。支持 5 MB 内的 JPG 和 PNG。",
                    dict(op="request_avatar"),
                    suggestions=["取消"],
                    links=[dict(target="avatar", label="在网页裁切头像")],
                )
            if len(files) != 1:
                return reply("请只选一张头像图片。这些附件没有送去识别。", "ask")
            plan = dict(plan, ref=files[0])
            question = "把这张图片居中裁成正方形，设为牛马管理器头像吗？"
        return turn.ask(question, dict(plan, expected=digest(current)))
    value = None
    if not plan.get("reset"):
        try:
            data = wechat_media.account_asset_loader(turn.path, turn.uid)(
                plan["ref"], max_bytes=5 * 1024 * 1024, timeout_seconds=10
            )
        except (ValueError, OSError):
            raise turn.error(400, "文件已不可用或太大，请重新发送一张 5 MB 以内的图片。") from None
        value = account_avatar.from_upload(data, turn.error)
    turn.begin()
    before = account_avatar.read(turn.db, turn.uid)
    if digest(before) != plan["expected"]:
        raise turn.error(409, "头像已经改变，本次没有覆盖。")
    changed = account_avatar.save(turn.db, turn.uid, dict(avatar=value), turn.error)
    turn.inverse = dict(kind="avatar", old=before, expected=digest(changed))
    return reply(
        "已更新账号头像。" if value else "已恢复默认头像。",
        "done",
        changed=["profile"],
        links=[dict(target="account", label="查看账号")],
    )


def configure(turn, plan, confirmed=False):
    op = plan["op"]
    if op == "memory":
        return summary(turn)
    if op == "prefs":
        return store_prefs(turn, plan["patch"])
    if op == "schedule":
        return schedule_sync(turn, plan, confirmed)
    if op == "avatar":
        return avatar(turn, plan, confirmed)
    if op == "nickname":
        name = plan["name"]
        if not 1 <= len(name) <= 40:
            raise turn.error(400, "昵称需要 1 到 40 个字符。")
        turn.begin()
        prior = turn.db.execute("SELECT name FROM users WHERE id=?", (turn.uid,)).fetchone()[0]
        turn.db.execute("UPDATE users SET name=? WHERE id=?", (name, turn.uid))
        turn.inverse = dict(kind="nickname", old=prior, expected=name)
        return reply(f"账号昵称从“{prior}”改成了“{name}”。", "done", changed=["profile"])
    if op == "mail_profile":
        return mailbox.profile(turn, plan)
    if op == "push":
        turn.begin()
        old = push_schedule.read(turn.db, turn.uid)
        if not plan.get("patch"):
            return reply("这是账号的作业提醒时间。", details=reminder_text(old), links=[PUSH_LINK])
        data = dict(old, **plan["patch"])
        saved = push_schedule.save(turn.db, turn.uid, data, turn.error)
        if saved != old:
            turn.db.execute("DELETE FROM butler_outbox WHERE user_id=? AND purpose='deadline'", (turn.uid,))
            turn.inverse = dict(kind="push", old=old, version=saved["version"])
        push_reminders.WAKE.set()
        devices = turn.db.execute(
            "SELECT 1 FROM push_devices WHERE user_id=? AND (expires IS NULL OR expires>?)",
            (turn.uid, time.time()),
        ).fetchone()
        text = (
            "作业提醒时间已保存。" if saved["timedMinutes"] or saved["dateDays"] else "已关闭作业截止提醒。"
        )
        if not devices and (saved["timedMinutes"] or saved["dateDays"]):
            text += "系统通知还需要你在本机允许。"
        return reply(text, "done", details=reminder_text(saved), links=[PUSH_LINK], changed=["pushSchedule"])
    if op == "availability":
        import planning

        turn.begin()
        old, rev = workspace(turn.db, turn.uid, "availability", AVAILABLE)
        value = planning.validate_availability(dict(old, **plan["patch"]), turn.error)
        write(turn, "availability", value, AVAILABLE, expected=rev)
        days = "、".join("日一二三四五六"[d] for d in value["weekdays"])
        return reply(
            f"学习时间设在周{days} {value['startTime']}–{value['endTime']}。",
            "done",
            changed=["availability"],
        )
    if op == "completion":
        write(
            turn, "preferences", dict(askCompletionMinutes=plan["enabled"]), dict(askCompletionMinutes=False)
        )
        return reply(
            "完成后我会问你用了多久。" if plan["enabled"] else "以后完成任务就不再询问用时了。",
            "done",
            changed=["preferences"],
        )
    raise turn.error(400, "请指定要改的设置。")


def undo(turn, inverse):
    turn.begin()
    kind = inverse["kind"]
    changed = "preferences"
    if kind == "prefs":
        if not all(turn.prefs[k] == v for k, v in inverse["expected"].items()):
            raise turn.error(409, "偏好已有新改动，请在记忆里核对。")
        return store_prefs(turn, inverse["old"], restoring=True)
    elif kind == "minutes":
        restore_minutes(turn, inverse)
        return reply("已撤回这项任务的用时记录。", "done", changed=["feedback"])
    elif kind == "workspace":
        changed = inverse["name"]
        write(turn, changed, inverse["old"], {}, expected=inverse["version"])
    elif kind == "schedule":
        schedule_sync(turn, inverse, True)
        changed = "sources"
    elif kind == "mail_profile":
        mailbox.profile(turn, inverse)
        changed = "sources"
    elif kind == "mail_sender":
        mailbox.restore_sender(turn, inverse)
        changed = "sources"
    elif kind == "avatar":
        if digest(account_avatar.read(turn.db, turn.uid)) != inverse["expected"]:
            raise turn.error(409, "头像已经改过了。")
        account_avatar.save(turn.db, turn.uid, dict(avatar=inverse["old"]), turn.error)
        changed = "profile"
    elif kind == "nickname":
        if not turn.db.execute(
            "UPDATE users SET name=? WHERE id=? AND name=?", (inverse["old"], turn.uid, inverse["expected"])
        ).rowcount:
            raise turn.error(409, "昵称已经改过了。")
        changed = "profile"
    elif kind == "push":
        if push_schedule.read(turn.db, turn.uid)["version"] != inverse["version"]:
            raise turn.error(409, "提醒时间已变化。")
        push_schedule.save(turn.db, turn.uid, dict(inverse["old"], version=inverse["version"]), turn.error)
        push_reminders.WAKE.set()
        changed = "pushSchedule"
    else:
        raise turn.error(409, "这次操作不能撤回。")
    turn.inverse = None
    return reply(
        "已恢复原来的设置。" if changed != "feedback" else "已撤回这次用时记录。", "done", changed=[changed]
    )
