"""Questions about actual classes, and one-off reminders for a visible meeting."""

from datetime import datetime, timedelta
import re

import timetable
from . import alarm_series, dates, selection
from .store import TZ, reply, version

EARLY = "08:00"
PICKS = {
    "early": r"早[八8](?:的?课)?",
    "first": r"(?:(?:第[一1]|最早|头)(?:的?[一1]?[节堂门]|的)?课|(?:最早)?(?:几点|什么时候)(?:开始)?上课)",
    "finish": r"(?:最晚)?(?:几点|什么时候)下课",
    "last": r"(?:最后|最晚)(?:的?[一1]?[节堂门]|的)?课",
    "next": r"下[一1]?[节堂门]课",
    "current": r"(?:这[一1]?[节堂门]课|现在(?:(?:在)?上什么课|有(?:没有)?课))",
}
QUESTION_END = (
    r"(?:是|上|有|要上|在|去|的|哪[个门节堂]|什么|哪[里儿]?|教室|地点|时间|几[点时]|时候|"
    r"哪栋楼|楼|开始|开课|下课|结束|上课|课|啥|[吗么呢呀啊嘛哦了]){0,10}"
)
NUMBERED = rf"(?:第?{dates.NUMBER}|最后一)[门节项条]课?"
LEAD = re.compile(
    rf"(?:那时|到时|那|就|再|你|只给|给|这次|在|只在|只|帮我|为|记得|别忘了){{0,5}},?"
    rf"(?P<which>这[一1]?[节门堂]课?|刚才那[节门堂]课|它|{NUMBERED})?"
    rf"(?:的|,)?(?:上课|开课|开始|课)?(?:提前|前)(?P<lead>{dates.SPAN})(?:记得)?"
    rf"(?:{alarm_series.CALL.pattern}|(?:用微信|微信|在微信上)?提醒(?:一下|一声)?)(?P<note>.*)"
)
WAKE = re.compile(
    rf"(?:那|就|你|再|在|帮我){{0,4}}(?P<clock>{dates.CLOCK})(?:用微信|微信)?"
    r"(?:叫我|提醒我|喊我)(?:一下)?(?P<note>起床|出门|去上课|去教室|上课|起床上课)"
)


def title(turn, name):
    """Resolve a complete course name or a unique existing section alias."""
    titles = {m["title"] for tab in timetable.read(turn.db, turn.uid)["value"] for m in tab["meetings"]}
    exact = [t for t in titles if dates.norm(t) == name]
    matches = exact or [t for t in titles if name in selection.aliases(t)]
    return matches[0] if len(matches) == 1 else None


def context(turn, rows, scope, pick="", edge=None):
    # Only visible rows may be selected. Never reuse ordinals from a previous task list.
    shown = [{k: row[k] for k in ("id", "title", "date", "startTime")} for row in rows[:18]]
    return dict(
        pick=pick,
        edge=edge,
        scope=scope,
        shown=shown,
        total=len(rows),
        expires=turn.now.timestamp() + 600,
        version=version(turn.db, turn.uid, "timetable"),
    )


def remember(turn, rows, scope, pick="", edge=None):
    turn.show_list("lesson", context(turn, rows, scope, pick, edge))


def direct_alarm(turn, text):
    """Bind a stated day or next lesson before considering a repeating reminder."""
    from .agenda import bounds, interval

    if not re.search("课|早[8八]", text) or "前" not in text:
        return None
    match = re.fullmatch(
        rf"(?:记得|别忘了|在|给|为|只给|那){{0,3}}"
        rf"(?:(?P<scope>{dates.DAY}(?:早上|上午|下午|晚上)?)(?:的)?(?P<name>{PICKS['early']}|{PICKS['first']}|{PICKS['last']}|上课|开课|课)"
        rf"|(?P<next>{PICKS['next']}))(?P<offset>(?:上课)?(?:提前|前).+)",
        text,
    )
    if not match or not (offset := LEAD.fullmatch(match["offset"])):
        return None
    pick = (
        "next"
        if match["next"]
        else next((k for k in ("early", "first", "last") if re.fullmatch(PICKS[k], match["name"])), "")
    )
    scope = match["scope"] or "未来280天"
    start, end, label, _ = interval(scope, turn.now)
    lo, hi = bounds(scope)
    rows = [
        r
        for r in timetable.occurrences(timetable.read(turn.db, turn.uid)["value"], start, end)
        if r["kind"] == "class" and lo <= r["startTime"] < hi
    ]
    rows.sort(key=lambda r: (r["date"], r["startTime"], r["title"]))
    if pick:
        rows, label = select(turn, rows, pick, label)
    if not rows:
        if pick == "early" and alarm_note(text, offset) is not None:
            prompt = f"课表中没查到{label}，没有设提醒。可以直接回复其他日期，也可以先导入课表。"
            return dict(op="lesson_day", prompt=prompt, text="早八" + match["offset"])
        return dict(op="unclear", message=f"课表中没查到{label}，没有设提醒。可以先导入课表或换个日期。")
    choices = context(turn, rows, scope, pick)
    request = alarm(turn, match["offset"], choices, offset, "这节" if len(rows) == 1 else "")
    if request["op"] == "choose_lesson":
        request["candidates"] = choices
    return request


