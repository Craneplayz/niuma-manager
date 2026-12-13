"""One-off reminders belong to a round, not to its original wall-clock deadline."""

import json
import re

from . import dates, selection
from .store import encode, reminders_allowed, reply, token, workspace

CALL = re.compile(r"(?:提醒一下我|提醒我|通知我|喊我|叫我|告诉我)(?:一下)?")
END = r"(?:结束|到时|到点|计时完|计时到|时间到|专注完)(?:[之以]?后|时(?:候)?|的时候|了)?"
LEAD = rf"(?:结束前|还?剩(?:下)?)(?P<duration>{dates.SPAN})(?:的?时候|时)?"
SHORT = r"(?:本轮|这次|这轮|这一次|这一轮)"
TIMER = r"(?:专注|计时器?|番茄钟)"
SINGLE = rf"(?:等到?|在)?(?:{SHORT}(?:的)?{TIMER}?|{TIMER})"
START = r"开始|来一轮|来一次|来个|启动|开一个|开个|开一轮|开启"
UNSURE = "本轮专注要在什么时候提醒你做什么？可以说“开始专注25分钟，结束时提醒我交卷”。"


def setting(lead):
    return f"还剩 {lead} 分钟时" if lead else "结束时"


def recurring(head):
    """Require a positive focus trigger; a task or reminder body can itself mention focus."""
    return bool(
        re.fullmatch(
            rf"(?:以后|今后|每次|每轮|每一轮|每当|当|在|一旦|只要|我|一|,)*"
            rf"(?:{TIMER}(?:计时)?(?:一)?(?:{END}|完成)|(?:完成|结束)(?:一轮|每轮)?{TIMER})(?:时|后|了|就|都|给我|一声|在微信上?|用微信|请|,)*",
            head,
        )
    )


def request(turn, original, parse_start):
    if not (call := CALL.search(original)):
        return None
    head = dates.norm(original[: call.start()]).strip(",")
    if not re.search(TIMER + "|" + SHORT, head) or not re.search(END + r"|结束前|还?剩", head):
        return None
    if re.search("每次|每当|每轮|每一轮|每天|(?<!结束)以后|今后", head):
        if re.search(START, head):
            return dict(op="unclear", message="要开始这一轮专注，还是设置每轮结束的提醒？暂时没做改动。")
        return None
    if re.search("别|不|没|暂缓|取消|关闭", head):
        return None
    content = re.sub(
        r"(?:好吗|行吗|可以吗|可不可以|行不行|吗|么)$", "", original[call.end() :].strip(" ,，。!！?？")
    )
    if (
        CALL.search(content)
        or re.search(
            r"如果|假如|假设|只是|比如|例如|要是|或许|可能|是不是|是否|考虑|快结束|快到|下次|下一次|下一轮|计划|改到|之后再|提前|之前|说过|上次|已经|刚才|有没有",
            head,
        )
        or re.search(r"[,，](?:顺便|并且|再|然后|帮我|另外|还要|同时|并把|把|将)", content)
    ):
        return dict(op="unclear", message=UNSURE)
    head = re.sub(r"(?:用微信|在微信上?|通过微信|微信|再|请|就|也|能|,)+$", "", head)
    point = re.search(rf"(?:{LEAD}|{END})$", head)
    if not point:
        return dict(op="unclear", message=UNSURE)
    lead = dates.spans(point["duration"])[0] if point["duration"] else 0
    if point["duration"] and not 1 <= lead < 99:
        return dict(op="unclear", message="请给一个比专注时长短的提前量，比如“还剩五分钟时提醒我保存”。")
    content = content or ("留意剩下的时间" if lead else "休息一下")
    request_text = head[: point.start()].strip(",")
    request_text = (
        re.sub("倒计时$|一$", "", request_text)
        if request_text.endswith(("专注一", "计时一", "专注倒计时"))
        else request_text
    )
    if re.fullmatch(SINGLE, request_text):
        current, rev = workspace(turn.db, turn.uid, "focus", {})
        if not active(current, turn.now.timestamp()):
            return dict(
                op="unclear", message="现在没有正在计时或暂停的专注。只提醒一次可以把开始和提醒放在同一句里。"
            )
        plan = dict(op="focus", mode="notify", focusVersion=rev)
    else:
        start = re.sub(rf"(?:,|并且?|，)(?:等到?|在)?(?:{SHORT})?{TIMER}?$", "", request_text)
        start = re.sub(rf"开(?={dates.SPAN}的?{TIMER})", "开始", start)
        explicit = re.search(START, start) or re.fullmatch(
            rf"(?:现在)?(?:{TIMER}{dates.SPAN}|{dates.SPAN}的?{TIMER})", start
        )
        if not explicit or not re.search(TIMER, start):
            return dict(op="unclear", message=UNSURE)
        if re.search(
            dates.CLOCK + "|" + dates.DAY + r"|结束|暂停|停止|然后|改成|或是|或者|还是|打算|取消|[?？]",
            re.sub(selection.QUOTED, "", start),
        ):
            return dict(op="unclear", message=UNSURE)
        plan = parse_start(start)
        if not plan or plan.get("op") != "focus" or plan.get("mode") != "start":
            return dict(op="unclear", message=UNSURE)
    description = f"仅本轮{setting(lead)}提醒你“{content}”"
    if plan["mode"] == "start":
        plan.setdefault("minutes", turn.prefs["focusMinutes"])
        description = f"{plan.get('scope', '')}开始专注 {plan['minutes']} 分钟，" + description
    return dict(
        plan,
        endMessage=content,
        beforeEnd=lead,
        viaWechat="微信" in original[: call.start()],
        description=description,
    )


