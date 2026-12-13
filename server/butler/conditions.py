"""Separate the day to check from the time to notify. Reject unknown predicates."""

from datetime import date, timedelta
import re

from . import alarm_series, dates, lessons

MARK = re.compile("如果|要是|假如|若是?|只要|每当")
SCHOOL = re.compile("上课日|有课的日子|上课的日子|考试日|有考试的日子|有早[八8]的日子")
DAY = rf"(?:当天|次日|第二天|{dates.DAY})"
TIME = rf"(?:(?:{dates.DAY})?{dates.CLOCK}|{dates.SPAN}(?:以|之)?后)"
SCHEDULE = rf"(?:{TIME}|(?:每天|每日|每晚|每早|工作日|周末|每个?(?:周|星期|礼拜)[一二三四五六日天1-7、和至到-]+){dates.CLOCK})"
PRIORITY = {"高": "high", "中": "medium", "低": "low"}
STATUS = r"没(?:有)?(?:完成|做完|写完|开始)|未完成|未开始|过期|逾期"


def predicate(clause):
    """Match the whole clause so an unsupported qualifier cannot silently disappear."""
    clause = re.sub(r"^(?:我|到)|(?:的话|的时候|时)$", "", clause)
    clause = re.sub(r"^(今|明)(早|晚)", lambda m: m[1] + "天" + ("上午" if m[2] == "早" else "晚上"), clause)
    day = re.match(DAY, clause)
    if day:
        clause = clause[day.end() :]
    clause = re.sub(r"^(?:我|还|仍然|仍|依然|又)+", "", clause)
    at = {"on": day[0]} if day else {}
    period = re.match("早上|上午|下午|晚上", clause)
    if period:
        at["period"] = "上午" if period[0] == "早上" else period[0]
        clause = clause[period.end() :]
    if re.fullmatch(r"(?:有|要上|上)?早[八8](?:的?课)?", clause):
        return dict(kind="class", offset=0, early=True, **at) if not period or at["period"] == "上午" else {}
    if re.fullmatch(r"(?:有|要上|上)?(?:一节)?课(?:程)?", clause):
        return dict(kind="class", offset=0, **at)
    if re.fullmatch(r"(?:有|要|有一场)?考试", clause):
        return dict(kind="exam", offset=0, **at)
    named = re.fullmatch(r"(?:有|要上|上)(.{1,60}?)(课|考试)", clause)
    if named:
        # Only a candidate. The account's timetable must resolve the whole name.
        return dict(kind="class" if named[2] == "课" else "exam", offset=0, course=named[1], **at)
    if period:
        return {}
    if re.fullmatch(r"(?:没|没有|未)(?:进行)?专注(?:过)?", clause):
        return dict(kind="no_focus", offset=0, **at)
    rest = re.sub(r"^有", "", clause)
    if day and re.fullmatch(
        r"(?:要交|要提交|需交|需要交|截止)的?(?:任务|作业)|(?:任务|作业)(?:要交|要提交|要截止|截止)", rest
    ):
        rest = "作业"
    threshold = re.match(rf"(超过|至少|多于|达到|不少于|大于)({dates.NUMBER})[个项件份条]", rest)
    minimum = 1
    if threshold:
        minimum = dates.number(threshold[2]) + int(threshold[1] in ("超过", "多于", "大于"))
        if minimum < 1:
            return {}
        rest = rest[threshold.end() :]
    else:
        rest = re.sub(r"^(?:一[个项件份条])", "", rest)
    priority = re.search("([高中低])优先级的?", rest)
    if priority:
        rest = rest[: priority.start()] + rest[priority.end() :]
    if not re.fullmatch(
        rf"(?:(?:{STATUS})(?:做|写)?的?)?(?:任务|作业|待办)(?:(?:还|仍然|仍)?(?:{STATUS}))?", rest
    ):
        return {}
    states = re.findall(STATUS, rest)
    if len(states) > 1:
        return {}
    result = dict(
        kind="tasks", offset=None, overdue=bool(re.search("过期|逾期", rest)), unstarted="开始" in rest, **at
    )
    if priority:
        result["priority"] = PRIORITY[priority[1]]
    if minimum > 1:
        result["minimum"] = minimum
    return result