def alarm_note(text, match):
    note = re.sub(r"(?:好吗|行吗|可以吗|好不好|谢谢|吧|哦|呀)$", "", match["note"].strip(",")).strip(",")
    if (
        len(text) > 200
        or re.search(
            r"如果|除非|提醒|每次|每节|的话|只有|不要|不用|别再|别叫|另外|的时候|一旦|当.+时|才叫|仅当|前提|还是|或者|设置|取消|《|所有作业|默认|"
            r"同时|其他|然后|改到|改成|设为|推迟|改期|删除|叫我|通知我|喊我|告诉我",
            note,
        )
        or re.search(dates.CLOCK + "|" + dates.SPAN, note)
    ):
        return None
    return note


def early_time(turn, lead):
    start = datetime.fromisoformat(turn.now.date().isoformat() + "T" + EARLY).replace(tzinfo=TZ)
    target = start - timedelta(minutes=lead)
    return target.strftime("%H:%M"), (start.date() - target.date()).days


def recurring_early(turn, text):
    """A repeating reminder checks the live timetable on each matching day."""
    match = re.fullmatch(
        rf"(?:记得|帮我|在|,)*(?:(?:以后|今后)?(?:每次|每逢|每个|每当|每天)有?|以后有?|今后有?|只要有)"
        rf"{PICKS['early']}(?:的日子|的时候|时)?(?:上课)?(?:都|就|,){{0,3}}(?:微信上?)?(?:提前|前)(?P<lead>{dates.SPAN})(?:都|就|,){{0,3}}"
        rf"(?:{alarm_series.CALL.pattern}|提醒(?:一下|一声)?)(?P<note>.*)",
        text,
    )
    if not match:
        # A definite clock on the preceding evening is another way to
        # specify a lead. Keep checking the *next* day's live timetable.
        night = re.fullmatch(
            rf"(?:以后|今后|每次|每逢|每当|每天)(?:只要|如果|每次|当)?(?:明天|第二天|次日)?有?{PICKS['early']}"
            rf"(?:的话|的时候|时)?(?:,|就|都|在){{0,3}}(?:头一?天|前一天|前一晚|前晚)(?P<clock>{dates.CLOCK})"
            rf"(?:都|就|,){{0,2}}(?:{alarm_series.CALL.pattern})(?P<note>.*)",
            text,
        )
        if not night:
            return None
        match = night
        raw = re.fullmatch(dates.CLOCK, night["clock"])
        clock = dates.parse_clock(raw, "晚" if "晚" in text[: night.start("clock")] else "")
        if clock < "12:00" or (
            not raw[1] and "晚" not in text[: night.start("clock")] and dates.number(raw[2]) < 12
        ):
            return dict(
                op="unclear", message="可以说“每次早八，前一天晚上十点提醒我”。请写清前一天的晚上几点。"
            )
        offset = 1
    else:
        lead = dates.minutes(re.fullmatch(dates.SPAN, match["lead"]))
        if not 1 <= lead <= 1440:
            return dict(op="unclear", message="请给早八一个明确的提前量，最少 1 分钟，最多 1 天。")
        clock, offset = early_time(turn, lead)
    note = alarm_note(text, match)
    if note is None:
        return dict(op="unclear", message="这次还没设。请告诉我每次有早八时，想提前多久提醒你做什么。")
    when = dict(kind="class", early=True, beforeStart=EARLY, note=note, offset=offset)
    spec = dict(event="clock", days=list(range(7)), time=clock, when=when)
    prefix = "前一天" if offset else "当天"
    return dict(
        op="watch",
        text=text,
        proposedClock=spec,
        label=f"每次早八{prefix} {clock} 提醒我" + note,
        description=f"每次课表里有早八时，在{prefix} {clock} 提醒你" + (note or "上课"),
    )


