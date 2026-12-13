"""One more reminder about a displayed task, without changing deadlines or global settings."""

from datetime import datetime, timedelta
import json
import re

import task_operations
from . import dates, selection
from .store import TZ, encode, item, muted, reminders_allowed, reply, token

# Keep this grammar narrow. "十分钟后提醒我喝水" has its own subject and
# must not acquire a task just because the preceding turn listed homework.
WHEN = rf"(?:再?过{dates.SPAN}(?:以?后)?|{dates.SPAN}(?:以|之)?后|(?:{dates.DAY})?{dates.CLOCK}|{dates.DAY}(?:{dates.PERIOD})?|晚点儿?|稍后|过一会儿?|等会儿?)"
REF = rf"(?:这件事|这份作业|这项任务|这[个项份条]|它|{selection.ORDINAL}|{selection.QUOTED})"
CALL = r"(?:再|记得|到时|就|请|帮我|麻烦|来|也|重新)*(?:提醒|叫|通知|喊|催|告诉|来找)(?:一下)?我(?:一下|一声|一次)?"
OPEN = r"(?:还|仍然|依然)?(?:没(?:有)?|未|尚未)(?:做完|完成|写完|搞定)"


def alarm_prefix(raw):
    """A second time in the reminder body is not necessarily a second alarm."""
    timing = re.fullmatch(
        rf"(?:在|到|等到)?(?P<when>{WHEN}),?(?:再)?(?:提醒我|提醒一下我|叫我|通知我|喊我|告诉我)(?P<content>.+)",
        raw,
    )
    if timing and not re.search(
        r"如果|要是|若是?|假如|除非|仅当|前提是|每当|一旦|只要|的话|才提醒|提醒我|通知我|喊我|告诉我|叫我",
        timing["content"],
    ):
        when = timing["when"]
        if re.fullmatch(rf"再?过{dates.SPAN}", when):
            when += "后"
        if re.search(dates.CLOCK, when) or re.search(dates.SPAN + "(?:以|之)?后", when):
            return when
    return raw


def named_condition(turn, text):
    """Treat a spoken name as a title only if it matches a task in this account."""
    clause = re.fullmatch(
        rf"(?:如果|要是|若)?(?P<subject>[^,]{{1,120}}?)(?:的话|时)?,?(?P<when>{WHEN}),?{CALL}", text
    )
    if not clause or not (marker := re.search(OPEN, clause["subject"])):
        return None
    before = clause["subject"][: marker.start()]
    after = clause["subject"][marker.end() :]
    if before == "我":
        before = ""
    if bool(before) == bool(after):
        return None
    title = selection.title_key(before or after)
    if re.search(r"[《》「」“”【】]", title) or not any(
        selection.title_key(t["title"]) == title for t in turn.tasks
    ):
        return None
    return dict(op="nudge", scope=f"《{title}》", when=clause["when"])


def request(turn, text):
    if not re.search("提醒|通知我|喊|催|叫我|告诉我|来找我", text):
        return None
    clean = re.sub(r"^(?:嗯,?|好的?,?|那就|等到|在)|(?:吧|呀|哦|哈|谢谢)$", "", text)
    if re.search(OPEN, clean) and (named := named_condition(turn, clean)):
        return named
    condition = re.search(rf"(?:如果|要是|若)?(?P<ref>{REF})?{OPEN}(?:的话|时)?", clean)
    if condition:
        clean = (clean[: condition.start()] + clean[condition.end() :]).strip(",")
    match = re.fullmatch(rf"(?:(?P<before>{REF}),?)?(?P<when>{WHEN}),?{CALL}(?P<after>{REF})?", clean)
    if not match:
        return None
    references = [m for m in (match["before"], match["after"], condition and condition["ref"]) if m]
    if len(references) > 1:
        return dict(op="unclear", message="要再提醒哪一项？请只说一个任务名。")
    if not references and not turn.context.get("refs"):
        if condition or re.search("再提醒我|再催我|再叫我", text):
            return dict(op="unclear", message="想让我再提醒你什么？请告诉我任务名和时间。")
        return None
    return dict(op="nudge", scope=references[0] if references else "它", when=match["when"])