def split(raw):
    """Return a schedule with None for no condition, {} for a condition we cannot evaluate."""
    pieces = alarm_series.CALL.split(raw, maxsplit=1)
    head = pieces[0].strip(" ,")
    note = pieces[-1].strip(" ,。") if len(pieces) > 1 else ""
    if re.search("除非|仅当|才提醒|前提是|一旦", note):
        return raw, {}
    if MARK.search(note) or "的话" in note:
        if not MARK.match(note) or MARK.search(head) or not re.fullmatch(SCHEDULE, head):
            return raw, {}
        head += note
    school = SCHOOL.search(head)
    if school:
        if not re.fullmatch(r"(?:以后|今后|在|请|帮我|每个|每逢|每|各个)*", head[: school.start()]):
            return raw, {}
        clock = head[school.end() :].strip(",")
        if not re.fullmatch(rf"(?:的|每天)?{dates.CLOCK}(?:都|就)?", clock):
            return raw, {}
        if "早" in school[0]:
            return "每天" + clock, dict(kind="class", offset=0, early=True)
        return "每天" + clock, dict(kind="exam" if "考试" in school[0] else "class", offset=0)
    marker = MARK.search(head)
    if marker:
        before, tail = head[: marker.start()].strip(","), head[marker.end() :]
        # A date before 要是 qualifies the predicate when the clock comes later.
        if re.fullmatch(DAY, before):
            tail, before = before + tail, ""
        clause, *after = re.split(r"(?:,|就|那么|的话|请)+", tail, maxsplit=1)
        after = after[0].strip(",") if after else ""
        if not after and not before:
            end = re.search(rf"{TIME}$", clause)
            if end:
                clause, after = clause[: end.start()], end[0]
        early = re.match(TIME, clause)
        if early:
            before += early[0]
            clause = clause[early.end() :]
        if not before and re.match("今晚|明晚|今早|明早", clause) and re.fullmatch(dates.CLOCK, after):
            after, clause = clause[:2] + after, clause[2:]
        schedule = before + after
    elif "的话" in head:
        clause, schedule = head.split("的话", 1)
    elif "就" in head and predicate(head.split("就", 1)[0].rstrip(",")):
        clause, schedule = head.split("就", 1)
        clause = clause.rstrip(",")
    elif m := re.fullmatch(
        rf"(?P<time>.+?(?:{dates.CLOCK})),?(?P<check>(?:今天|今日|我)?还没专注过?)就?", head
    ):
        schedule, clause = m["time"], m["check"]
    else:
        if re.search(
            r"当.+时|失败时|有新作业|有课|没课|有考试|早[八8](?!点|时|:)|下雨|天气|新任务|才提醒|上课日|考试日|除非|仅当|未完成|没做完",
            head,
        ):
            return raw, {}
        return raw, None

    schedule = re.sub(r"^(?:在|帮我|请|,)+|(?:都|就|再|,|用微信|微信|在微信上)+$", "", schedule)
    if not re.fullmatch(SCHEDULE, schedule):
        return raw, {}
    return schedule, predicate(clause)


def add_clock(raw, now, preferred):
    """Build a suggestion, never a write. Only the part before 提醒我 schedules it."""
    head, *rest = alarm_series.CALL.split(raw, maxsplit=1)
    if not rest or re.search(dates.CLOCK, head) or re.search(r"[《》「」“”]|除非|仅当|一旦", head):
        return None
    if MARK.search(rest[0]) or re.search("的话|前提是|除非|仅当|一旦", rest[0]):
        return None
    head = re.sub(r"^(?:请|帮我|麻烦你|在|以后|今后)+|(?:,|都|再|请|帮我|就)+$", "", head.strip())
    repeat = (
        r"每天|每日|每晚|每早|(?:每个?)?(?:工作日|周末)|每个?(?:周|星期|礼拜)[一二三四五六日天1-7、和至到-]+"
    )
    day = re.search(rf"(?P<day>{repeat}|{SCHOOL.pattern}|{dates.DAY})(?:{dates.PERIOD})?$", head)
    conditional = bool(SCHOOL.search(head) or MARK.search(head) or "的话" in head)
    if not day and conditional:
        # An explicit predicate day can also be the *proposed* alarm day.
        # Show the two dates to the student before accepting a time.
        clause = re.sub(rf"^(?:{MARK.pattern})|的话$", "", head)
        on = predicate(clause).get("on")
        if on and re.fullmatch(dates.DAY, on):
            head += "," + on
            day = re.search(rf"(?P<day>{dates.DAY})$", head)
    if not day or day.start() and not conditional:
        return None
    key = day["day"]
    period = head[day.end("day") :]
    if key in ("每早", "明早", "今早", "明晚", "今晚", "每晚"):
        period = key[-1]
    if period in ("晚", "晚上", "晚间", "夜里", "傍晚"):
        clock = "20:00"
    elif period in ("早", "早上", "早晨", "上午"):
        clock = "07:00"
    else:
        clock = {"下午": "15:00", "中午": "12:00", "凌晨": "06:00"}.get(period, preferred)
    if re.fullmatch(dates.DAY, key) and dates.parse_day(key, now.date()) == now.date():
        if clock <= now.strftime("%H:%M"):
            from .agenda import bounds

            # A bare “今天” still has usable minutes after 23:00. Never move
            # “今晚” to tomorrow, or “上午” into the afternoon.
            end = bounds(key + period)[1]
            hour, minute = map(int, end.split(":"))
            available = hour * 60 + minute - now.hour * 60 - now.minute - 1
            if available < 1:
                return "", period, conditional
            advance = 60 if available >= 60 else min(10, available)
            clock = (now + timedelta(minutes=advance)).strftime("%H:%M")
    return head + " " + clock, period, conditional