def active(timer, stamp):
    return bool(
        timer.get("remaining")
        and timer.get("endsAt")
        and (not timer["running"] or timer["endsAt"] > stamp * 1000)
    )


def blocked(turn, plan, rev, remaining):
    """Validate both halves before starting the timer."""
    if not reminders_allowed(turn.uid):
        return reply("当前测试账号没有开启提醒，暂时没做改动。", "guide")
    if not turn.prefs["custom"]:
        return reply(
            "自定义提醒已暂停，暂时没做改动。可先恢复提醒，或单独说“开始专注”。",
            "ask",
            suggestions=["恢复自定义提醒", "开始专注"],
        )
    if len(plan["endMessage"]) > 130:
        return reply("提醒内容请控制在 130 字内，暂时没做改动。", "ask")
    if plan.get("beforeEnd") and plan["beforeEnd"] * 60 >= (
        remaining if plan["mode"] == "notify" else plan["minutes"] * 60
    ):
        return reply("提醒点得在本轮剩余的时间内，请把提前量缩短。暂时没做改动。", "ask")
    rules = turn.db.execute("SELECT spec FROM butler_rules WHERE user_id=?", (turn.uid,)).fetchall()
    if len(rules) >= 30:
        return reply(
            "自定义提醒已满 30 条，暂时没做改动。请先取消不用的提醒。", "ask", suggestions=["查看提醒规则"]
        )
    if plan.get("mode") == "notify":
        if plan["focusVersion"] != rev:
            return reply(
                "专注状态已变化，请核对后再告诉我本轮要提醒什么。", "ask", suggestions=["查看专注计时"]
            )
        if any(
            r.get("focusVersion") == rev
            and r.get("beforeEnd", 0) == plan.get("beforeEnd", 0)
            and r.get("content") == plan["endMessage"]
            and "finished" not in r
            for r in (json.loads(row["spec"]) for row in rules)
        ):
            return reply("本轮已经有这条提醒了。", suggestions=["查看提醒规则"])
    return None