def timing(text, now, prior=None):
    """Return (target, day, period). Preserve a requested day and period through clarification."""
    relative = re.fullmatch(rf"(?:再?过)?{dates.SPAN}(?:以?后|之后)?", text)
    if relative:
        minutes = dates.spans(text)[0]
        if not 1 <= minutes <= 43200:
            raise ValueError("invalid delay")
        return now + timedelta(minutes=minutes), None, ""
    if re.fullmatch(r"晚点儿?|稍后|过一会儿?|等会儿?", text):
        return None, None, ""
    day, clock, rest, period = dates.due_parts(text, now)
    if rest:
        raise ValueError("unknown time")
    if prior and not day:
        day = prior.get("day")
        if clock and prior.get("period") and (m := re.fullmatch(dates.CLOCK, text)):
            clock = dates.parse_clock(m, prior["period"])
    if not clock:
        return None, day, period
    target = datetime.fromisoformat((day or now.date().isoformat()) + "T" + clock).replace(tzinfo=TZ)
    if not day and target <= now:
        target += timedelta(days=1)
    return target, day, period


def label(task, spec):
    return f"{spec['date']} {spec['time']} 提醒我做《{task['title']}》"


def save(turn, task, plan, *, confirmed, exact):
    from . import events

    if not reminders_allowed(turn.uid):
        return reply("当前账号不能设置主动提醒。这次没有改动。", "error")
    if task not in events.open_tasks([task]):
        return reply("这项作业已不在待办里，没有再设提醒。", "ask")
    if confirmed and plan.get("proposedAt"):
        # A late confirmation must never slide “十分钟后” forward or roll 23:59 into tomorrow.
        target = datetime.fromtimestamp(plan["proposedAt"], TZ)
    else:
        target, day, period = timing(plan["when"], turn.now, plan)
    action = dict(plan, ids=[task["id"]], version=turn.snapshot["version"])
    clock = re.search(dates.CLOCK, plan["when"])
    if (
        clock
        and not clock[1]
        and not plan.get("period")
        and not re.search("明晚|明早|今晚|今早", plan["when"])
        and not clock[3]
        and 1 <= dates.number(clock[2]) <= 12
    ):
        action["tentative"] = True
    shown = [item(task)]
    if not target:
        when = (day or "") + (period or "")
        return turn.ask(
            f"要在{when}几点再提醒你做《{task['title']}》？"
            if when
            else f"过多久再提醒你做《{task['title']}》？",
            dict(
                op="nudge_time", action=dict(action, day=day, period=period), version=turn.snapshot["version"]
            ),
            items=shown,
            suggestions=["取消"] if when else ["10 分钟后", "半小时后", "取消"],
        )
    if target <= turn.now:
        return reply("这个时间已经过了。请换一个未来的时刻。", "ask", items=shown)
    stamp = target.strftime("%Y-%m-%d %H:%M")
    due = dates.moment(task, end=True)
    late = due and target >= due and due > turn.now
    if not confirmed and (late or not exact or action.get("tentative")):
        reason = "那时已经过了截止时间。" if late else ""
        return turn.ask(
            f"{reason}如果《{task['title']}》还没完成，{stamp} 再提醒一次吗？",
            dict(action, proposedAt=target.timestamp()),
            items=shown,
        )
    turn.begin()
    if task_operations.workspace(turn.db, turn.uid)["version"] != turn.snapshot["version"]:
        raise turn.error(409, "清单有变化，请先核对任务。")
    spec = dict(
        event="clock",
        untilTask=task["id"],
        date=target.date().isoformat(),
        time=target.strftime("%H:%M"),
        notBefore=target.timestamp(),
    )
    rules = turn.db.execute("SELECT spec FROM butler_rules WHERE user_id=?", (turn.uid,)).fetchall()
    for row in rules:
        existing = json.loads(row["spec"])
        if all(existing.get(k) == spec[k] for k in ("untilTask", "date", "time")):
            return reply("这项任务在这个时间已经有提醒。", items=shown, suggestions=["查看提醒规则"])
    if len(rules) >= 30:
        return reply("已经有 30 条提醒了，请先清掉不用的规则。", "ask", suggestions=["查看提醒规则"])
    key = token()
    turn.db.execute(
        "INSERT INTO butler_rules VALUES(?,?,?,?,?)", (turn.uid, key, label(task, spec), encode(spec), "[]")
    )
    turn.inverse = dict(kind="rule", remove=key)
    turn.reminder_times.add(spec["time"])
    text = f"{stamp} 再提醒你做《{task['title']}》。提前完成就不打扰你。"
    if not turn.prefs["custom"]:
        text = f"已保存 {stamp} 的提醒。自定义提醒已暂停，恢复后才会提醒你。"
    elif muted(turn.prefs, target):
        text = f"{stamp} 在免打扰时段。到时若《{task['title']}》仍未完成，提醒只留在对话里。"
    return reply(text, "done", gesture="remind", items=shown, changed=["rules"], suggestions=["查看提醒规则"])
