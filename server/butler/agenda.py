"""Read calendar facts from the same task, timetable and study block projections as the app."""

from datetime import date, timedelta
import re

import planning_api
import timetable

from . import dates, lessons, selection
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
        if (
            t.get("recycleBin")
            or t.get("reviewCandidateId")
            or t.get("status") == "cancelled"
            or t.get("content_type") == "notice"
        ):
            continue
        for plan in t.get("plans") or []:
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
            done = t.get("status") in ("completed", "done") or step.get("status") == "completed"
            if done:
                name += "（已完成）"
            # Mirror the calendar's day panel for overnight slots. Midnight at
            # the right edge belongs to the day that just ended.
            day = max(start, left.date())
            last = min(end, (right - timedelta(microseconds=1)).date())
            while day <= last:
                scheduled.append(
                    dict(
                        kind="study",
                        done=done,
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
        re.search(COUNT, text)
        and re.search(r"什么|哪些|多少|几段|几次|几个?小时|几分钟|多久|多长|哪几|有没|[吗呢么]", text)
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


# Explicit due-date and completion questions stay in the task search. A general
# request about a day also includes work planned for that day, even when due later.
def overview_request(turn, text):
    prior = turn.displayed("agenda")
    if prior:
        when = re.sub(r"^那|(?:的呢|呢|的)$", "", text)
        if when != "周" and re.fullmatch(RANGE, when):
            return dict(op="agenda", mode=prior["mode"], text=when, courses=prior.get("courses", []))
    text = dates.expand_ranges(text)
    if not re.search(RANGE, text) and not re.search("日历上|日历里", text):
        return None
    aliases = selection.course_aliases(turn.tasks)
    matched, masked = selection.mentioned(
        text, [v for names in aliases.values() for v in names if len(v) > 1]
    )
    courses = sorted(c for c, names in aliases.items() if names.intersection(matched))
    masked = masked.replace(" ", "")
    scope = re.sub(RANGE, "", masked.replace("日程", "安排"))
    scope = re.sub(dates.PERIOD, "", scope)
    scope = re.sub("多少[个件项条份]", "多少", scope)
    scope = re.sub(
        r"帮我|给我|告诉我|看一下|列一下|看看|查看|查询|列出|统计|显示|总结|一共|总共|日历[上里]?|[的我都有还请那呢吗呀啊与和、,]",
        "",
        scope,
    )
    mode = None
    if not scope and "日历" in text:
        mode = "all"
    elif re.fullmatch(
        r"(?:(?:应该|需要|应该要|还要|要|得|该)?(?:干|做|忙)(?:点)?(?:什么|啥|哪些|哪几件事)|"
        r"(?:什么|哪些|多少|几个|几件|几项|啥)?(?:事|安排|事情|事项|课程?任务|任务课程?)|"
        r"(?:安排|课程?任务|任务课程?)(?:什么|哪些|多少|几件|几项|啥))",
        scope,
    ):
        mode = "all"
    elif re.fullmatch(
        r"(?:待办|任务|待完成|待处理|要做|要处理|未完成|没做完|多少|哪些|什么|几[个件项条份])+(?:事项|事)?",
        scope,
    ) and re.search("待办|任务|待完成|待处理|要做|要处理|未完成|没做完", scope):
        mode = "work"
    if mode:
        return dict(op="agenda", mode="work" if courses else mode, text=masked, courses=courses)
    return None


def open_studies(rows):
    """Use the calendar's one-task-per-day rule, omitting completed steps."""
    groups = {}
    for row in rows:
        if row["kind"] == "study" and not row["done"]:
            groups.setdefault(row["task"]["id"], []).append(row)
    return groups


def day_tasks(due, groups):
    """Each task sorts by its first planned start or deadline, whichever comes first."""
    jobs = {key: slots[0]["task"] for key, slots in groups.items()}
    jobs.update({t["id"]: t for t in due})
    tasks = list(jobs.values())
    first = {key: r[0]["date"] + " " + r[0]["startTime"] for key, r in groups.items()}
    for task in due:
        key = task["id"]
        stamp = dates.moment(task, end=True)
        moment = stamp.strftime("%Y-%m-%d %H:%M") if stamp else "9999-12-31 23:59"
        first[key] = min(moment, first.get(key, moment))
    tasks.sort(key=lambda t: (first[t["id"]], t.get("course") or "", t["title"], t["id"]))
    return tasks


def overview(turn, plan, label, rows, deadlines, links, *, single_day):
    """Keep the numbered task cards distinct from the schedule's individual time slots."""
    groups = open_studies(rows)
    notices = [t for t in deadlines if t.get("content_type") == "notice"]
    due = [t for t in deadlines if t.get("content_type") != "notice"]
    tasks = day_tasks(due, groups)
    counts = []
    if tasks:
        counts.append(f"{len(tasks)} 项待办")
    details = []
    if plan["mode"] == "all":
        lessons = [r for r in rows if r["kind"] != "study"]
        for kind, unit in (("class", "节课"), ("exam", "场考试")):
            count = sum(r["kind"] == kind for r in lessons)
            if count:
                counts.append(f"{count} {unit}")
        if notices:
            counts.append(f"{len(notices)} 条通知")
        details = [line(r) for r in rows[:18]]
        if len(rows) > 18:
            details.append("更多安排请打开日历查看。")
        tasks.extend(notices)
    notes = {}
    for key, slots in groups.items():
        spans = [
            ("" if single_day else r["date"][5:] + " ") + r["startTime"] + "–" + r["endTime"]
            for r in slots[:3]
        ]
        notes[key] = "学习 " + "、".join(spans)
        if len(slots) > 3:
            notes[key] += f" 等 {len(slots)} 段"
    if counts:
        lead = f"{label}有 " + "、".join(counts) + "。"
        if groups:
            lead += (
                f"其中 {len(due)} 项截止，" if due else "没有截止事项，"
            ) + f"{len(groups)} 项排了学习时间。"
    else:
        lead = f"{label}没有待办。"
        if details:
            lead += "日历里的学习时段都已完成。"
    meta = dict(label=label, agenda=dict(notes=notes, lead=lead, links=links))
    if tasks:
        answer = selection.describe_list(turn, plan, tasks, meta)
        if details:
            answer["details"] = details
    else:
        turn.remember([])
        answer = reply(lead, details=details, links=links)
    turn.context["list"] = dict(
        topic="agenda", values=dict(mode=plan["mode"], courses=plan.get("courses", []))
    )
    return answer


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
    if plan.get("courses"):
        source = [t for t in source if t.get("course") in plan["courses"]]
        label += " · " + "、".join(plan["courses"])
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
    rows = calendar_rows(turn.db, turn.uid, source, start, end, study_only=mode in ("study", "work"))
    if days:
        rows = [r for r in rows if r["date"] in days]
    if mode not in ("all", "work"):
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
    if plan.get("lesson"):
        return lessons.summary(turn, rows, plan["lesson"], label, query, start, plan.get("edge") or "start")
    target = rows[0]["date"] if mode in ("study", "class", "exam") and rows else start.isoformat()
    links = [dict(target="calendar", label="查看日历", date=target)]
    if mode in ("all", "work"):
        tasks = sorted(
            (
                t
                for t in source
                if not t.get("recycleBin")
                and not t.get("reviewCandidateId")
                and t.get("status") not in ("cancelled", "completed", "done")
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
        return overview(turn, plan, label, rows, tasks, links, single_day=start == end)
    name = {"class": "课程", "exam": "考试", "study": "学习时段"}[mode]
    tasks = []
    if mode == "study":
        # Follow-up ordinals always select task cards, never the individual slots.
        tasks = list({r["task"]["id"]: r["task"] for r in rows}.values())
        turn.show_list("study", dict(subject=filters, period=query), tasks=tasks[: selection.PAGE])
    elif mode == "class":
        lessons.remember(turn, rows, query, edge=plan.get("edge"))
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
    if len(rows) > 18 or len(tasks) > 8:
        text += "。完整内容见日历"
    presentation = {}
    if mode == "class" and len(rows) == 1:
        edge = plan.get("edge") or ("end" if re.search("下课|结束", query) else "start")
        presentation = lessons.presentation(rows[0], edge)
        if plan.get("edge"):
            text = rows[0][edge + "Time"] + (" 下课" if edge == "end" else " 上课")
            if rows[0].get("location"):
                text += "，在" + rows[0]["location"]
    return reply(
        text + "。",
        details=[line(r) for r in rows[:18]],
        items=[item(t) for t in shown],
        links=links,
        **presentation,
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
