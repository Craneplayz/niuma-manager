"""The same portal XLS preview and conflict checks for both chat transports."""

import re

import timetable
from . import dates
from .store import reply

MANAGE = dict(target="timetable", label="管理课表")
OPEN_CALENDAR = dict(target="calendar", label="查看日历")
TERM_DATE = r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?"
CORRECTION = re.compile(
    r"(?:把)?第(" + dates.NUMBER + ")[条门个项段节](?:课|时段)?(?:时间)?(?:改为|改成|改到|调到|换成|是|为)?"
)


def period(table):
    return f"{table['firstMonday']} 至 {table['lastDate']}"


def label(meeting):
    week = "周" + "一二三四五六日"[meeting["weekday"] - 1]
    cadence = {"odd": "单周", "even": "双周"}.get(meeting["parity"], "")
    exam = meeting.get("exam")
    suffix = "　考试 " + exam["date"] + (exam.get("period") or "") if exam else ""
    return f"{meeting['title']}　{cadence}{week} {meeting['startTime']}–{meeting['endTime']}" + suffix


def preview(turn, plan, correction=""):
    days = re.findall(TERM_DATE, correction)
    problem = ""
    if days:
        try:
            if len(days) != 2:
                raise ValueError()
            start, end = (dates.parse_day(d, turn.now.date()) for d in days)
            if start.weekday() != 0 or not 0 <= (end - start).days <= 279:
                raise ValueError()
            plan.update(firstMonday=start.isoformat(), lastDate=end.isoformat())
        except ValueError:
            problem = "学期要从周一开始，最长 40 周。请重发两个完整日期。"
    change = CORRECTION.match(correction)
    meetings = plan["meetings"]
    if change:
        try:
            position = dates.number(change[1]) - 1
            clocks = list(re.finditer(dates.CLOCK, correction[change.end() :]))
            if len(clocks) != 2 or not 0 <= position < len(meetings):
                raise ValueError()
            left, right = dates.parse_clock(clocks[0]), dates.parse_clock(clocks[1], clocks[0][1])
            if left >= right:
                raise ValueError()
            meetings[position].update(startTime=left, endTime=right)
        except ValueError:
            problem = "请核对序号和时间。例如“第 1 条改成 08:00 到 09:50”。"
    plan["incomplete"] = bool(problem)
    prompt = problem or f"学期按 {period(plan)}，共 {len(meetings)} 个上课时段。核对后加入日历吗？"
    details = [f"{i}. {label(m)}" for i, m in enumerate(meetings, 1)]
    details.append("可以发两个完整日期修改学期，或说“第 1 条改成 08:00 到 09:50”。")
    return turn.ask(
        prompt,
        plan,
        details=details,
        suggestions=["取消"] if problem else ["确认", "取消"],
        gesture="calendar",
        links=[MANAGE],
    )


def upload(turn):
    meetings = timetable.parse(turn.body["timetable"], turn.error)
    current = timetable.read(turn.db, turn.uid)
    return preview(
        turn,
        dict(
            op="class_preview",
            meetings=meetings,
            tableVersion=current["version"],
            firstMonday=timetable.TERM["firstMonday"],
            lastDate=timetable.TERM["lastDate"],
        ),
        dates.norm(turn.text),
    )


def correct(turn, plan, answer, yes):
    if yes and not plan.get("incomplete"):
        return apply(turn, plan)
    if yes:
        return turn.ask("时间还没核对好。请补充学期日期或具体时段。", plan, suggestions=["取消"])
    if "remove" in plan:
        return None
    if CORRECTION.match(answer) or re.fullmatch(
        r"(?:学期|从|开学|时间|改为|设为|改成|起止|日期|第一周|是|:)*"
        + TERM_DATE
        + r"(?:起|至|到|,|~|-|、|和)+"
        + TERM_DATE
        + r"(?:止|结束)?",
        answer,
    ):
        return preview(turn, plan, answer)
    return None


def manage(turn, plan):
    current = timetable.read(turn.db, turn.uid)
    tables = current["value"]
    if plan.get("mode") == "upload" or not tables:
        return reply(
            "发一份教务系统导出的 XLS 课表，最大 512 KB。我会先列出学期、课程和考试，等你核对。",
            "guide",
            links=[MANAGE],
        )
    if plan.get("mode") == "remove":
        index = plan.get("index") or (1 if len(tables) == 1 else 0)
        shown = turn.displayed("timetables")
        if 1 <= index <= len(tables) and (
            len(tables) == 1
            and not shown
            or index <= len(shown)
            and tables[index - 1]["id"] == shown[index - 1]
        ):
            table = tables[index - 1]
            return turn.ask(
                f"从日历移除 {period(table)} 这份课表及其考试吗？",
                dict(op="class_preview", remove=table["id"], tableVersion=current["version"]),
                details=[label(m) for m in table["meetings"]],
                links=[MANAGE],
            )
    turn.show_list("timetables", [t["id"] for t in tables])
    return reply(
        f"现在有 {len(tables)} 份课表。可以说“删除第 1 份课表”。",
        details=[
            f"{i}. {period(t)}　" + "、".join(dict.fromkeys(m["title"] for m in t["meetings"]))
            for i, t in enumerate(tables, 1)
        ],
        links=[MANAGE, OPEN_CALENDAR],
    )


def apply(turn, plan, *, undo=False):
    turn.begin()
    current = timetable.read(turn.db, turn.uid)
    if current["version"] != plan["tableVersion"]:
        raise turn.error(409, "课表已经变化。请重新核对，这次没有改。")
    if "remove" in plan:
        index = next((i for i, t in enumerate(current["value"]) if t["id"] == plan["remove"]), None)
        if index is None:
            raise turn.error(409, "没有找到刚才的课表，请重新核对。")
        table = current["value"][index]
        result = timetable.apply(
            turn.db, turn.uid, "DELETE", dict(id=table["id"], version=current["version"]), turn.error
        )
        inverse = dict(
            position=index,
            meetings=table["meetings"],
            firstMonday=table["firstMonday"],
            lastDate=table["lastDate"],
        )
        message = f"已从日历移除 {period(table)} 的课表。"
    else:
        body = dict(
            firstMonday=plan["firstMonday"],
            lastDate=plan["lastDate"],
            version=current["version"],
            clocks={m["id"]: [m["startTime"], m["endTime"]] for m in plan["meetings"]},
        )
        result = timetable.apply(
            turn.db,
            turn.uid,
            "POST",
            body,
            turn.error,
            parsed=plan["meetings"],
            position=plan.get("position"),
        )
        if result.get("duplicate"):
            return reply("日历中已经有这份课表，没有重复添加。", links=[OPEN_CALENDAR])
        table = result["value"][plan.get("position", -1)]
        inverse = dict(remove=table["id"])
        message = f"已将 {len(table['meetings'])} 个上课时段和对应考试加入日历。"
    if not undo:
        turn.inverse = dict(kind="timetable", tableVersion=result["version"], **inverse)
    return reply(
        "课表改动已撤回。" if undo else message,
        "done",
        gesture="calendar",
        changed=["timetable"],
        links=[dict(OPEN_CALENDAR, date=table["firstMonday"]), MANAGE],
    )
