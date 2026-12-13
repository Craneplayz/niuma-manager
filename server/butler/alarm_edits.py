"""Resolve corrections against a single reminder, without touching task deadlines or defaults."""

from datetime import datetime, timedelta
import json
import re
import time

from . import dates, lessons
from .store import TZ, reply, version

RECENT = r"(?:(?:刚才|刚刚|刚|上次)(?:设好|设的|加的|设置的|设置|设|添加的)?的?(?:那|这)?|这|那|上一)"
WHICH = rf"(?:(?:{RECENT})一?[个条次]?|第(?P<number>{dates.NUMBER})[个条])的?(?:定时|课前|自定义)?提醒"
CANCEL = re.compile(rf"(?:帮我|请|还是)?(?:把)?{WHICH}(?:给我)?(?:取消|删掉|去掉|关掉|停掉)(?:了|吧)?")
CHANGE = re.compile(
    rf"(?:那|就|还是|请|帮我|再|把|，|,){{0,4}}(?P<name>{WHICH}|(?:这个|那个|这次)?提醒(?:时间)?|它)?"
    rf"(?:的时间)?(?:改|调|换)(?:成|为|到)(?P<repeat>每天|每日|工作日|周末)?(?P<target>(?:提前{dates.SPAN}|{dates.SPAN}(?:之|以)?后|(?:{dates.DAY})?{dates.CLOCK}))"
    r"(?:再)?(?:提醒我|喊我|叫我|通知我)?(?:一下|一声)?(?:吧|好吗|可以吗)?"
)
MISS = "没能确定是哪条提醒。请先说“查看提醒规则”，再按序号操作。"


def latest(turn):
    # A later question, list, cancellation or system message breaks this reference.
    row = turn.db.execute(
        "SELECT inverse,created FROM butler_messages WHERE user_id=? ORDER BY id DESC LIMIT 1",
        (turn.uid,),
    ).fetchone()
    if not row or not row["inverse"] or not 0 <= time.time() - row["created"] < 600:
        return None
    undo = json.loads(row["inverse"])
    return undo.get("remove") if undo["kind"] == "rule" else None


def selected(turn, number):
    if not number:
        return latest(turn)
    shown = turn.displayed("rules")
    index = dates.number(number) - 1
    return shown[index] if 0 <= index < len(shown) else None


