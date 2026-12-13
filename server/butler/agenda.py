"""Read calendar facts from the same task, timetable and study block projections as the app."""

from datetime import date, timedelta
import re

import planning_api
import timetable

from . import dates, selection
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


def calendar_rows(db, uid, tasks, start, end, *, study_only=False):
    scheduled = []
    for t in tasks:
        if t.get("recycleBin") or t.get("status") == "cancelled" or t.get("content_type") == "notice":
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
            step = next(
                (s for s in t.get("subtasks") or [] if plan.get("stepId") and s.get("id") == plan["stepId"]),
                {},
            )
            name = step.get("title") or plan.get("title") or t["title"]
            if t["title"] not in name:
                name = t["title"] + " · " + name
            if t.get("course"):
                name = t["course"] + " · " + name
            if plan.get("isLocked"):
                name += "（已锁定）"
            if t.get("status") in ("completed", "done") or step.get("status") == "completed":
                name += "（已完成）"
            # Mirror the calendar's day panel for overnight slots. Midnight at
            # the right edge belongs to the day that just ended.
            day = max(start, left.date())
            last = min(end, (right - timedelta(microseconds=1)).date())
            while day <= last:
                scheduled.append(
                    dict(
                        kind="study",
                        date=day.isoformat(),
                        startTime=left.strftime("%H:%M") if day == left.date() else "00:00",
                        endTime=right.strftime("%H:%M") if day == right.date() else "24:00",
                        title=name if day == left.date() else name + "（续）",
                        task=t,
                        block=plan.get("id"),
                    )
                )
                day += timedelta(days=1)
    if not study_only:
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


# A saved block, an open gap and time already spent are three different ledgers.
STUDY_LABEL = r"(?:学习|复习)(?:安排表?|计划表?|时段|时间表|日程|时长|块)|已排(?:好)?的?(?:任务|作业|时段)"
BOOKED = r"(?:已(?:经)?|排了|安排了|排好|约了|预约了|预留了|有)(?:什么|哪些|多少|几[次段项]|的)?(?:学习|复习)(?:时间|计划|时段|安排)"
COUNT = r"(?:已(?:经)?安排|已(?:经)?排|排了|排好|约了|安排了|预留了).*(?:学习|复习|任务|作业|几段|几次|多久|多少时间|多长时间)"
RANGE = rf"(?:未来|近|最近|过去|接下来){dates.NUMBER}(?:天|周|个?星期|个?礼拜)|{dates.DAY}|上个?月|本月|这个?月|下个?月|(?:(?:上上|上|本|这|下|下下)个?)?(?:周|星期|礼拜)(?:末)?|最近|近期|接下来|这几天"
QUERY_WORDS = (
    r"学习安排表|学习时间表|安排表|计划表|按时间|总计|总共|一共|合计|分别|统计|汇总|列出|列一下|"
    r"给我看|查看|看看|看一下|查询|查查|看下|只看|预约|预留|日历|日程|学习|复习|计划|安排|时间|时段|"
    r"用来|花在|分配给|做了|多久|多长|多少|几[个次项段件份]|任务|作业|课程|哪[几些]|什么|小时|分钟|时长|"
    r"已经|好的|之前|之后|以前|以后|[列看查排约好已块段我有的了在是都就那呢啊吗么着给共总到从至几哪啥要个和与还做写次项门为\W_]"
)


def study_inquiry(turn, text):
    if re.search(
        r"提醒|通知|专注|实际|偏好|作息|设置|默认|记住|每周|每天|打开|空余|空着|可用|空闲|空档|能学多久|可以学|"
        r"修改|锁定|解锁|清空|删除|取消|移除|去掉|挪|改期|改到|改为|改成|调到|调整|设为|设成|推迟|提前|顺延|"
        r"排进|安排在|安排到|安排一下|排一下|安排一段|规划|重排|生成|制订|制定|加到|添加|建个|新建|创建|"
        r"安排学习|安排复习|排个|做个|安排一个|给我安排|帮我安排|做一份|截止|到期|导入",
        text,
    ):
        return None
    if re.search(STUDY_LABEL + "|" + BOOKED, text) or (
        re.search(COUNT, text) and re.search(r"什么|哪些|多少|几段|几次|多久|多长|哪几|有没|[吗呢么]", text)
    ):
        return dict(op="agenda", mode="study", text=text)
    previous = turn.displayed("study")
    if previous:
        bare = re.sub(r"^(?:那|只看|换成)|(?:的呢|呢|的)$", "", text)
        if bare and bare != "周" and re.fullmatch(RANGE, bare):
            return dict(op="agenda", mode="study", text=bare, inherit=previous["subject"])
        if bare and any(bare in variants for variants in selection.course_aliases(turn.tasks).values()):
            return dict(op="agenda", mode="study", text=bare, period=previous["period"])
    return None


