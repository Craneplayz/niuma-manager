"""Recognize requests for a live daily task briefing, distinct from alarms with a fixed note."""

import re

from . import dates

_START = re.compile(
    r"^(?:(?:我)?(?:希望你?|需要你?|想让你|想要?|要)|我(?=每天|以后|每晚|每早)|从现在起|以后|今后|请你?|让你|你|麻烦|把|每天|每日|都|给我|帮我|就|,)+"
)
_CALL = re.compile(
    r"^(?:帮我|给我|跟我|和我|向我|替我|我|都|再|主动|说说|说一下|说一声|说|发一份|发个|发|推送|"
    r"通知我|告诉我|提醒我|看看|查查|看一看|列出|列一下|汇报|汇总|总结|整理|回顾|一下|,)+"
)
_TODAY = r"(?:我|今天|当天|今日|的|还有|要|需要|有|都|什么|哪些|啥|几项|几件|几份){0,8}"
_MORNING = re.compile(
    _TODAY
    + r"(?:要交|交|提交|要提交|到期|截止|要做|做什么|做|课|课程|有课|安排|日程|待办(?:事项)?|任务|学习安排|(?:作业|任务)(?:截止|到期|要交)?)"
    r"(?:的|哪些|什么|作业|任务|事|事情|内容|清单|列表|安排|有哪些|有啥|是什么|有什么)?"
)
_EVENING = re.compile(
    _TODAY
    + r"(?:做完了?|完成了?|没做完|没做|没完成|未完成|没交|还没做完|还没做|还没完成|剩下|完成情况|进度|完成进度|学习进度|一天的进度)"
    r"(?:多少项?|情况|的|什么|哪些|还有哪些|事情|待办|任务|作业|清单|事|了){0,5}"
)
_LABELS = {"morning": "每日开场", "evening": "每日收尾"}
_DETAIL = {"morning": "汇总当天截止、过期数和日历安排", "evening": "回顾完成数和当天没做完的安排"}
_CHOICE = re.compile(
    r"(?:每日)?(?P<label>开场|收尾|早报|晚报)(?:时间)?(?:调到|改到|改成|设成|设为|调整为|设置为|定在|改为|在)?"
)
_UNCLEAR = dict(
    op="unclear", message="每日简报还没改。请分别说明开场和收尾的时间，例如“每天早上八点告诉我今天要交什么”。"
)


def slot(prefs, part):
    part = _START.sub("", part)
    part = re.sub(r"^每(?:个)?(?=早|晚|睡前)", "", part)
    explicit = _CHOICE.match(part)
    if explicit:
        part = part[explicit.end() :]
    part = re.sub("^睡前", "晚上", part)
    clock = re.match(dates.CLOCK, part)
    if not clock:
        part = re.sub(r"^(?:早上|早晨|上午|晚上|晚间|每晚|每早)", "", part)
    else:
        part = part[clock.end() :]
    if explicit and not part and clock:
        key = "morning" if explicit["label"] in ("开场", "早报") else "evening"
        inferred = False
    else:
        subject = _CALL.sub("", part).removesuffix("吧")
        if (
            not subject
            or subject == part
            or explicit
            or re.fullmatch("交作业|提交作业|写作业|做作业|交任务|做任务", subject)
        ):
            return None
        if _EVENING.fullmatch(subject):
            key = "evening"
        elif _MORNING.fullmatch(subject):
            key = "morning"
        else:
            return None
        inferred = True
    at = dates.parse_clock(clock, "晚" if key == "evening" else "早") if clock else prefs[key + "At"]
    return key, at, inferred