def early_follow_up(turn, text, previous):
    """Resolve 早八 only within a complete, visible list. It is never ordinal 8."""
    match = re.fullmatch(
        rf"(?:那|就|在|只给|这次|记得|帮我|,)*{PICKS['early']}(?P<offset>(?:上课)?(?:提前|前).+)", text
    )
    if not match:
        return None
    # Keep a parseable request for the numbered follow-up if several days match.
    rewritten = "这节课" + match["offset"]
    lead = LEAD.fullmatch(rewritten)
    if not lead:
        return None
    early = [row for row in previous["shown"] if row["startTime"] == EARLY] if previous else []
    if not early or previous["total"] != len(previous["shown"]):
        if alarm_note(text, lead) is None:
            return dict(op="unclear", message="请只说这节课要提前多久提醒，其他请求可以分开发。")
        minutes = dates.minutes(re.fullmatch(dates.SPAN, lead["lead"]))
        if not 1 <= minutes <= 1440:
            return dict(op="unclear", message="课前提醒可以提前 1 分钟到 1 天。")
        missing = previous and not early and previous["total"] == len(previous["shown"])
        prompt = (
            "刚才查到的课里没有早八。" if missing else ""
        ) + "要提醒哪天的早八？可以回复日期或“每次早八”。"
        return dict(op="lesson_day", prompt=prompt, text="早八" + match["offset"])
    choices = dict(previous, shown=early, total=len(early), pick="early")
    plan = alarm(turn, rewritten, choices, lead)
    if plan["op"] == "choose_lesson":
        plan["candidates"] = choices
    elif plan["op"] == "watch":
        # A list can survive an unrelated turn. Recheck the date with the user
        # unless this is a direct follow-up to the displayed class answer.
        last = turn.db.execute("SELECT max(id) FROM butler_messages WHERE user_id=?", (turn.uid,)).fetchone()[
            0
        ]
        if previous.get("messageId") != last:
            plan["tentative"] = True
    return plan


def request(turn, text):
    """A complete question can include 在哪 or 几点开始 without referring to app navigation."""
    from .agenda import RANGE

    if specified := direct_alarm(turn, text):
        return specified
    if repeating := recurring_early(turn, text):
        return repeating
    previous = turn.displayed("lesson")
    if early := early_follow_up(turn, text, previous):
        return early
    if previous or re.search("这[一1]?[节门堂]课|刚才那[节门堂]课", text):
        match = LEAD.fullmatch(text) or WAKE.fullmatch(text)
        if match:
            return alarm(turn, text, previous, match)
    if not previous and not re.search("课|早[8八]", text):
        return None
    q = re.sub(r"^(?:(?:那|看看|查一下|查询|查查|看下|看一下|告诉我|我|给我|找一下),?)+", "", text)
    edge = "end" if re.search("下课|结束", q) else "start"
    if previous and previous["expires"] >= turn.now.timestamp():
        if previous["pick"] not in ("current", "next") and re.fullmatch(rf"(?:{RANGE})(?:呢|的呢)?", q):
            return dict(op="agenda", mode="class", lesson=previous["pick"], text=q, edge=previous.get("edge"))
        if re.fullmatch(
            r"(?:它|这节课)?(?:在?哪[里儿]?上(?:课)?|在?几教|在?哪[个间]教室|几点(?:下课|上课|开始|结束))[呢呀啊]?",
            q,
        ):
            return dict(op="agenda", mode="class", lesson=previous["pick"], text=previous["scope"], edge=edge)
    scope_pattern = rf"(?P<scope>(?:{RANGE})?(?:早上|上午|中午|下午|晚上)?)"
    room = re.fullmatch(
        scope_pattern
        + r"(?:我|的)?(?:有什么课|有哪几门课|有哪些课|上什么课|有几[节门堂]课|课表|课)"
        + r"(?:啊|呀|呢)?(?:,|、)?(?:都|分别|各|要)?(?:教室|上课地点)?(?:在?哪[里儿]?上(?:课)?|"
        + r"在?哪[个间]教室|在?几教|在哪[里儿]?|教室[是在哪]*哪[个间里儿]?|什么地方上)[呢呀啊]?",
        q,
    )
    if room:
        return dict(op="agenda", mode="class", text=room["scope"] or "今天")
    general = re.fullmatch(scope_pattern + r"的?课(?:几点|什么时候)(?:开始|结束|上课|下课)[呢呀啊]?", q)
    if general:
        return dict(op="agenda", mode="class", text=general["scope"] or "今天", edge=edge)
    for pick, term in PICKS.items():
        match = re.fullmatch(
            scope_pattern
            + rf"(?:我|的|有没有|有|是不是|是否|要上|是|上|还|哪几?天|几天|什么时候){{0,5}}{term}{QUESTION_END}",
            q,
        )
        if not match:
            continue
        scope = match["scope"]
        if pick in ("next", "current"):
            if scope:
                return None
            scope = "未来280天" if pick == "next" else "今天"
        elif not scope and re.search("哪几?天|几天|什么时候", q):
            scope = "未来7天"
        elif (
            not scope
            and previous
            and previous["expires"] >= turn.now.timestamp()
            and previous["pick"] not in ("next", "current")
        ):
            scope = previous["scope"]
        return dict(op="agenda", mode="class", lesson=pick, text=scope or "今天", edge=edge)
    return None