def add(turn, plan, version):
    key = token()
    content = plan["endMessage"]
    lead = plan.get("beforeEnd", 0)
    spec = dict(event="focus", focusVersion=version, content=content, beforeEnd=lead)
    when = setting(lead)
    turn.db.execute(
        "INSERT INTO butler_rules VALUES(?,?,?,?,?)",
        (turn.uid, key, "本轮专注" + when + "提醒我" + content, encode(spec), "[]"),
    )
    turn.inverse = dict(kind="rule", remove=key, focusAlert=True)
    from .events import channel_notice

    text = f"只在本轮{when}提醒你“{content}”。"
    return channel_notice(turn, dict(text="微信" if plan.get("viaWechat") else ""), text)


def focus_changed(db, uid, version, before, state, now):
    """Advance inside either focus writer's transaction, including the standalone timer UI.

    Capture a finish even if the student starts another timer before the next worker tick.
    The revision binds a rule to one continuous series of timer writes across restarts.
    """
    rules = db.execute(
        """SELECT id,spec,checkpoint FROM butler_rules WHERE user_id=?
           AND json_extract(spec,'$.event')='focus' AND json_type(spec,'$.finished') IS NULL""",
        (uid,),
    ).fetchall()
    for rule in rules:
        spec = json.loads(rule["spec"])
        previous_end = before.get("endsAt", 0) / 1000
        if "focusVersion" not in spec:
            # The old clock can disappear before the worker observes it. Leave
            # its end in this rule's checkpoint. A cancelled rule has no queue.
            finished = None
            if before.get("running") and previous_end <= now:
                finished = before["endsAt"]
            elif active(before, now) and not state.get("remaining") and state.get("endsAt"):
                finished = state["endsAt"]
            if finished:
                pending, seen = checkpoint(rule)
                if str(finished) not in seen:
                    pending.add(str(finished))
                    db.execute(
                        "UPDATE butler_rules SET checkpoint=? WHERE user_id=? AND id=?",
                        (
                            encode(dict(seen=list(seen), pending=sorted(pending, key=float)[-30:])),
                            uid,
                            rule["id"],
                        ),
                    )
            continue
        if spec["focusVersion"] != version - 1:
            continue
        if before.get("running") and previous_end <= now:
            spec["finished"] = previous_end
        elif (
            not active(before, now)
            or not state.get("endsAt")
            or state.get("duration") != before.get("duration")
        ):
            spec["finished"] = 0  # reset, not a completed round
        elif not state["remaining"]:
            spec["finished"] = now
        elif state["running"] and before.get("running") and state["endsAt"] != before["endsAt"]:
            spec["finished"] = 0  # replaced without pausing
        else:
            spec["focusVersion"] = version
        db.execute("UPDATE butler_rules SET spec=? WHERE user_id=? AND id=?", (encode(spec), uid, rule["id"]))


def checkpoint(rule):
    saved = json.loads(rule["checkpoint"])
    if isinstance(saved, list):
        return set(), set(saved)
    return set(saved["pending"]), set(saved["seen"])


def recurring_due(db, uid, rule, current, now):
    pending, seen = checkpoint(rule)
    if not pending and seen == set(current):
        return []
    db.execute(
        "UPDATE butler_rules SET checkpoint=? WHERE user_id=? AND id=?",
        (encode(list(current)), uid, rule["id"]),
    )
    return sorted(
        float(k) / 1000 for k in (pending | set(current)) - seen if now - 3600 < float(k) / 1000 <= now
    )


def trigger(db, uid, spec, now):
    """None while pending, zero to discard, otherwise the last useful delivery time."""
    lead = spec.get("beforeEnd", 0) * 60
    if "finished" in spec:
        when = spec["finished"]
        return when + 3600 if not lead and when and when <= now < when + 3600 else 0
    timer, rev = workspace(db, uid, "focus", {})
    if spec["focusVersion"] != rev or not timer.get("endsAt"):
        return 0
    if not timer.get("running"):
        return None if timer.get("remaining") else 0
    end = timer["endsAt"] / 1000
    if now < end - lead:
        return None
    if lead:
        return end if now < end else 0
    return end + 3600 if now < end + 3600 else 0