def scheduled_report(turn, text, repeating):
    """Resolve the time of the check separately from the date it should look at."""
    q = _START.sub("", text)
    q = re.sub(r"^每(?:个)?(?=早|晚|睡前)", "", q)
    today = turn.now.date()
    on = today
    if not repeating and (day := re.match(r"今[天晚早]|明[天晚早]|后天", q)):
        on = dates.parse_day(day[0], today)
        q = day[0][1:].replace("天", "") + q[day.end() :]
    q = re.sub(r"^睡前", "晚上", q)
    match = re.fullmatch(
        rf"(?:(?P<at>{dates.CLOCK})|(?P<period>早上|早晨|上午|晚上|晚间|早|晚))?(?:,|都)?"
        r"(?:在微信上|微信上?|给我发微信)?(?:帮我|给我)?"
        r"(?:提醒(?:一下)?我(?:看看|查查)?|告诉我|发给我|跟我说|发|推送|汇报|列出|看看|查查)"
        r"(?:一下)?(?P<only>只看|只列)?(?P<day>今天|当天|今日|明天|明日|后天|次日|第二天)(?:的|我)?"
        r"(?:(?:会|要)?有|还有|要上|上|要)?(?:什么|哪些|哪几节|哪几门|几节|几门|几场|几个|几项|几份|多少)?"
        r"(?P<kind>课表|课程|课|考试安排|考试|要交|要提交|截止|到期|交|提交|任务|待办|作业)"
        r"(?P<tail>(?:的|任务|作业|安排|清单|列表|什么|有哪些|截止|到期|要交|要提交|没有|[呢吧]){0,4})",
        q,
    )
    if not match or (not repeating and not match["at"]):
        return None
    day = match["day"]
    if day in ("当天", "次日", "第二天"):
        offset = int(day != "当天")
    else:
        offset = (dates.parse_day(day, today) - on).days
    if not 0 <= offset <= 2:
        return dict(op="unclear", message="查询的日期比提醒还早。请说清哪天几点查哪天的安排。")
    mode = "class" if "课" in match["kind"] else "exam" if "考试" in match["kind"] else "tasks"
    if mode == "tasks" and repeating and not offset and not match["only"] and "微信" not in text:
        # A morning brief also includes overdue tasks and planned study blocks.
        return None
    clock = re.fullmatch(dates.CLOCK, match["at"] or "")
    evening = "晚" in match["period"] if match["period"] else offset
    at = dates.parse_clock(clock) if clock else turn.prefs["eveningAt" if evening else "morningAt"]
    if not repeating and on == today and at <= turn.now.strftime("%H:%M"):
        return dict(op="unclear", message="今天这个时间已经过去了。请说一个还没到的时刻。")
    condition = dict(kind=mode, offset=offset, report=True, note="")
    if mode == "tasks":
        condition.update(unstarted=False, overdue=False)
    title = ("当天", "次日", "两天后")[offset] + {
        "class": "课表",
        "exam": "考试安排",
        "tasks": "截止且未完成的任务",
    }[mode]
    spec = dict(event="clock", time=at, when=condition)
    if repeating:
        spec["days"] = list(range(7))
    else:
        spec["date"] = on.isoformat()
    prefix = "每天" if repeating else ("只在今天" if on == today else f"只在{on.month}月{on.day}日")
    return dict(
        op="watch",
        text=text,
        label=title,
        proposedClock=spec,
        tentative=True,
        description=f"{prefix} {at} 查一次{title}，没有安排也告诉你",
    )


def request(turn, text):
    # Do not substitute a summary for “提醒我交作业”, a single reminder, a
    # recurring condition, an exclusion or a request limited to one weekday.
    prefs = turn.prefs
    recurring = re.search(r"每天|每日|每个?早|每个?晚|今后|以后|开场|收尾|早报|晚报", text)
    if not recurring and not re.search(dates.CLOCK, text):
        return None
    if re.search(
        r"如果|假如|假设|的话|只要|除非|只有|除了|每个?周|工作日|周末|星期|只在|每次|不想|不要|不用|别|关闭|取消|停用|不再|只收|每隔|开始专注|专注结束|只在微信",
        text,
    ):
        return None
    if re.search(r"(?:睡前|晚上|晚间|夜里)(?:12|十二)(?:点|:)", text):
        return dict(
            op="unclear",
            message="临近午夜容易弄错日期。请用 24 小时制告诉我具体几点，如 23:50 或次日 00:00。",
        )
    if report := scheduled_report(turn, text, recurring):
        return report
    if not recurring or "微信" in text:
        return None
    if not re.search(
        "有哪些|什么|哪些|没做|没完成|未完成|没交|做完|完成情况|完成进度|完成了|待办|安排|进度|今天要|当天|今日|有什么|要交的|回顾",
        text,
    ):
        return None
    parts = [
        p
        for p in re.split(
            r"[,;](?=(?:再|另外|然后|而)?(?:每天|早上|早晨|上午|晚上|晚间|睡前|晚报|早报|收尾|开场))", text
        )
        if p
    ]
    slots = [slot(prefs, re.sub("^(?:再|另外|然后|而)", "", part)) for part in parts]
    valid = [s for s in slots if s]
    if not any(auto for _, _, auto in valid):
        return None
    if len(parts) > 2 or len(valid) != len(parts) or len({s[0] for s in valid}) != len(valid):
        return dict(_UNCLEAR)
    patch = {}
    phrases = []
    for name, at, _ in valid:
        if (name == "morning") != (at < "12:00"):
            return dict(_UNCLEAR)
        patch.update({name: True, name + "At": at})
        phrases.append(at + " " + _LABELS[name] + "，" + _DETAIL[name])
    if patch.get("morningAt", prefs["morningAt"]) >= patch.get("eveningAt", prefs["eveningAt"]):
        return dict(_UNCLEAR)
    description = "每天有内容时，" + "。".join(phrases)
    return dict(op="prefs", patch=patch, description=description, tentative=True, dailyDigest=True)