def bind(spec, now):
    """Fixed dates are relative to the request. Repeating rules roll with each scheduled day."""
    test = spec["when"]
    on = test.pop("on", None)
    if not on or on == "当天":
        if on:
            test["offset"] = 0
        return True
    if on in ("次日", "第二天"):
        offset = 1
    elif spec.get("date"):
        offset = (dates.parse_day(on, now.date()) - date.fromisoformat(spec["date"])).days
    elif on in ("今天", "今日", "明天", "明日", "后天", "后日"):
        offset = (dates.parse_day(on, now.date()) - now.date()).days
    else:
        return False
    if offset < 0 or test["kind"] == "no_focus" and offset:
        return False
    test["offset"] = offset
    return True


def matches_lesson(meeting, condition):
    if condition.get("meetingId") and (
        meeting["id"] != condition["meetingId"] or meeting["startTime"] != condition["start"]
    ):
        return False
    if condition.get("early") and meeting["startTime"] != lessons.EARLY:
        return False
    if condition.get("course") and condition["course"] != meeting["title"]:
        return False
    period = condition.get("period")
    if not period:
        return True
    if meeting["kind"] == "exam":
        return meeting["period"] == period
    start = meeting["startTime"]
    return period == ("上午" if start < "12:00" else "下午" if start < "18:00" else "晚上")


def describe(condition, *, on=None, live=False):
    offset = condition["offset"]
    when = {None: "", 0: "当天", 1: "次日"}.get(offset, f"{offset} 天后")
    if live:
        when = {None: "", 0: "今天", 1: "明天", 2: "后天"}.get(offset, when)
    elif on and offset is not None:
        target = date.fromisoformat(on) + timedelta(days=offset)
        when = f"{target.month}月{target.day}日"
    kind = condition["kind"]
    if condition.get("report"):
        return when + {"class": "课程安排", "exam": "考试安排", "tasks": "截止且未完成的任务"}[kind]
    if condition.get("early"):
        return when + ("有早八" if live else "有早八（08:00 开课）")
    if condition.get("meetingId"):
        return f"{when} {condition['start']} 上《{condition['course']}》"
    if condition.get("course"):
        fact = "课" if kind == "class" else "考试"
        return when + condition.get("period", "") + "有《" + condition["course"] + "》" + fact
    if kind != "tasks":
        return (
            when
            + condition.get("period", "")
            + {"no_focus": "还没专注", "class": "有课", "exam": "有考试"}[kind]
        )
    count = condition.get("minimum", 1)
    priority = next((k + "优先级" for k, v in PRIORITY.items() if v == condition.get("priority")), "")
    state = "已逾期" if condition["overdue"] else "未开始" if condition["unstarted"] else "没完成"
    amount = f"至少 {count} 项" if count > 1 else ""
    return "还有" + amount + (when + "截止的" if when else "") + priority + "任务" + state


def reminder_note(label):
    note = alarm_series.message(label)
    return "" if MARK.match(note) else note


def notification(condition, label, *, room=""):
    note = condition["note"] if "note" in condition else reminder_note(label)
    what = describe(condition, live=True) + ("，在" + room if room else "")
    return what + ("，" + note if note else "") + "。"