def presentation(row, edge):
    # Classroom names, room numbers and message text must never drive the clock.
    return dict(gesture="point", lessonTime=dict(edge=edge, at=row[edge + "Time"]))


def select(turn, rows, pick, label):
    # First/last is per day. A tie must show both lessons, never guess a classroom.
    if pick in ("first", "last", "finish"):
        # Overlapping lessons need not end in the order in which they started.
        field = "endTime" if pick == "finish" else "startTime"
        choose_time = min if pick == "first" else max
        times = {}
        for row in rows:
            times[row["date"]] = choose_time(times.get(row["date"], row[field]), row[field])
        rows = [r for r in rows if r[field] == times[r["date"]]]
        label += {"first": "最早的课", "last": "最后一门课", "finish": "最晚结束的课"}[pick]
    elif pick == "early":
        rows = [r for r in rows if r["startTime"] == EARLY]
        label += "的早八" if rows else f"的早八（{EARLY} 开课）"
    else:
        day, clock = turn.now.date().isoformat(), turn.now.strftime("%H:%M")
        if pick == "next":
            rows = [r for r in rows if (r["date"], r["startTime"]) > (day, clock)]
            if rows:
                first = rows[0]
                rows = [
                    r for r in rows if r["date"] == first["date"] and r["startTime"] == first["startTime"]
                ]
            label = "下一节课"
        else:
            rows = [r for r in rows if r["date"] == day and r["startTime"] <= clock < r["endTime"]]
            label = "现在的课"
    return rows, label


def summary(turn, rows, pick, label, scope, start, edge):
    from .agenda import line

    rows, label = select(turn, rows, pick, label)
    remember(turn, rows, scope, pick, edge)
    if not rows and not timetable.read(turn.db, turn.uid)["value"]:
        return reply(
            "还没导入课表，暂时查不到上课时间和教室。", links=[dict(target="timetable", label="管理课表")]
        )
    link = dict(target="calendar", label="查看日历", date=rows[0]["date"] if rows else start.isoformat())
    if not rows:
        return reply(f"课表里没查到{label}。", links=[link])
    if len(rows) == 1:
        one = rows[0]
        where = "，在" + one["location"] if one.get("location") else "，课表上还没有教室信息"
        day = "" if re.fullmatch(dates.DAY, scope) else one["date"][5:] + " "
        if edge == "end":
            return reply(
                f"{day}《{one['title']}》{one['endTime']} 下课。", links=[link], **presentation(one, edge)
            )
        clock = day + one["startTime"] + "–" + one["endTime"]
        return reply(
            f"{label}是《{one['title']}》，{clock}{where}。", links=[link], **presentation(one, edge)
        )
    text = f"{label}，共 {len(rows)} 项。"
    if len(rows) > 18:
        text += "先列前 18 项，其他的可以打开日历看。"
    return reply(text, details=[line(r) for r in rows[:18]], links=[link])


