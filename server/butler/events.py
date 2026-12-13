"""Account-local clocks and event subscriptions. Deliver once, also when the web UI is closed."""

from datetime import datetime, timedelta
import json
import re

import push_schedule
import task_operations
from . import (
    agenda,
    alarm_edits,
    alarm_series,
    conditions,
    dates,
    delivery,
    focus_alerts,
    lessons,
    nudges,
    selection,
    sources,
)
from .store import (
    TZ,
    account,
    digest,
    encode,
    item,
    muted,
    preferences,
    prune,
    reminders_allowed,
    reply,
    save_message,
    token,
    version,
    workspace,
)

CHANGES = {
    "new": "新增",
    "completed": "已完成",
    "changed": "有变更",
    "overdue": "已逾期",
    "deadline": "快到期",
    "removed": "已移除",
    "progress": "开始了",
    "notice": "收到通知",
    "sync_error": "同步失败",
    "sync_ok": "同步完成",
    "focus": "专注结束",
    "import_error": "识别失败",
    "threshold": "数量达到设定值",
    "clock": "到时间了",
    "inactive": "这几天还没有专注记录",
}
SAMPLES = ["以后教学网同步失败告诉我", "每晚九点提醒我复习", "以后有新作业就告诉我"]


def open_tasks(tasks):
    return [
        t
        for t in tasks
        if not t.get("recycleBin")
        and not t.get("reviewCandidateId")
        and t.get("content_type") != "notice"
        and t.get("status") not in ("completed", "done", "cancelled")
    ]


def condition_result(db, uid, tasks, now, condition):
    """Use exactly the rows that passed the check for the notification and its follow-ups."""
    day = now.date() + timedelta(days=condition["offset"] or 0)
    kind = condition["kind"]
    report = condition.get("report")
    which = {0: "今天", 1: "明天", 2: "后天"}.get(condition["offset"], "")
    if kind == "tasks":
        matches = [
            t
            for t in open_tasks(tasks)
            if (condition["offset"] is None or dates.deadline(t).get("date") == day.isoformat())
            and (not condition["unstarted"] or t.get("status") == "not_started")
            and (not condition["overdue"] or dates.overdue(t, now))
            and (not condition.get("priority") or t.get("priority") == condition["priority"])
        ]
        if not report and len(matches) < condition.get("minimum", 1):
            return None
        details = [f"共 {len(matches)} 项，先列截止最早的 8 项。"] if len(matches) > 8 else []
        return dict(
            headline=f"{which}有 {len(matches)} 项任务截止，还没完成。"
            if matches
            else f"清单里没有{which}到期的未完成任务。",
            rows=selection.sorted_rows(matches)[:8],
            links=[dict(target="calendar", label="查看当天日历", date=day.isoformat())] if report else [],
            details=details,
            suggestions=["开始专注", "10 分钟后再提醒我"] if len(matches) == 1 else [],
        )
    if kind == "no_focus":
        return dict(links=[dict(target="focus", label="查看专注计时")]) if inactive(db, uid, now, 0) else None
    if kind in ("class", "exam"):
        import timetable

        tables = timetable.read(db, uid)["value"]
        if report and not tables:
            return dict(
                headline=f"还没导入课表，无法核对{which}的安排。",
                details=[],
                links=[dict(target="timetable", label="管理课表")],
            )
        meetings = [
            o
            for o in timetable.occurrences(tables, day, day)
            if o["kind"] == kind and conditions.matches_lesson(o, condition)
        ]
        if not meetings and not report:
            return None
        cutoff = condition.get("beforeStart") or (condition.get("meetingId") and condition["start"])
        if cutoff and not condition["offset"] and now.strftime("%H:%M") >= cutoff:
            return None
        order = {"上午": 0, "下午": 1, "晚上": 2}
        meetings.sort(key=lambda m: (order.get(m.get("period"), 0), m["startTime"], m["title"]))
        limit = 8 if report else 2
        details = [agenda.line(meeting) for meeting in meetings[:limit]]
        if len(meetings) > limit:
            details.append(f"另有 {len(meetings) - limit} 项，点开日历可以看全。")
        what = "节课" if kind == "class" else "场考试"
        headline = f"{which}有 {len(meetings)} {what}。"
        if not meetings:
            headline = f"已导入的课表里，{which}没有" + ("课。" if kind == "class" else "考试。")
        return dict(
            headline=headline,
            details=details,
            room=meetings[0].get("location") if condition.get("meetingId") else "",
            links=[dict(target="calendar", label="查看当天日历", date=day.isoformat())],
        )
    return None


