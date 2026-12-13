"""Read calendar facts from the same task, timetable and study block projections as the app."""

from datetime import date, timedelta
import re

import planning_api
import timetable

from . import dates
from .store import item, reply


def interval(text, now):
    window = dates.window(text, now)
    if "days" in window:
        first, last = min(window["days"]), max(window["days"])
    else:
        first = window.get("start", now.date().isoformat())
        last = window.get("stop", first)
    begin, finish = date.fromisoformat(first), date.fromisoformat(last)
    if begin == date.min:
        begin = now.date()
    if finish == date.max:
        finish = begin + timedelta(days=30)
    if finish < begin or (finish - begin).days > 279:
        raise ValueError()
    return begin, finish, window.get("label", "今天"), window.get("days")


def calendar_rows(db, uid, tasks, start, end):
    scheduled = []
    for t in tasks:
        if t.get("recycleBin") or t.get("status") == "cancelled":
            continue
        for plan in t.get("plans", []):
            if not isinstance(plan, dict):
                continue
            try:
                left, right = planning_api.plan_interval(plan)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if left.date() > end or (right - timedelta(microseconds=1)).date() < start:
                continue
            name = plan.get("title") or t["title"]
            if t["title"] not in name:
                name = t["title"] + " · " + name
            if plan.get("isLocked"):
                name += "（已锁定）"
            scheduled.append(
                dict(
                    kind="study",
                    date=left.date().isoformat(),
                    startTime=left.strftime("%H:%M"),
                    endTime=right.strftime("%H:%M")
                    if right.date() == left.date()
                    else right.strftime("次日%H:%M"),
                    title=name,
                    task=t,
                    block=plan.get("id"),
                )
            )
    scheduled.extend(timetable.occurrences(timetable.read(db, uid)["value"], start, end))
    return sorted(scheduled, key=lambda e: (e["date"], e["startTime"], e["title"]))


def line(row):
    kind = {"class": "上课", "exam": "考试", "study": "学习"}[row["kind"]]
    clock = row.get("period", "") if row["kind"] == "exam" else row["startTime"] + "–" + row["endTime"]
    return "　".join(filter(None, [row["date"][5:], clock, kind, row["title"], row.get("location")]))


# These boundaries are shown to the student. They never become a saved preference.
def bounds(text, default=("00:00", "24:00"), *, free=False):
    for word, limits in [
        ("凌晨", ("00:00", "06:00")),
        ("早上|今早|明早|上午|早晨", ("08:00" if free else "00:00", "12:00")),
        ("中午", ("11:00", "14:00")),
        ("下午", ("12:00", "18:00")),
        ("晚[上间]|明晚|今晚|傍晚|夜里", ("18:00", "22:00" if free else "24:00")),
    ]:
        if re.search(word, text):
            return limits
    return default


def summary(turn, plan):
    # The first character of 日程 is not the 日 in 周日.
    start, end, label, days = interval(plan["text"].replace("日程", ""), turn.now)
    rows = calendar_rows(turn.db, turn.uid, turn.tasks, start, end)
    if days:
        rows = [r for r in rows if r["date"] in days]
    mode = plan["mode"]
    if mode != "all":
        rows = [r for r in rows if r["kind"] == mode]
    remaining, clock = dates.time_filter(plan["text"], turn.now)
    left, right = bounds(remaining)
    left = clock.get("earliest", left)
    right = clock.get("latest", right)
    point = left == right

    def within(start_at, end_at):
        return start_at <= left < end_at if point else start_at < right and left < end_at

    def visible(row):
        if row["kind"] == "exam":
            return within(*bounds(row.get("period") or ""))
        return within(row["startTime"], row["endTime"])

    filtered = (left, right) != ("00:00", "24:00")
    if filtered:
        rows = [r for r in rows if visible(r)]
        label += " " + (left if point else left + "–" + right)
    links = [dict(target="calendar", label="查看日历", date=start.isoformat())]
    name = {"class": "课程", "exam": "考试", "study": "学习时段", "all": "安排"}[mode]
    tasks = []
    if mode == "all":
        tasks = sorted(
            (
                t
                for t in turn.tasks
                if not t.get("recycleBin")
                and t.get("status") not in ("cancelled", "completed")
                and (moment := dates.moment(t))
                and start <= moment.date() <= end
                and (
                    not filtered
                    or dates.deadline(t).get("time")
                    and (
                        moment.strftime("%H:%M") == left
                        if point
                        else left <= moment.strftime("%H:%M") < right
                    )
                )
                and (not days or moment.date().isoformat() in days)
            ),
            key=dates.moment,
        )
    if not rows and not tasks:
        if mode in ("class", "exam") and not timetable.read(turn.db, turn.uid)["value"]:
            return reply(
                "还没导入课表。需要先在课表里选择文件，核对学期和上课时间。",
                links=[dict(target="timetable", label="管理课表")],
            )
        return reply(f"{label}没有查到相关{name}。", links=links)
    if mode == "study":
        # Deduplicate tasks with several blocks. A follow-up ordinal refers to
        # the numbered task cards, not to the number of calendar slots.
        tasks = list({r["task"]["id"]: r["task"] for r in rows}.values())
    shown = tasks[:8]
    turn.remember(shown)
    text = f"{label}有 {len(rows)} 项{name}"
    if tasks and mode == "all":
        text += f"，另有 {len(tasks)} 项任务或活动"
    if len(rows) > 18 or len(tasks) > 8:
        text += "。完整内容见日历"
    return reply(
        text + "。", details=[line(r) for r in rows[:18]], items=[item(t) for t in shown], links=links
    )


def set_lock(turn, plan, task):
    from .actions import snapshot_inverse

    blocks = [p for p in task.get("plans") or [] if isinstance(p, dict) and p.get("id")]
    if not blocks:
        return reply("这项任务还没有学习安排。", suggestions=["安排学习这项任务"])
    index = plan.get("index")
    if not index and len(blocks) == 1:
        index = 1
    if not index or not 1 <= index <= len(blocks):
        return reply(
            "想调整第几段？例如“锁定它的第 2 段”。",
            "ask",
            details=[
                f"{i}. {str(p.get('startAt', ''))[:16].replace('T', ' ')}　{p.get('title', '')}"
                for i, p in enumerate(blocks[:12], 1)
            ],
        )
    block = blocks[index - 1]
    locked = plan["locked"]
    if bool(block.get("isLocked")) == locked:
        return reply("这个学习时段已经是你要的状态了。")
    turn.begin()
    changed = planning_api._lock(
        turn.db,
        turn.uid,
        dict(turn.expected, taskId=task["id"], blockId=block["id"], isLocked=locked),
        turn.error,
    )
    saved = next(t for t in changed["value"] if t["id"] == task["id"])
    turn.inverse = snapshot_inverse([task], [saved])
    turn.remember([saved])
    return reply(
        f"已{'锁定' if locked else '解锁'}《{task['title']}》的第 {index} 段学习时间。",
        "done",
        gesture="calendar",
        changed=["tasks"],
        items=[item(saved)],
        links=[dict(target="calendar", label="查看日历", date=block["startAt"][:10])],
    )