def alarm(turn, text, previous, match, choice=""):
    """Unqualified leads after a class answer never replace all homework alerts."""
    if not previous or previous["expires"] < turn.now.timestamp():
        return dict(op="unclear", message="请先查一下要提醒的那节课。作业提醒时间没有变。")
    if previous["version"] != version(turn.db, turn.uid, "timetable"):
        return dict(op="unclear", message="课表已经变化，请重新查课再设提醒。")
    shown = previous["shown"]
    if not shown:
        return dict(op="unclear", message="刚才没有查到课。请先告诉我要提醒哪一天的课。")
    note = alarm_note(text, match)
    if note is None:
        return dict(op="unclear", message="请只说这节课要提前多久提醒，其他请求可以分开发。")
    which = choice or match.groupdict().get("which") or ""
    if which.startswith("最后"):
        index = previous["total"] - 1
    elif which and re.search(dates.NUMBER, which) and not which.startswith("这"):
        index = dates.number(re.search(dates.NUMBER, which)[0]) - 1
    else:
        index = 0 if len(shown) == 1 else -1
    if not 0 <= index < len(shown):
        return dict(op="choose_lesson", text=text)
    one = shown[index]
    start = datetime.fromisoformat(one["date"] + "T" + one["startTime"]).replace(tzinfo=TZ)
    if match.re == WAKE:
        at = dates.parse_clock(re.fullmatch(dates.CLOCK, match["clock"]))
        target = datetime.fromisoformat(one["date"] + "T" + at).replace(tzinfo=TZ)
    else:
        lead = dates.minutes(re.fullmatch(dates.SPAN, match["lead"]))
        if not 1 <= lead <= 1440:
            return dict(op="unclear", message="这节课可以提前 1 分钟到 1 天提醒。")
        target = start - timedelta(minutes=lead)
    if target <= turn.now or target >= start:
        return dict(op="unclear", message="请选一个还没到、又早于上课的时刻。这次没有设置。")
    test = dict(
        kind="class",
        offset=(start.date() - target.date()).days,
        course=one["title"],
        meetingId=one["id"],
        start=one["startTime"],
        note=note,
    )
    spec = dict(event="clock", date=target.date().isoformat(), time=target.strftime("%H:%M"), when=test)
    subject = f"{one['startTime']} 的《{one['title']}》"
    if test["offset"]:
        subject = "次日 " + subject
    label = f"{spec['date']} {spec['time']} 提醒我" + note
    description = f"只给 {subject}设一次提醒，{spec['date']} {spec['time']} 提醒你" + (note or "去上课")
    return dict(
        op="watch",
        text=text,
        label=label,
        proposedClock=spec,
        lessonVersion=previous["version"],
        tentative=not which or "?" in dates.normalize(turn.text),
        description=description,
    )


def supply_day(turn, plan, answer):
    """Reuse only the verified lead and note. Read the timetable when the user gives the day."""
    if re.fullmatch("每次(?:早[8八])?|每个早[8八]|以后每次|每次都要", answer):
        result = recurring_early(turn, "每次" + plan["text"])
    elif day := re.fullmatch(
        rf"(?:不是每次,?)?(?:那|就|只要|只在|选|是|改到|换成|换到){{0,3}}({dates.DAY})(?:的?早[8八])?(?:吧|那次|那节课)?",
        dates.due_text(answer),
    ):
        result = direct_alarm(turn, day[1] + plan["text"])
    else:
        return None
    if result and result["op"] in ("watch", "lesson_day") and plan.get("tentative"):
        result["tentative"] = True
    return result


def choose(turn, plan):
    if "candidates" in plan:
        turn.show_list("lesson", plan["candidates"])
        plan = dict(op="choose_lesson", text=plan["text"])
    previous = turn.displayed("lesson")
    if not previous or previous["expires"] < turn.now.timestamp():
        return reply("上一次查询已经过期。请重新查课再设置。", "ask")
    shown = previous["shown"]
    return turn.ask(
        "想提醒哪一节课？请回复序号。",
        plan,
        details=[f"{i}. {r['date']} {r['startTime']}　{r['title']}" for i, r in enumerate(shown, 1)],
        suggestions=[f"第{i}节" for i in range(1, min(len(shown), 3) + 1)] + ["取消"],
    )


def choose_answer(turn, plan, answer):
    choice = re.fullmatch(rf"(?:选|就|要)?({NUMBERED}|{dates.NUMBER})(?:吧|那[门节]课)?", answer)
    if not choice:
        return None
    match = LEAD.fullmatch(plan["text"]) or WAKE.fullmatch(plan["text"])
    return alarm(turn, plan["text"], turn.displayed("lesson"), match, choice[1])