def request(turn, text, *, reference=None):
    if reference and re.search("第|上次|刚刚|刚才|上一|那条", text):
        return dict(op="unclear", message="请只说引用的这条提醒要怎么改，不要再指定其他条目。")
    away = re.fullmatch(
        r"(今天|明天|后天)(?:不(?:上课|用上课)|没(?:有)?课|停课|课取消)了?,?(?:帮我|请|先|就|,)*"
        r"(?:取消|去掉|关掉)(?:这|那)(?:一?[个条次])(?:课前)?(?:提醒)?(?:了|吧)?",
        text,
    )
    if away:
        key = reference or latest(turn)
        row = turn.db.execute(
            "SELECT spec FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, key)
        ).fetchone()
        spec = json.loads(row["spec"]) if row else {}
        test = spec.get("when", {})
        target = turn.now.date() + timedelta(days=("今天", "明天", "后天").index(away[1]))
        if (
            not test.get("meetingId")
            or not spec.get("date")
            or (datetime.fromisoformat(spec["date"]).date() + timedelta(days=test["offset"]) != target)
        ):
            return dict(
                op="unclear", message="没有对上那天的单次课前提醒，课表和规则都没动。可以先说“查看提醒规则”。"
            )
        return dict(
            op="unwatch",
            id=key,
            tentative=True,
            description=f"取消《{test['course']}》的 {spec['date']} {spec['time']} 提醒，课表不变",
        )
    if not re.search("提醒|改|调|换", text):
        return None
    cancel = CANCEL.fullmatch(text) or re.fullmatch(
        rf"(?:请|帮我|还是)?(?:取消|删掉|删除|去掉|关掉|停掉){WHICH}(?:吧|了)?", text
    )
    if cancel:
        key = reference or selected(turn, cancel["number"])
        if not key and cancel["number"]:
            return None  # Preserve the existing single-rule shortcut.
        if key and "课前" in text:
            item = turn.db.execute(
                "SELECT spec FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, key)
            ).fetchone()
            rule = json.loads(item[0]) if item else {}
            if rule.get("event") != "class" and not rule.get("when", {}).get("meetingId"):
                return dict(op="unclear", message="上一条没有关联具体的课，没有取消。")
        return dict(op="unwatch", id=key) if key else dict(op="unclear", message=MISS)
    change = CHANGE.fullmatch(text)
    if not change:
        return None
    key = reference or selected(turn, change["number"])
    if not key:
        return dict(op="unclear", message=MISS) if "提醒" in text else None
    row = turn.db.execute("SELECT * FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, key)).fetchone()
    if not row:
        return dict(op="unclear", message=MISS)
    spec = json.loads(row["spec"])
    if spec["event"] != "clock" or spec.keys() & {"sequence", "untilTask", "taskId", "focusVersion"}:
        return dict(
            op="unclear", message="这条提醒和其他事件或一组时间有关。请先查看提醒规则，取消后再设置。"
        )
    if repeat := change["repeat"]:
        days = {"工作日": list(range(5)), "周末": [5, 6]}.get(repeat, list(range(7)))
        if spec.get("days") != days:
            return dict(
                op="unclear", message="这会改变重复日期，原提醒没有修改。可以先取消，再按新的日期设置。"
            )
    revised = adjust(turn, spec, change)
    if revised["op"] != "watch":
        return revised
    lesson = spec.get("when", {}).get("meetingId")
    day, clock = spec.get("date"), spec["time"]
    if spec == json.loads(row["spec"]):
        return dict(op="unclear", message="原来就是这个时间，提醒没有变。")
    name = change["name"] or ""
    plan = dict(
        op="watch",
        text="修改提醒",
        label=row["label"],
        proposedClock=spec,
        replaceRule=key,
        tentative=not reference
        and (
            not name or name in ("它", "提醒", "提醒时间") or not lesson and change["target"].endswith("后")
        ),
        description=f"把提醒从「{row['label']}」改到{(day + ' ') if day else ''}{clock}，其他内容不变",
    )
    if lesson:
        plan["lessonVersion"] = version(turn.db, turn.uid, "timetable")
    return plan


def adjust(turn, spec, change):
    """Amend a private copy of a saved or proposed clock. No writes."""
    before = spec.get("date")
    if before and expired(spec, turn.now):
        return dict(op="unclear", message="原来的提醒时间已经到了，请重新设一个提醒。")
    when = spec.get("when", {})
    lesson = when.get("meetingId")
    if change["name"] and "课前" in change["name"] and not (lesson or when.get("beforeStart")):
        return dict(op="unclear", message="上一条没有关联具体的课，没有修改。")
    if lesson:
        start = local(before, when["start"]) + timedelta(days=when["offset"])
    raw = change["target"]
    offset = re.fullmatch(rf"(提前)?({dates.SPAN})(?:(?:之|以)?后)?", raw)
    if offset:
        lead = dates.minutes(re.fullmatch(dates.SPAN, offset[2]))
        if offset[1] and when.get("beforeStart") and 1 <= lead <= 1440:
            spec["time"], when["offset"] = lessons.early_time(turn, lead)
            return dict(op="watch", proposedClock=spec)
        if not 1 <= lead <= 1440 or not before or (offset[1] and not lesson):
            return dict(op="unclear", message="请给一个具体时刻。单次课前提醒可以提前 1 分钟到 1 天。")
        if offset[1]:
            target = start - timedelta(minutes=lead)
        else:
            target = turn.now + timedelta(minutes=lead)
            spec["notBefore"] = target.timestamp()
        day, clock = target.date().isoformat(), target.strftime("%H:%M")
    else:
        day, clock, rest = dates.extract(raw, turn.now)
        if not clock or rest or (day and not before):
            return dict(op="unclear", message="请只给出新的提醒时刻，保留原来的重复日期。")
        day = day or before
        target = local(day, clock) if day else None
    if target and target <= turn.now:
        return dict(op="unclear", message="这个时刻已经过去，没有改动。请给一个未来的时间。")
    if (not offset or offset[1]) and (clock != spec["time"] or day != before):
        spec.pop("notBefore", None)
    if lesson:
        if not 0 < (start - target).total_seconds() <= 86400:
            return dict(op="unclear", message="课前提醒要在开课前 1 天以内，这次没有改动。")
        when["offset"] = (start.date() - target.date()).days
    elif when.get("beforeStart"):
        if (clock >= when["beforeStart"]) != bool(when["offset"]):
            return dict(op="unclear", message="这个时刻会跨到另一天。请保留原来的课前日期，或重新设置。")
    elif when and day != before:
        return dict(op="unclear", message="改日期会影响原来的判断条件。请取消后重新说明条件和时间。")
    if before:
        spec["date"] = day
    spec["time"] = clock
    return dict(op="watch", proposedClock=spec)


def proposed_change(answer):
    change = CHANGE.fullmatch(answer) or CHANGE.fullmatch("改成" + answer)
    if change and not change["name"] and not change["repeat"]:
        return change
    return None


def revise_lesson(turn, plan, change):
    if version(turn.db, turn.uid, "timetable") != plan["lessonVersion"]:
        return reply("课表已经变化，请重新查课再设提醒。", "ask")
    revised = adjust(turn, plan["proposedClock"], change)
    if revised["op"] != "watch":
        return reply(revised["message"], "ask")
    spec = revised["proposedClock"]
    lesson = spec["when"]
    what = lesson["note"] or "去上课"
    prefix = "修改" if plan.get("replaceRule") else "只设一次"
    prompt = f"{prefix}《{lesson['course']}》的课前提醒，{spec['date']} {spec['time']} 提醒你{what}，可以吗？"
    return turn.ask(prompt, plan)


def local(day, clock):
    return datetime.fromisoformat(day + "T" + clock).replace(tzinfo=TZ)


def expired(spec, now):
    return (
        spec["event"] == "clock"
        and bool(spec.get("date"))
        and max(local(spec["date"], spec["time"]).timestamp(), spec.get("notBefore", 0)) <= now.timestamp()
    )


def matches(turn, query, rows):
    """Use a meeting's identity when the stored label no longer says 明天早八."""
    if "前" not in query or not re.search("课|早[八8]", query):
        return []
    plan = lessons.direct_alarm(turn, query + "提醒我")
    if not plan or "lessonVersion" not in plan:
        return []
    target = plan["proposedClock"]

    def same(row):
        spec = json.loads(row["spec"])
        return (
            spec.get("when", {}).get("meetingId") == target["when"]["meetingId"]
            and spec.get("date") == target["date"]
            and spec.get("time") == target["time"]
        )

    return [row for row in rows if same(row)]