def inactive(db, uid, now, days):
    import focus_history

    start = (now - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = int(now.timestamp() * 1000)
    return not any(focus_history.intervals(db, uid, int(start.timestamp() * 1000), end, end))


def reminder_date(raw, now):
    """An offset like 周五前一天 refers to Thursday, including across a month boundary."""
    match = re.search("(" + dates.DAY + ")(?:的)?(?:前|提前)(" + dates.NUMBER + ")天", raw)
    if not match:
        return raw
    day = dates.parse_day(match[1], now.date()) - timedelta(days=dates.number(match[2]))
    return raw[: match.start()] + day.isoformat() + " " + raw[match.end() :]


WEEKLY = re.compile(
    r"每(?:个)?(?:周|星期|礼拜)([一二三四五六日天1-7](?:(?:、|,|和|及|到|至|-|与)(?:每?周|星期|礼拜)?[一二三四五六日天1-7])*)"
)
DAY_BEFORE_CLOCK = re.compile(rf"(?:{WEEKLY.pattern}|{dates.DAY})(?={dates.CLOCK})")


def separate_clock(text):
    # Do not merge a weekday with the hour (周一七点 is 07:00, not 17:00).
    return DAY_BEFORE_CLOCK.sub(lambda m: m[0] + " ", text)


def subscription(turn, raw):
    spec = {}
    # A quoted name (even 《微信通知》) is a filter, not the event itself.
    quoted = re.findall(selection.QUOTED, raw)
    if len(quoted) > 1:
        return None
    if quoted:
        raw = re.sub(selection.QUOTED, "", raw)
    raw = raw.replace("每小时", "每1小时").replace("每过", "每隔")
    raw = re.sub(
        r"((?:每|每个)(?:周|星期|礼拜))([一二三四五六日天1-7]{2,7})(?=早|上|中|晚|下|夜|凌晨|傍晚|[,、]|提醒|通知|\s)",
        lambda m: m[1] + "、".join(m[2]),
        raw,
    )
    # Interpret the condition before considering dates inside its message.
    trigger = focus_alerts.CALL.split(raw, maxsplit=1)[0].strip(",")
    if re.search("每次|每一?轮|每当|以后|今后|一旦", trigger) and focus_alerts.recurring(trigger):
        return dict(event="focus")
    before_class = re.search(
        r"(?:上课|开课|课程开始|每节课(?:开始)?|每次课|每天课|每堂课)前" + dates.SPAN, raw
    )
    if before_class:
        lead = dates.minutes(before_class)
        if not 1 <= lead <= 1440 or re.search("如果|要是|假如|若|的话|只要|除非", trigger):
            return None
        front = re.sub(
            "以后|每次|每天|每当|都|请|我|在|每节课|所有|每堂课|的|那门|记得|别忘了|,",
            "",
            raw[: before_class.start()],
        )
        day, clock, front = dates.extract(front, turn.now)
        if (
            clock
            or day
            and day < turn.now.date().isoformat()
            or front
            and (quoted or re.search("如果|只有|天|周|明|具体|课表|仅|下雨|天气", front))
        ):
            return None
        return dict(
            event="class",
            lead=lead,
            term=dates.norm(quoted[0]) if quoted else front,
            **({"date": day} if day else {}),
        )
    streak = re.search(r"连续(" + dates.NUMBER + ")天(?:都)?(?:没|没有|未)(?:进行)?专注", raw)
    if streak and not re.search(dates.CLOCK, raw):
        n = dates.number(streak[1])
        if 1 <= n <= 365:
            return dict(event="inactive", days=n, since=turn.now.date().isoformat())
        return None
    condition = None
    if re.search(dates.CLOCK, raw) or re.search(dates.SPAN + r"(?:以|之)?后", raw):
        raw, condition = conditions.split(raw)
        if condition and condition.get("course"):
            course = lessons.title(turn, condition["course"])
            if not course:
                return None
            condition["course"] = course
        if (
            condition == {}
            or condition
            and quoted
            and re.search(selection.QUOTED, alarm_series.CALL.split(turn.text, maxsplit=1)[0])
        ):
            return None
    raw = separate_clock(raw)
    clock = re.search(dates.CLOCK, raw)
    weekday = WEEKLY.search(raw)
    relative = re.search(dates.SPAN + r"(?:以|之)?后", raw)
    if len(list(re.finditer(dates.CLOCK, raw))) > 1:
        return None
    interval = re.search("每隔?" + dates.SPAN, raw)
    if interval and not clock:
        step = dates.minutes(interval)
        if not 1 <= step <= 43200:
            return None
        spec = dict(event="interval", minutes=step, anchor=turn.now.timestamp())
    elif clock:
        bedtime = raw[: clock.start()].endswith("睡前")
        if bedtime and not clock[1] and dates.number(clock[2]) == 12:
            return None
        value = dates.parse_clock(clock, "晚" if bedtime or re.search("今晚|明晚|每晚|每夜", raw) else "")
        date, _, _ = dates.extract(raw, turn.now)
        spec = dict(event="clock", time=value)
        if condition:
            spec["when"] = condition
        if weekday:
            days = [
                int(d) - 1 if d.isdigit() else "一二三四五六日".index(d)
                for d in re.findall("[一二三四五六日1-7]", weekday[1].replace("天", "日"))
            ]
            if re.search("到|至|-", weekday[1]):
                if len(days) != 2 or days[0] > days[1]:
                    return None
                days = list(range(days[0], days[1] + 1))
            spec["days"] = sorted(set(days))
        elif "工作日" in raw:
            spec["days"] = list(range(5))
        elif "周末" in raw:
            spec["days"] = [5, 6]
        elif re.search(
            "每天|每日|每晚|每早|每个早|每个晚|每上午|每天下午|(?:以后|今后)(?:早|晚|上午|下午|睡前|[0-9])",
            raw,
        ):
            spec["days"] = list(range(7))
        else:
            day = turn.now.date()
            if not date and value <= turn.now.strftime("%H:%M"):
                day += timedelta(days=1)
            spec["date"] = date or day.isoformat()
            if (spec["date"], value) <= (turn.now.date().isoformat(), turn.now.strftime("%H:%M")):
                return None
        if "days" in spec and re.search("从(?:明天|后天|下周|[0-9])", raw) and date:
            spec["start"] = date
    elif relative:
        n = dates.minutes(relative)
        if n <= 0:
            return None
        future = turn.now + timedelta(minutes=n)
        if condition and future.date() != turn.now.date():
            return None  # "今天" in the condition must not silently move to tomorrow.
        spec = dict(
            event="clock",
            date=future.date().isoformat(),
            time=future.strftime("%H:%M"),
            notBefore=future.timestamp(),
        )
        if condition:
            spec["when"] = condition
    elif "同步" in raw and re.search("失败|出错|异常|没成功|中断", raw):
        spec = dict(event="sync_error")
    elif "同步" in raw and re.search("完成|成功|结束|完了", raw):
        spec = dict(event="sync_ok")
    elif re.search("识别|导入", raw) and re.search("失败|出错|异常|没成功|中断", raw):
        spec = dict(event="import_error")
    elif re.search("专注|计时|番茄钟", raw) and re.search("到|结束|完成|还剩", raw):
        if not focus_alerts.recurring(focus_alerts.CALL.split(raw, maxsplit=1)[0].strip(",")):
            return None
        spec = dict(event="focus")
    else:
        threshold = re.search(
            r"(超过|达到|有|多于|大于|满|至少|累积|积累)(" + dates.NUMBER + ")[份个件项条]", raw
        )
        if threshold:
            spec = dict(
                event="threshold",
                minimum=dates.number(threshold[2]) + int(threshold[1] in ("超过", "多于", "大于")),
                onlyOverdue=bool(re.search("过期|逾期", raw)),
            )
        elif re.search("延期|改期|变动|变化|更新|修改|更改|变了", raw) and "通知" not in re.sub(
            "通知我", "", raw
        ):
            spec = dict(event="changed")
        elif re.search("过期|逾期|超期", raw):
            spec = dict(event="overdue")
        elif re.search("提前|截止|快到期|到期前|将到期|快到时", raw):
            spec = dict(event="deadline", lead=(dates.spans(raw) or [60])[0])
        elif re.search("新发通知|有通知|新通知|延期通知|取消通知|更新通知|收到通知|发布通知", raw):
            spec = dict(event="notice")
            for word, name in [("延期通知", "postpone"), ("取消通知", "cancel"), ("更新通知", "update")]:
                if word in raw:
                    spec["notice"] = name
        elif re.search("已完成|勾选|完成(?:了|后|时|任务|作业|待办)|做完", raw):
            spec = dict(event="completed")
        elif re.search("开始做|变成进行中", raw):
            spec = dict(event="progress")
        elif re.search("移除|删除|取消任务", raw):
            spec = dict(event="removed")
        elif re.search(
            "新增|收到新|有新|新发|新作业|新任务|新待办|新建|导入了|新布置|发了作业|布置了?作业|出现.*(?:任务|作业|待办)",
            raw,
        ):
            spec = dict(event="new")
        if spec:
            courses = selection.course_aliases(turn.tasks)
            names, _ = selection.mentioned(raw, [s for values in courses.values() for s in values])
            if names:
                spec["courseAliases"] = names
            related = re.search(r"(?:出现|有|收到)(?:新)?(?:和|与)(.+?)相关的?(?:任务|作业|待办)", raw)
            if quoted:
                spec["term"] = dates.norm(quoted[0])
            elif related and not names:
                spec["term"] = related[1]
            elif not names:
                prefix = re.search(
                    r"(?:以后|如果|每当|下次|只要|当|一旦|有)(.{1,25}?)(?:有新|有(?:作业|任务|待办)|新发|布置|发了作业|新作业|新增|出现新|有了新)",
                    raw,
                )
                if prefix and prefix[1] not in (
                    "我",
                    "有",
                    "每次",
                    "我一",
                    "收到",
                    "又",
                    "再",
                    "老师",
                    "出现",
                    "一",
                    "任务",
                    "作业",
                    "教学网",
                    "邮箱",
                ):
                    spec["term"] = prefix[1].strip(" ,的")
            if not spec.get("courseAliases") and not spec.get("term"):
                term = re.search(
                    r"(?:有|出现|收到|布置|发来|发布)新(?:的)?(.{1,20}?)(?:任务|作业|通知|待办)", raw
                )
                if term:
                    spec["term"] = term[1]
            if spec.get("term"):
                spec["term"] = (
                    re.sub("^(?:只要|当|如果|以后|一旦|我|的|出现|有|收到|新)+", "", spec["term"])
                    if not quoted
                    else spec["term"]
                )
                if not spec["term"]:
                    spec.pop("term")
            for key in selection.SOURCE_LABELS:
                if key in raw and key != "微信":
                    spec["source"] = key
                    break
    if not spec or spec.get("when") and not conditions.bind(spec, turn.now):
        return None
    if quoted and not spec.get("term") and spec["event"] not in ("clock", "interval"):
        return None
    if spec["event"] in ("overdue", "changed", "deadline", "removed", "completed", "progress"):
        titles = {
            dates.norm(t["title"])
            for t in turn.tasks
            if len(t["title"]) >= 2 and t["title"] not in ("作业", "任务", "待办", "通知", "课程")
        }
        mentioned, _ = selection.mentioned(raw, titles)
        if len(mentioned) == 1 and "term" not in spec:
            spec["term"] = mentioned[0]
        elif len(mentioned) > 1:
            return None
    priority = re.search("([高中低])优先级", raw)
    if priority and spec["event"] not in ("clock", "interval"):
        spec["priority"] = {"高": "high", "中": "medium", "低": "low"}[priority[1]]
        if spec.get("term", "").lstrip("的") == priority[0]:
            spec.pop("term")
    if "没开始" in raw or "未开始" in raw:
        spec["unstarted"] = True
    # An "update" to the weather or a flight delay is outside our task data.
    # Accept an existing target or explicit task language, never an arbitrary predicate.
    if spec["event"] in (
        "new",
        "changed",
        "removed",
        "threshold",
        "progress",
        "completed",
        "deadline",
        "overdue",
    ) and not (
        quoted
        or spec.get("courseAliases")
        or spec.get("source")
        or re.search("任务|作业|待办|ddl|截止|清单|高优先级", raw)
        or any(len(t["title"]) >= 2 and dates.norm(t["title"]) in raw for t in turn.tasks)
    ):
        return None
    return spec


def task_advance(spec, task):
    due = dates.moment(task, end=True)
    if not due:
        return None
    if not dates.deadline(task).get("time"):
        if spec["lead"] % 1440:
            return None
        hour, minute = map(int, spec["dateTime"].split(":"))
        due = due.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return due - timedelta(minutes=spec["lead"])


def bind_deadline(turn, task, lead):
    """A single assignment follows its ID through edits, never all similarly named tasks."""
    from .preferences import brief

    if not reminders_allowed(turn.uid):
        raise turn.error(400, "当前账号不能设置主动提醒。这次没有改动。")
    if not 1 <= lead <= 43200 or task not in open_tasks([task]):
        raise turn.error(400, "请选一个未完成的任务，提前时间在 1 分钟到 30 天之间。这次没有改动。")
    if not dates.deadline(task).get("date"):
        raise turn.error(400, "还需要具体截止日期才能提前提醒。这次没有改动。")
    spec = dict(
        event="deadline",
        taskId=task["id"],
        lead=lead,
        dateTime=push_schedule.read(turn.db, turn.uid)["dateTime"],
    )
    target = task_advance(spec, task)
    if not target:
        raise turn.error(400, "任务只有日期。请补上截止时刻，或改为提前整天提醒。这次没有改动。")
    if target <= turn.now:
        raise turn.error(400, "提前提醒的时间已经过了。这次没有改动，换一个未来的时间吧。")
    turn.begin()
    rows = turn.db.execute("SELECT spec FROM butler_rules WHERE user_id=?", (turn.uid,)).fetchall()
    for row in rows:
        existing = json.loads(row["spec"])
        if existing.get("taskId") == task["id"] and existing.get("lead") == lead:
            return None, "这项任务已经设过相同的提醒。"
    if len(rows) >= 30:
        raise turn.error(400, "已有 30 条提醒，请先清掉不用的规则。这次没有改动。")
    key = token()
    label = f"《{task['title']}》截止前 {brief(lead)}"
    turn.db.execute("INSERT INTO butler_rules VALUES(?,?,?,?,?)", (turn.uid, key, label, encode(spec), "[]"))
    turn.reminder_times.add(target.strftime("%H:%M"))
    when = target.strftime("%Y-%m-%d %H:%M")
    message = f"已设在 {when} 提醒，改期会跟着调。"
    if not turn.prefs["custom"]:
        message = f"已保存提醒时间 {when}。自定义提醒已暂停，恢复后才会提醒。"
    return key, message


def targets(db, uid, tasks, now, spec):
    mode = spec["event"]
    stamp = now.strftime("%H:%M")
    day = now.date().isoformat()
    if mode == "class":
        import timetable

        matches = {}
        for meeting in timetable.occurrences(
            timetable.read(db, uid)["value"], now.date(), now.date() + timedelta(days=1)
        ):
            if (
                meeting["kind"] != "class"
                or spec.get("date")
                and meeting["date"] != spec["date"]
                or spec.get("term")
                and spec["term"] not in dates.norm(meeting["title"])
            ):
                continue
            start = datetime.fromisoformat(meeting["date"] + "T" + meeting["startTime"]).replace(tzinfo=TZ)
            if 0 < (start - now).total_seconds() <= spec["lead"] * 60:
                matches[meeting["id"]] = meeting
        return matches
    if mode == "inactive":
        since = datetime.fromisoformat(spec["since"]).date()
        inactive_days = spec["days"]
        return (
            {"inactive": None}
            if ((now.date() - since).days >= inactive_days and inactive(db, uid, now, inactive_days))
            else {}
        )
    if mode == "clock":
        # A timed condition is sampled once when the clock first becomes due.
        # Returning the same key on later ticks prevents a 21:00 check that
        # was false from firing at 23:00 when new homework arrives.
        if "date" in spec:
            when = datetime.fromisoformat(spec["date"] + "T" + spec["time"]).replace(tzinfo=TZ)
            if now.timestamp() < spec.get("notBefore", 0):
                return {}
            return {spec["date"]: None} if when <= now < when + timedelta(hours=24) else {}
        return (
            {day: None}
            if day >= spec.get("start", "") and stamp >= spec["time"] and now.weekday() in spec["days"]
            else {}
        )
    if mode == "interval":
        elapsed = int((now.timestamp() - spec["anchor"]) // (spec["minutes"] * 60))
        return {str(elapsed): None} if elapsed > 0 else {}
    if mode in ("sync_error", "sync_ok"):
        last = sources.latest_check(db, uid)
        if last and (
            last.get("state") in sources.REPORT_FAILURES
            if mode == "sync_error"
            else last.get("state") == "succeeded"
        ):
            return {last["run_id"]: None}
        return {}
    if mode == "import_error":
        return {
            key: None
            for _, key, _, _, state, *_ in sources.recent(db, uid)
            if state in sources.REPORT_FAILURES
        }
    if mode == "focus":
        timer, _ = workspace(db, uid, "focus", {})
        end = timer.get("endsAt", 0)
        return (
            {str(end): None}
            if end and (not timer.get("remaining") or timer.get("running") and end <= now.timestamp() * 1000)
            else {}
        )
    hits = {}
    for task in tasks:
        if spec.get("taskId") and spec["taskId"] != task["id"]:
            continue
        if spec.get("priority") and task.get("priority") != spec["priority"]:
            continue
        if spec.get("courseAliases") and not selection.aliases(task.get("course") or "").intersection(
            spec["courseAliases"]
        ):
            continue
        if spec.get("term") and spec["term"] not in dates.norm((task.get("course") or "") + task["title"]):
            continue
        if spec.get("source") and not re.search(
            selection.SOURCE_LABELS[spec["source"]], dates.norm(task.get("source"))
        ):
            continue
        if spec.get("unstarted") and task.get("status") != "not_started":
            continue
        if mode == "removed":
            if task.get("recycleBin"):
                hits[task["id"]] = task
            continue
        if task.get("recycleBin") or task.get("status") == "cancelled":
            continue
        if (mode == "notice") != (task.get("content_type") == "notice"):
            continue
        if (
            mode == "notice"
            and spec.get("notice")
            and not any(
                h.get("noticeType") == spec["notice"]
                for h in task.get("recognitionHistory") or []
                if isinstance(h, dict)
            )
        ):
            continue
        if mode == "completed" and task.get("status") != "completed":
            continue
        if mode == "progress" and task.get("status") != "in_progress":
            continue
        key = task["id"]
        if mode in ("overdue", "deadline", "threshold"):
            if task.get("status") == "completed":
                continue
            if mode == "overdue" or spec.get("onlyOverdue"):
                if not dates.overdue(task, now):
                    continue
            elif mode == "deadline":
                due = dates.moment(task, end=True)
                if spec.get("taskId"):
                    when = task_advance(spec, task)
                    if not when or not when <= now < due:
                        continue
                elif not due or not 0 < (due - now).total_seconds() <= spec["lead"] * 60:
                    continue
            key += ":" + digest(task.get("due"))
        if mode == "changed":
            key += ":" + digest([task.get(k) for k in ("due", "title", "course", "description")])
        hits[key] = task
    if mode == "threshold":
        return {"reached": None} if len(hits) >= spec["minimum"] else {}
    return hits


def rule_key(value):
    """Match the described time and content independent of Chinese or Arabic numerals."""

    # Retain the boundary in "2026-12-16 07:40" while parsing the clock.
    def display(match):
        try:
            return dates.parse_clock(match)
        except (ValueError, OverflowError):
            return match[0]  # A course title or user's note can also look like a clock.

    text = separate_clock(dates.normalize(value))
    if re.search("每晚|每夜", text):
        text = re.sub("每晚|每夜", "每天晚上", text)
    text = dates.norm(re.sub(dates.CLOCK, display, text))
    return re.sub(
        "以后|在|自定义|提醒我|通知我|到时|告诉我|这条|那条|的|跟我说|规则|提醒|订阅|[，,。!《》“”]", "", text
    )


def finish_rule(db, uid, key):
    """A spent one-shot no longer has an action to undo. Leave any queued delivery intact."""
    db.execute("DELETE FROM butler_rules WHERE user_id=? AND id=?", (uid, key))
    db.execute(
        """UPDATE butler_messages SET inverse=NULL WHERE user_id=? AND inverse IS NOT NULL
                  AND json_extract(inverse,'$.kind')='rule' AND json_extract(inverse,'$.remove')=?""",
        (uid, key),
    )
    db.execute(
        """UPDATE butler_messages SET inverse=NULL WHERE user_id=? AND inverse IS NOT NULL
           AND json_type(inverse,'$.series')='array' AND NOT EXISTS (
             SELECT 1 FROM json_each(inverse,'$.series') batch JOIN butler_rules r ON r.id=batch.value
             WHERE r.user_id=butler_messages.user_id)""",
        (uid,),
    )
    db.execute("UPDATE butler_accounts SET revision=? WHERE user_id=?", (token(), uid))


def resume_rules(turn):
    """Advance paused subscriptions to the current state without replaying missed events."""
    rows = turn.db.execute("SELECT * FROM butler_rules WHERE user_id=?", (turn.uid,)).fetchall()
    for rule in rows:
        spec = json.loads(rule["spec"])
        if "focusVersion" in spec:
            if focus_alerts.trigger(turn.db, turn.uid, spec, turn.now.timestamp()) is not None:
                finish_rule(turn.db, turn.uid, rule["id"])
            continue
        now = targets(turn.db, turn.uid, turn.tasks, turn.now, spec)
        if spec.get("date") and (now or spec["date"] < turn.now.date().isoformat()):
            finish_rule(turn.db, turn.uid, rule["id"])
        else:
            turn.db.execute(
                "UPDATE butler_rules SET checkpoint=? WHERE user_id=? AND id=?",
                (encode(list(now)), turn.uid, rule["id"]),
            )


def class_sessions(turn, spec):
    import timetable

    tables = timetable.read(turn.db, turn.uid)["value"]
    day = datetime.fromisoformat(spec["date"]).date() if spec.get("date") else turn.now.date()
    until = (
        day if "date" in spec else max([day] + [datetime.fromisoformat(t["lastDate"]).date() for t in tables])
    )
    return sorted(
        (
            m
            for m in timetable.occurrences(tables, day, until)
            if m["kind"] == "class"
            and spec.get("term", "") in dates.norm(m["title"])
            and (m["date"], m["startTime"]) > (turn.now.date().isoformat(), turn.now.strftime("%H:%M"))
        ),
        key=lambda m: (m["date"], m["startTime"]),
    )


def clock_label(spec):
    if "date" in spec:
        return spec["date"]
    if len(spec["days"]) == 7:
        return "每天"
    return "周" + "、".join("一二三四五六日"[d] for d in spec["days"])


def proposed_label(spec, original):
    # If "明晚" was changed to 08:00, the saved rule must not still say "明晚".
    label = clock_label(spec) + " " + spec["time"]
    if spec.get("when"):
        label += " " + conditions.describe(spec["when"], on=spec.get("date"))
    if spec.get("when", {}).get("report"):
        return label
    note = alarm_series.message(original)
    if note:
        label += ("才提醒我" if spec.get("when") else " 提醒我") + note
    return label


def ask_clock(turn, plan):
    raw = plan["text"]
    if len(raw) > 200 or not alarm_series.CALL.search(raw):
        return None
    prepared = conditions.add_clock(raw, turn.now, push_schedule.read(turn.db, turn.uid)["dateTime"])
    if not prepared:
        return None
    head, period, conditional = prepared
    if not head:
        return reply("今天这个时段没有剩余的整分钟了。请给一个新的日期和时间，暂时没有设置。", "ask")
    spec = subscription(turn, head)
    if not spec or spec["event"] != "clock" or bool(spec.get("when")) != conditional:
        return reply("日期或条件还不够明确，请告诉我在哪一天、几点、满足什么条件时提醒你。", "ask")
    label = plan.get("label") or turn.text
    when = clock_label(spec) + " " + spec["time"]
    message = f"在 {when} 提醒你吗？"
    if conditional:
        criterion = conditions.describe(spec["when"], on=spec.get("date"))
        message = f"如果{criterion}，在 {when} 提醒你吗？"
    return turn.ask(
        message + "也可以直接告诉我具体几点。",
        dict(op="reminder_time", action=dict(plan, proposedClock=spec, label=label, period=period)),
        details=[label],
    )


def same_rule(row, spec, label):
    if encode(spec) != row["spec"]:
        return False
    if label == row["label"]:
        return True
    if spec["event"] != "clock":
        return False
    return dates.normalize(alarm_series.message(label)) == dates.normalize(alarm_series.message(row["label"]))


def manage(turn, plan):
    op = plan["op"]
    rows = turn.db.execute(
        "SELECT * FROM butler_rules WHERE user_id=? ORDER BY rowid", (turn.uid,)
    ).fetchall()
    if op == "rules":
        query = rule_key(plan["query"]) if plan.get("query") else ""
        if query:
            rows = [row for row in rows if query in rule_key(row["label"])]
        turn.show_list("rules", [r["id"] for r in rows])
        status = "" if turn.prefs["custom"] else "目前已暂停，可回复“恢复自定义提醒”。"
        return reply(
            (
                f"与“{plan['query']}”相关的自定义提醒有 {len(rows)} 条。"
                if query
                else f"现在有 {len(rows)} 条自定义提醒。"
            )
            + status,
            details=[f"{i}. {r['label']}" for i, r in enumerate(rows, 1)],
            links=[dict(target="butler", label="管理提醒")],
            suggestions=SAMPLES[:2] if not rows else ["取消第1条提醒"],
        )
    if op == "unwatch":
        key = plan.get("id")
        if not key and plan.get("index"):
            displayed = turn.displayed("rules")
            if 1 <= plan["index"] <= len(displayed):
                key = displayed[plan["index"] - 1]
            elif len(rows) == 1 and plan["index"] == 1 and not displayed:
                key = rows[0]["id"]
        if not key and plan.get("query"):
            query = rule_key(plan["query"])
            hits = [r for r in rows if query and query in rule_key(r["label"])]
            if not hits and rows:
                hits = alarm_edits.matches(turn, plan["query"], rows)
            if len(hits) == 1:
                return turn.ask("取消“" + hits[0]["label"] + "”吗？", dict(op="unwatch", id=hits[0]["id"]))
            if len(hits) > 1:
                turn.show_list("rules", [r["id"] for r in hits])
                return reply(
                    "有几条都符合，要取消哪一条？",
                    "ask",
                    details=[f"{i}. {r['label']}" for i, r in enumerate(hits, 1)],
                    suggestions=[f"取消第{i}条提醒" for i in range(1, min(3, len(hits)) + 1)] + ["取消"],
                )
        row = next((r for r in rows if r["id"] == key), None)
        if not row:
            result = manage(turn, dict(op="rules"))
            result["text"] = "没找到对应的提醒，没有取消或新增。" + result["text"]
            return result
        turn.begin()
        turn.db.execute("DELETE FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, key))
        turn.db.execute("DELETE FROM butler_outbox WHERE user_id=? AND purpose=?", (turn.uid, "rule:" + key))
        turn.inverse = dict(kind="rule", restore=dict(row))
        return reply("已取消“" + row["label"] + "”。", "done", changed=["rules"])
    if not reminders_allowed(turn.uid):
        return reply("测试站仅向指定的体验账号发送提醒。当前账号还没有开启。", "guide")
    if "lessonVersion" in plan and version(turn.db, turn.uid, "timetable") != plan["lessonVersion"]:
        return reply("课表已经变化，没有保存。请重新查一下这节课。", "ask")
    prior = None
    if "replaceRule" in plan:
        prior = next((r for r in rows if r["id"] == plan["replaceRule"]), None)
        if not prior or alarm_edits.expired(json.loads(prior["spec"]), turn.now):
            return reply("原提醒已取消或时间已到，没有修改。", "ask")
        replacement = plan["proposedClock"]
        if "lessonVersion" in plan and not condition_result(
            turn.db,
            turn.uid,
            turn.tasks,
            alarm_edits.local(replacement["date"], replacement["time"]),
            replacement["when"],
        ):
            return reply("课表里的这节课已经变化，请重新查课。原提醒没有修改。", "ask")
        rows = [r for r in rows if r["id"] != prior["id"]]
    batch = alarm_series.prepare(turn, plan, rows, channel_notice)
    if batch:
        if "kind" in batch:
            return batch
        plan = batch
    plan = dict(plan, text=reminder_date(plan["text"], turn.now))
    if not plan.get("proposedClock") and not plan.get("day"):
        prompt = ask_clock(turn, plan)
        if prompt:
            return prompt
    spec = plan.get("proposedClock") or subscription(turn, nudges.alarm_prefix(plan["text"]))
    if (
        plan.get("proposedClock")
        and spec.get("date")
        and (spec["date"], spec["time"]) <= (turn.now.date().isoformat(), turn.now.strftime("%H:%M"))
    ):
        return reply("原来提议的时刻已经过去了。这次没有保存，请重选日期和时间。", "ask")
    if spec and spec["event"] == "clock" and plan.get("day"):
        spec["date"] = plan["day"]
        if (spec["date"], spec["time"]) <= (turn.now.date().isoformat(), turn.now.strftime("%H:%M")):
            return reply("这个时刻已过，换个未来的时间吧。", "ask")
    if not spec or len(plan["text"]) > 200:
        return reply(
            "这个条件我还不能可靠判断。可以按时间、任务变化、专注结束或导入结果来提醒。",
            "ask",
            suggestions=SAMPLES,
        )
    label = plan.get("label") or plan.get("description") or turn.text
    if "lessonVersion" in plan:
        lesson = spec["when"]
        label = f"{spec['date']} {spec['time']}　《{lesson['course']}》课前提醒"
        if lesson["note"]:
            label += " · " + lesson["note"]
    elif plan.get("proposedClock"):
        label = proposed_label(spec, label)
    elif plan.get("day"):
        label = f"{spec['time']}　{label}"
    if (
        spec.get("date")
        and spec.get("notBefore")
        and spec["date"] != turn.now.date().isoformat()
        and re.search(r"今天|明天|后天|今晚|明晚|明早|昨天", alarm_series.message(label))
    ):
        spec["createdDay"] = turn.now.strftime("%m月%d日")
    if any(same_rule(r, spec, label) for r in rows):
        return reply(
            "已有相同提醒，原来的也保留了。" if prior else "这条提醒已经记下了。",
            suggestions=["查看提醒规则"],
        )
    if len(rows) >= 30:
        return reply(
            "已经有 30 条提醒了。请先清掉不用的规则。", links=[dict(target="butler", label="管理提醒")]
        )
    if spec["event"] == "class":
        if (
            "date" not in spec
            and not plan.get("classConfirmed")
            and not re.search("每|以后|今后|所有", plan["text"])
        ):
            from .preferences import brief

            name = f"《{spec['term']}》" if spec.get("term") else ""
            return turn.ask(
                f"要在每次{name}上课前 {brief(spec['lead'])}提醒你吗？只提醒一次的话，请说日期或先查课表。",
                dict(plan, classConfirmed=True),
            )
        matches = class_sessions(turn, spec)
        if "date" in spec and not matches:
            return reply(
                spec["date"] + " 的课表里没有符合条件的待上课程，没有设提醒。可以先导入课表或换一个日期。",
                "ask",
                links=[dict(target="timetable", label="查看课表")],
            )
    turn.begin()
    key = token()
    initial = targets(turn.db, turn.uid, turn.tasks, turn.now, spec)
    if spec["event"] in ("class", "deadline"):
        # Include a class or deadline already inside the requested lead time.
        initial = {}
    turn.db.execute(
        "INSERT INTO butler_rules VALUES(?,?,?,?,?)",
        (turn.uid, key, label, encode(spec), encode(list(initial))),
    )
    turn.inverse = dict(kind="rule", remove=key)
    if prior:
        turn.db.execute("DELETE FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, prior["id"]))
        turn.db.execute(
            "DELETE FROM butler_outbox WHERE user_id=? AND purpose=?", (turn.uid, "rule:" + prior["id"])
        )
        turn.inverse["restore"] = dict(prior)
    msg = "记下了，满足条件就告诉你。"
    if spec["event"] == "deadline":
        from .preferences import brief

        scope = "、".join(spec.get("courseAliases", []))
        if spec.get("source"):
            scope += "来自" + spec["source"] + "的"
        if spec.get("priority"):
            scope += {"high": "高", "medium": "中", "low": "低"}[spec["priority"]] + "优先级"
        if spec.get("term"):
            scope += "含“" + spec["term"] + "”的"
        msg = f"已设自定义提醒，{scope}任务截止前 {brief(spec['lead'])}" + (
            "还没开始就提醒你。" if spec.get("unstarted") else "提醒你。"
        )
    if spec["event"] == "class":
        from .preferences import brief

        title = f"《{spec['term']}》" if spec.get("term") else ""
        msg = f"已设为每次{title}上课前 {brief(spec['lead'])}提醒你。"
        if matches:
            first = matches[0]
            if "date" in spec:
                msg = f"只在 {first['date']} {first['startTime']}《{first['title']}》上课前 {brief(spec['lead'])}提醒你。"
            else:
                msg += f"下一节是 {first['date']} {first['startTime']}《{first['title']}》。"
        else:
            msg += "当前课表里没有匹配的课，等有课后才会提醒。"
    if spec["event"] == "focus":
        msg = "已设为每轮专注结束时提醒你。"
    if spec["event"] == "inactive":
        msg = f"从今天起，连续 {spec['days']} 天没有专注记录时提醒你。"
    if spec["event"] == "interval":
        from .preferences import brief

        msg = f"记下了，每隔 {brief(spec['minutes'])} 提醒你。"
    reminder_label = None
    details = [label]
    condition = spec.get("when")
    if condition:
        note = condition.get("note", conditions.reminder_note(label))
        details = [note] if note else []
    if spec["event"] == "clock":
        prefix = clock_label(spec)
        turn.reminder_times.add(spec["time"])
        criterion = ""
        if condition:
            criterion = conditions.describe(condition, on=spec.get("date"))
            msg = f"如果{criterion}，我会在 {prefix} {spec['time']} 提醒你。"
            if condition.get("report"):
                msg = f"{prefix} {spec['time']} 告诉你{criterion}，没有安排也会说一声。"
            if condition.get("beforeStart"):
                day = "前一天" if condition["offset"] else "当天"
                msg = f"每次有早八，我会在{day} {spec['time']} 提醒你{note}。"
            if condition.get("meetingId"):
                msg = f"只提醒一次，{prefix} {spec['time']} 提醒你。{criterion}。"
            if (
                condition["kind"] in ("class", "exam")
                and not workspace(turn.db, turn.uid, "timetable", [])[0]
            ):
                msg += "请先导入课表。"
        else:
            msg = f"记下了，{prefix} {spec['time']} 提醒你。"
        # Keep the subject and the saved time together in narrow quote previews.
        # The first sentence can be identical for two classes or mention the old time.
        subject = note if condition else alarm_series.message(label)
        parts = [f"{prefix} {spec['time']}", subject, criterion]
        reminder_label = " · ".join(part for part in parts if part)
    if prior and not spec.get("when", {}).get("beforeStart"):
        msg = f"已把“{prior['label']}”改到{clock_label(spec)} {spec['time']}。"
    elif prior:
        msg = f"原来是 {json.loads(prior['spec'])['time']}。现在" + msg
    msg, links = channel_notice(turn, plan, msg)
    if spec.get("when", {}).get("kind") in ("class", "exam"):
        links.append(dict(target="timetable", label="查看课表"))
    return reply(
        msg,
        "done",
        reminderLabel=reminder_label,
        details=details,
        changed=["rules"],
        links=links,
        suggestions=["查看提醒规则"],
    )


def channel_notice(turn, plan, msg):
    links = []
    if not turn.prefs["custom"]:
        msg += "自定义提醒现在暂停中。回复“恢复自定义提醒”后才会提醒你。"
        links.append(dict(target="butler", label="管理提醒"))
    elif "微信" in re.sub(selection.QUOTED, "", plan["text"]):
        from . import weixin

        state = weixin.status(turn.db, turn.uid)
        if not turn.prefs["wechat"]:
            msg += "微信主动提醒已关闭，暂时只在网页提醒。"
            links.append(dict(target="butler", label="管理微信提醒"))
        elif not delivery.enabled(turn.prefs, "custom"):
            msg += "这类提醒没有勾选同时发到微信，暂时只在网页提醒。"
            links.append(dict(target="butler", label="管理微信提醒"))
        elif state["status"] != "connected":
            msg += (
                "这里还没开启微信直聊，先在网页提醒。"
                if not state["enabled"]
                else "微信尚未连通，先在网页提醒。"
            )
            links.append(dict(target="wechat", label="查看微信直聊"))
    return msg, links


def undo(turn, inverse):
    turn.begin()
    if "series" in inverse:
        return alarm_series.undo(turn, inverse["series"])
    if "remove" in inverse:
        if not turn.db.execute(
            "DELETE FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, inverse["remove"])
        ).rowcount:
            raise turn.error(409, "提醒已取消或已经触发。")
        turn.db.execute(
            "DELETE FROM butler_outbox WHERE user_id=? AND purpose=?", (turn.uid, "rule:" + inverse["remove"])
        )
    if "restore" in inverse:
        row = inverse["restore"]
        if (
            turn.db.execute("SELECT count(*) FROM butler_rules WHERE user_id=?", (turn.uid,)).fetchone()[0]
            >= 30
        ):
            raise turn.error(409, "已有 30 条提醒，无法恢复。请先清掉不用的规则。")
        spec = json.loads(row["spec"])
        current = turn.db.execute("SELECT label,spec FROM butler_rules WHERE user_id=?", (turn.uid,))
        if any(same_rule(other, spec, row["label"]) for other in current):
            raise turn.error(409, "已经有相同的提醒，没有重复恢复。")
        if alarm_edits.expired(spec, turn.now):
            raise turn.error(409, "原来的提醒时间已经过去，不能恢复。")
        if spec.get("when", {}).get("meetingId") and not condition_result(
            turn.db, turn.uid, turn.tasks, alarm_edits.local(spec["date"], spec["time"]), spec["when"]
        ):
            raise turn.error(409, "原来的课程已经变化，不能恢复这条提醒。")
        if (
            "focusVersion" in spec
            and focus_alerts.trigger(turn.db, turn.uid, spec, turn.now.timestamp()) is not None
        ):
            raise turn.error(409, "原来那轮专注已经结束或有变化，不能把提醒恢复到另一轮。")
        if spec.get("untilTask") and (
            turn.now.timestamp() >= spec["notBefore"]
            or not any(t["id"] == spec["untilTask"] for t in open_tasks(turn.tasks))
        ):
            raise turn.error(409, "提醒时间已过或任务已不在待办里，不能恢复这次提醒。")
        if spec.get("taskId") and not any(
            t["id"] == spec["taskId"] and not dates.overdue(t, turn.now) for t in open_tasks(turn.tasks)
        ):
            raise turn.error(409, "原来的任务已经变化，无法恢复这条提醒。")
        turn.db.execute(
            "INSERT INTO butler_rules VALUES(?,?,?,?,?)",
            (turn.uid, row["id"], row["label"], row["spec"], row["checkpoint"]),
        )
        if spec["event"] == "clock":
            turn.reminder_times.add(spec["time"])
            return reply(
                f"已撤回这次改动。提醒恢复到{clock_label(spec)} {spec['time']}。",
                "done",
                details=[row["label"]],
                changed=["rules"],
            )
    if inverse.get("focusAlert"):
        return reply("已撤回本轮提醒，计时状态不变。", "done", changed=["rules"])
    return reply("已撤回提醒规则的改动。", "done", changed=["rules"])


def tick(db, uid, *, opened=False, now=None, force=False):
    now = now or datetime.now(TZ)
    row = account(db, uid)
    stamp = now.timestamp()
    refresh = opened and stamp - row["last_open"] >= 60
    if not force and not refresh and stamp - row["last_tick"] < 20:
        if db.execute("SELECT 1 FROM butler_jobs WHERE user_id=?", (uid,)).fetchone():
            sources.collect(db, uid, now=now)
        return
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    row = account(db, uid)
    prefs = preferences(row)
    day = now.date().isoformat()
    clock = now.strftime("%H:%M")
    db.execute(
        "UPDATE butler_accounts SET last_tick=?,last_open=? WHERE user_id=?",
        (stamp, stamp if opened else row["last_open"], uid),
    )
    sources.collect(db, uid, now=now)
    if not reminders_allowed(uid):
        prune(db, uid)
        return
    tasks = task_operations.workspace(db, uid)["value"]
    pending = selection.sorted_rows(open_tasks(tasks))
    address = (prefs["address"] + "，") if prefs["address"] else ""

    quiet = muted(prefs, now)

    def once(key):
        return bool(db.execute("INSERT OR IGNORE INTO butler_seen VALUES(?,?,?)", (uid, key, stamp)).rowcount)

    def notify(
        text,
        rows=(),
        suggestions=(),
        details=(),
        expires=None,
        links=None,
        gesture="announce",
        purpose="tips",
        reminder_time=None,
        condition=None,
    ):
        payload = reply(
            address + text,
            "event",
            gesture=gesture,
            reminderTime=reminder_time,
            items=list(map(item, rows[:8])),
            suggestions=list(suggestions),
            details=list(details),
            links=links,
        )
        if quiet:
            payload["silent"] = True
        save_message(
            db,
            uid,
            "system",
            payload,
            send=delivery.enabled(prefs, purpose) and not quiet,
            expires=expires,
            purpose=purpose,
            condition=condition,
        )

    def sync_notice(key, purpose):
        result = sources.teaching_report(db, uid, key)
        if result:
            notify(
                result["text"],
                details=result.get("details", []),
                suggestions=result.get("suggestions", []),
                links=result["links"],
                gesture=result["gesture"],
                purpose=purpose,
            )
        return bool(result)

    alerted = set()
    reminded = set()
    live_tasks = {t["id"]: t for t in tasks}
    # Use the order visible in the user's rule list, not random primary keys.
    for rule in db.execute("SELECT * FROM butler_rules WHERE user_id=? ORDER BY rowid", (uid,)).fetchall():
        spec = json.loads(rule["spec"])
        if "focusVersion" in spec:
            expires = focus_alerts.trigger(db, uid, spec, stamp)
            if expires is not None:
                if prefs["custom"] and expires:
                    early = bool(spec.get("beforeEnd"))
                    prefix = f"本轮专注进入最后 {spec['beforeEnd']} 分钟了，" if early else "这轮专注结束了，"
                    notify(
                        prefix + "记得" + spec["content"] + "。",
                        gesture="remind" if early else "stretch",
                        purpose="rule:" + rule["id"],
                        expires=expires,
                        links=[dict(target="focus", label="查看计时")],
                    )
                finish_rule(db, uid, rule["id"])
            continue
        if spec["event"] == "focus":
            current = targets(db, uid, tasks, now, spec)
            due = focus_alerts.recurring_due(db, uid, rule, current, stamp)
            if prefs["custom"] and due:
                note = focus_alerts.CALL.split(rule["label"], maxsplit=1)
                content = note[1].strip(" ,，。") if len(note) == 2 else ""
                summary = "这轮专注结束了" if len(due) == 1 else f"刚结束了 {len(due)} 轮专注"
                notify(
                    summary + ("，记得" + content if content else "") + "。",
                    gesture="stretch",
                    purpose="rule:" + rule["id"],
                    expires=due[-1] + 3600,
                    links=[dict(target="focus", label="查看计时")],
                )
            continue
        follow = spec.get("untilTask")
        if spec.get("taskId") or follow:
            linked = live_tasks.get(follow or spec.get("taskId"))
            if follow:
                stale = not linked or not open_tasks([linked]) or stamp >= spec["notBefore"] + 3600
            else:
                stale = not linked or dates.overdue(linked, now)
            if stale:
                finish_rule(db, uid, rule["id"])
                db.execute(
                    "DELETE FROM butler_outbox WHERE user_id=? AND purpose=?", (uid, "rule:" + rule["id"])
                )
                continue
            from .preferences import brief

            label = (
                nudges.label(linked, spec) if follow else f"《{linked['title']}》截止前 {brief(spec['lead'])}"
            )
            if label != rule["label"]:
                db.execute(
                    "UPDATE butler_rules SET label=? WHERE user_id=? AND id=?", (label, uid, rule["id"])
                )
                db.execute("UPDATE butler_accounts SET revision=? WHERE user_id=?", (token(), uid))
                rule = dict(rule, label=label)
        past = set(json.loads(rule["checkpoint"]))
        hits = targets(db, uid, tasks, now, spec)
        if "date" in spec and spec["date"] < (now.date() - timedelta(days=1)).isoformat():
            finish_rule(db, uid, rule["id"])
            continue
        if not prefs["custom"]:
            continue
        if spec.get("when") and spec.get("date", day) < day:
            finish_rule(db, uid, rule["id"])
            continue
        if hits.keys() == past:
            continue
        fresh = hits.keys() - past
        context = {}
        if fresh and spec.get("when"):
            context = condition_result(db, uid, tasks, now, spec["when"])
            if context is None:
                if "date" in spec:
                    finish_rule(db, uid, rule["id"])
                    continue
                fresh = set()
        if fresh and spec["event"] in ("sync_ok", "sync_error", "import_error"):
            fresh = {key for key in fresh if sources.claim_result(db, uid, key, stamp)}
            if len(fresh) == 1 and sync_notice(next(iter(fresh)), "rule:" + rule["id"]):
                fresh = set()
        # A clock rule notifies at most once per civil day.
        if spec["event"] == "clock" and fresh and not once("clock:" + rule["id"] + ":" + day):
            fresh = set()
        if spec["event"] == "changed":
            old = {key.rsplit(":", 1)[0] for key in past}
            fresh = {key for key in fresh if key.rsplit(":", 1)[0] in old}
        if fresh:
            targets_now = [obj for key, obj in hits.items() if key in fresh and obj]
            event = spec["event"]
            alerted.add(event)
            if event == "class":
                from .agenda import line

                upcoming = sorted(targets_now, key=lambda m: (m["date"], m["startTime"]))
                first = upcoming[0]
                start = datetime.fromisoformat(first["date"] + "T" + first["startTime"]).replace(tzinfo=TZ)
                place = ("，在" + first["location"]) if first.get("location") else ""
                note = conditions.reminder_note(rule["label"])
                extra = "记得" + note + "。" if note else ""
                notify(
                    f"《{first['title']}》{first['startTime']} 上课{place}。" + extra,
                    details=[line(r) for r in upcoming[1:]],
                    gesture="remind",
                    purpose="rule:" + rule["id"],
                    expires=start.timestamp(),
                    links=[dict(target="calendar", label="查看日历", date=first["date"])],
                )
                if "date" in spec:
                    finish_rule(db, uid, rule["id"])
                else:
                    db.execute(
                        "UPDATE butler_rules SET checkpoint=? WHERE user_id=? AND id=?",
                        (encode(list(hits)), uid, rule["id"]),
                    )
                continue
            details = [rule["label"]]
            if event in ("clock", "interval"):
                # Show the actual reminder in the collapsed bubble and in Weixin previews.
                note = alarm_series.message(rule["label"])
                hint = "到时间了，" + note + "。" if note else "到时间了。"
                if note and spec.get("createdDay"):
                    hint = f"你在{spec['createdDay']}留的提醒：“{note}”。"
                if spec.get("when"):
                    hint = conditions.notification(spec["when"], rule["label"], room=context.get("room"))
                    if spec["when"].get("report"):
                        hint = context["headline"]
                    details = context.get("details", [])
                elif note:
                    details = []
                if spec.get("sequence"):
                    index, total = spec["sequence"]
                    hint = f"第 {index}/{total} 次提醒 · " + hint
            else:
                hint = CHANGES[event] + "。"
            action = "remind" if event in ("clock", "interval", "deadline", "overdue") else "announce"
            if event in ("sync_error", "import_error"):
                action = "explain"
            tips = ["重试失败项"] if event in ("sync_error", "import_error") else []
            expires = None
            if event == "interval":
                # Do not flush hours of missed recurring nudges on reconnect.
                expires = stamp + min(spec["minutes"] * 60, 3600)
            if event == "clock":
                expires = stamp + 3600
                if spec.get("when"):
                    # The relative day in “今天有课” must still mean the same thing on retry.
                    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                    expires = min(expires, midnight.timestamp())
            if follow:
                targets_now = [] if linked["id"] in reminded else [linked]
                hint = (
                    f"该接着做《{linked['title']}》了。"
                    if linked.get("status") == "in_progress"
                    else f"记得做《{linked['title']}》。"
                )
                details = []
                tips = ["开始专注", "10 分钟后再提醒我"]
                expires = spec["notBefore"] + 3600
                reminded.add(linked["id"])
            if event == "deadline":
                targets_now = [t for t in targets_now if t["id"] not in reminded]
                reminded.update(t["id"] for t in targets_now)
                if targets_now:
                    tips = ["开始专注"]
                    expires = min(dates.moment(t, end=True).timestamp() for t in targets_now)
                    if len(targets_now) == 1 and expires > stamp + 600:
                        tips.append("10 分钟后再提醒我")
            if (event != "deadline" and not follow) or targets_now:
                notify(
                    hint,
                    context.get("rows", targets_now),
                    details=details,
                    gesture=action,
                    links=context.get("links"),
                    suggestions=context.get("suggestions", tips),
                    reminder_time=spec["time"] if event == "clock" else None,
                    condition={k: v for k, v in spec["when"].items() if k != "note"}
                    if spec.get("when")
                    else None,
                    expires=expires,
                    purpose="rule:" + rule["id"],
                )
            if "date" in spec:
                finish_rule(db, uid, rule["id"])
                continue
        db.execute(
            "UPDATE butler_rules SET checkpoint=? WHERE user_id=? AND id=?",
            (encode(list(hits)), uid, rule["id"]),
        )

    if prefs["deadline"]:
        schedule = push_schedule.read(db, uid)
        imminent = []
        for t in pending:
            if t.get("status") not in ("not_started", "todo") or any(
                isinstance(s, dict) and s.get("status") == "completed" for s in t.get("subtasks") or []
            ):
                continue
            for window in push_schedule.windows(dict(t, due=dates.deadline(t)), schedule):
                if window.start <= stamp < window.end and once("due:" + t["id"] + ":" + window.key):
                    if t["id"] not in reminded:
                        imminent.append((t, window.end))
        if imminent:
            first = imminent[0][0]
            name = f"《{first['title']}》" if len(imminent) == 1 else f"有 {len(imminent)} 项任务"
            notify(
                f"{name}快截止了，进度还是未开始。",
                [t for t, end in imminent],
                ["看看近期任务", "开始专注"]
                + (["10 分钟后再提醒我"] if len(imminent) == 1 and imminent[0][1] > stamp + 600 else []),
                gesture="remind",
                expires=min(end for t, end in imminent),
                purpose="deadline",
            )
    today = [t for t in pending if dates.deadline(t).get("date") == day]
    overdue = [t for t in pending if dates.overdue(t, now)]
    # Never send a morning brief late at night or a stale recap next morning.
    evening = clock >= prefs["eveningAt"]
    if evening and prefs["evening"] and once("pm:" + day):
        finished = [
            t
            for t in tasks
            if t.get("status") == "completed"
            and not t.get("recycleBin")
            and t.get("content_type") != "notice"
            and str(t.get("completedAt", ""))[:10] == day
        ]
        slots = agenda.calendar_rows(db, uid, pending, now.date(), now.date(), study_only=True)
        groups = agenda.open_studies(slots)
        remaining = agenda.day_tasks(today, groups)
        if finished or remaining:
            text = f"今天做完了 {len(finished)} 件事。"
            if today:
                text += f"还有 {len(today)} 项今天截止。"
            if len(remaining) > len(today):
                text += f"另有 {len(remaining) - len(today)} 项今天排过学习时间，任务还没勾完。"
            elif not today:
                text += "今天到期的都处理好了。"
            options = ["今天未完成的任务", "把今天截止且未完成的都改到明天"] if today else ["明天要做什么"]
            if groups:
                options.append("明天有哪些空档")
            notify(
                text,
                remaining,
                options,
                purpose="evening",
                expires=(now + timedelta(days=1)).replace(hour=0, minute=0, second=0).timestamp(),
            )
    elif not evening and prefs["morning"] and clock >= prefs["morningAt"] and once("am:" + day):
        schedule = [
            r for r in agenda.calendar_rows(db, uid, tasks, now.date(), now.date()) if not r.get("done")
        ]
        groups = agenda.open_studies(schedule)
        work = agenda.day_tasks(today, groups)
        if today or overdue or schedule:
            text = (
                f"今天有 {len(work)} 项待办，其中 {len(today)} 项截止"
                if groups
                else (f"今天有 {len(today)} 项任务截止" if today else "今天没有新截止")
            )
            lessons = sum(r["kind"] != "study" for r in schedule)
            if lessons:
                text += f"，另有 {lessons} 项课程或考试"
            text += "。"
            if overdue:
                text += f"已有 {len(overdue)} 项过期。"
            notify(
                text,
                work or overdue,
                ["今天有什么安排" if schedule else "今天要做什么", "安排学习"],
                details=[agenda.line(r) for r in schedule[:4]],
                purpose="morning",
                expires=min(stamp + 3 * 3600, now.replace(hour=23, minute=59).timestamp()),
            )
    # Let the student act on an explicit reminder or current result first.
    # A suggestion must not immediately replace that message's reply targets.
    if (
        prefs["tips"]
        and not evening
        and "07:00" <= clock < "22:30"
        and not db.execute(
            """SELECT 1 FROM butler_messages WHERE user_id=? AND created>=? AND
                            json_extract(payload,'$.channel')='system' LIMIT 1""",
            (uid, stamp - 1800),
        ).fetchone()
    ):
        last = sources.latest_check(db, uid)
        schedule = push_schedule.read(db, uid)
        if (
            last.get("state") in sources.REPORT_FAILURES
            and "sync_error" not in alerted
            and once("failed:" + last["run_id"])
            and sources.claim_result(db, uid, last["run_id"], stamp)
        ):
            if not sync_notice(last["run_id"], "tips"):
                notify(
                    "上次教学网同步没能全部完成，要再试一次吗？",
                    gesture="explain",
                    suggestions=["重试教学网失败项", "查看导入记录"],
                    links=[sources.HISTORY],
                )
        elif len(overdue) >= 3 and once("backlog:" + now.strftime("%G-%V")):
            notify(
                f"有 {len(overdue)} 项已经过期。要不要一起整理？",
                overdue,
                ["查看过期任务", "把过期未完成的都改到明天"],
            )
        elif (
            pending
            and not (schedule["timedMinutes"] or schedule["dateDays"])
            and once("reminders:" + now.strftime("%G-%V"))
        ):
            notify(
                "作业提醒目前关着。可以给有明确时间的作业留出一小时。",
                suggestions=["作业提前一小时提醒", "查看提醒时间"],
            )
    prune(db, uid)