def study_scope(turn, plan):
    query = plan["text"]
    if "inherit" in plan:
        return plan["inherit"], query
    filters, masked = selection.study_subject(turn, query)
    if filters is None:
        return None, ""
    # Protect 周一共 and 周日程 from turning into Monday or Sunday.
    masked = re.sub(r"(?<=周)一共|(?<=星期)一共|(?<=礼拜)一共", "总共", masked).replace("日程", "")
    masked = dates.expand_ranges(masked)
    remainder, _ = dates.time_filter(masked, turn.now)
    remainder = re.sub(RANGE, "", remainder)
    remainder = re.sub(dates.PERIOD, "", remainder)
    if re.sub(QUERY_WORDS, "", remainder):
        return None, ""
    return filters, plan.get("period", masked)


def study_minutes(row, left, right):
    def minutes(clock):
        hour, minute = map(int, clock.split(":"))
        return hour * 60 + minute

    return minutes(min(right, row["endTime"])) - minutes(max(left, row["startTime"]))


def summary(turn, plan):
    mode = plan["mode"]
    query = plan["text"].replace("日程", "")
    filters = None
    if mode == "study":
        filters, query = study_scope(turn, plan)
        if filters is None:
            turn.remember([])
            return reply("要看哪门课、哪项任务的学习安排？请用清单里的课名或《任务名》。", "ask")
    remaining, clock = dates.time_filter(query, turn.now)
    relative = "after" in clock
    if relative:
        start, end = clock["after"].date(), (clock["before"] - timedelta(microseconds=1)).date()
        if dates.window(remaining, turn.now) or (end - start).days > 279:
            return reply("请指定一段连续的起止时间。", "ask")
        label, days = clock["label"], None
    else:
        start, end, label, days = interval(query, turn.now)
    source = turn.tasks
    if filters:
        names, title = filters["courses"], filters["title"]
        source = [
            t
            for t in source
            if (not names or t.get("course") in names)
            and (not title or selection.title_key(t["title"]) == title)
        ]
        if names:
            label += " · " + "、".join(names)
        if title:
            title = next((t["title"] for t in source), title)
            label += "《" + title + "》"
    rows = calendar_rows(turn.db, turn.uid, source, start, end, study_only=mode == "study")
    if days:
        rows = [r for r in rows if r["date"] in days]
    if mode != "all":
        rows = [r for r in rows if r["kind"] == mode]
    left, right = bounds(remaining)
    left = clock.get("earliest", left)
    right = clock.get("latest", right)
    point = left == right

    def limits(day):
        if not relative:
            return left, right
        return (
            clock["after"].strftime("%H:%M") if day == start.isoformat() else "00:00",
            clock["before"].strftime("%H:%M") if day == clock["before"].date().isoformat() else "24:00",
        )

    def visible(row):
        lo, hi = limits(row["date"])
        a, b = (
            bounds(row.get("period") or "") if row["kind"] == "exam" else (row["startTime"], row["endTime"])
        )
        return a <= lo < b if point else a < hi and lo < b

    filtered = relative or (left, right) != ("00:00", "24:00")
    if filtered:
        rows = [r for r in rows if visible(r)]
        if not relative:
            label += " " + (left if point else left + "–" + right)
    target = rows[0]["date"] if mode == "study" and rows else start.isoformat()
    links = [dict(target="calendar", label="查看日历", date=target)]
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
                        else dates.within_clock(t, clock)
                        if relative
                        else left <= moment.strftime("%H:%M") < right
                    )
                )
                and (not days or moment.date().isoformat() in days)
            ),
            key=dates.moment,
        )
    if mode == "study":
        # Follow-up ordinals always select task cards, never the individual slots.
        tasks = list({r["task"]["id"]: r["task"] for r in rows}.values())
        turn.show_list("study", dict(subject=filters, period=query), tasks=tasks[: selection.PAGE])
    else:
        turn.remember(tasks[: selection.PAGE])
    if not rows and not tasks:
        if mode in ("class", "exam") and not timetable.read(turn.db, turn.uid)["value"]:
            return reply(
                "还没导入课表。需要先在课表里选择文件，核对学期和上课时间。",
                links=[dict(target="timetable", label="管理课表")],
            )
        return reply(f"{label}没有查到相关{name}。", links=links)
    shown = tasks[: selection.PAGE]
    text = f"{label}有 {len(rows)} 项{name}"
    if mode == "study":
        text = f"{label}排了 {len(tasks)} 项任务、{len(rows)} 段学习时间"
        if not point:
            total = sum(study_minutes(r, *limits(r["date"])) for r in rows)
            text += ("，区间内合计 " if filtered else "，合计 ") + f"{total} 分钟"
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
