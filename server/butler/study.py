"""One-off study bookings and gaps on the student's calendar, independent of recurring availability."""

from datetime import datetime, timedelta, time, date
import re

import planning_api
import task_operations
import timetable

from . import agenda, dates, selection
from .store import TZ, item, reply, version, workspace

FREE = r"有空(?!座|教室|位)|没课|空[档挡]|空闲|空余|空当|空着|能学多久|可以学多久|(?:有|能有|还剩)(?:多少时间|多长时间|多久)(?:可(?:以)?|拿来|能|用来|来)(?:学习|复习)|空出多[长久]|连续.+(?:时间|小时|分钟)|学习时间|可用时段|学习时段"
QUESTION = r"几[点段时]|多少|多久|哪|什么|有没|吗|么|[?？]|还剩|能不能|统计|查|看看|找|多长|是否"
INDEX = rf"第({dates.NUMBER})段"
BOOKING = rf"学习(?:时段|安排|计划|时间|块)|的计划|{INDEX}(?:的?学习)?"
MOVE = r"改到|改为|改成|改[至回]|调整[到为成]|挪[到至去]|移[到至]|推迟到|换[到成]|提前到|改期到?|设(?:置)?[为成]|放到|重新定到|定在|顺延到|延[到至]|推到|延期到"
SHIFT = rf"(推迟|顺延|延期|延后|提前|往后[挪推移]|往前[挪推移])({dates.SPAN})"
REMOVE = r"移除|删掉|删除|取消|去掉"
NEW = r"预留|预约|留出|留个|排进|排在|排到|安排在|安排到|安排一段|加进日历|放进日历|加入日历|加到日历|写|做|复习|学习|准备|整理"
ADVICE = "可以说“明天下午三点到四点写《实验报告》”，一次只约一段。"


def time_request(turn, text):
    """Keep a one-off availability window separate from a weekly preference or a deadline."""
    proposed = turn.context.get("list", {}).get("reservation")
    if proposed and turn.displayed("gaps"):
        match = re.fullmatch(
            rf"(?:那就|就)?(?:选|用|安排在|要|我选|我想选|帮我选)?{INDEX}(?:吧|就好|好了|可以)?", text
        )
        if match:
            return pick(turn, text, match, proposed)

    ask = re.fullmatch(
        rf"(?:我想|我打算|想|请|帮我)?(?:给|为)(?P<name>[^,]{{1,100}}?)(?:留出?|预留|腾出)(?P<duration>{dates.SPAN})(?:的?时间)?,?"
        rf"(?:我|帮我看看|帮我查查)?(?P<day>{dates.DAY})(?P<part>{dates.PERIOD})?(?:我)?"
        r"(?:几[点时]|什么时候|哪段时间|哪个时间段|什么时间)(?:比较|最|还|有)?(?:方便|有空|有空档|空闲|合适|能排下)(?:呢|啊)?",
        text,
    )
    if ask and (minutes := length(ask["duration"])):
        return dict(op="free", text=ask["day"] + (ask["part"] or ""), scope=ask["name"], minutes=minutes)

    window = rf"我?(?P<day>{dates.DAY})我?(?P<part>{dates.PERIOD})?从?(?P<left>{dates.CLOCK})(?:到|至|~|-)(?P<right>{dates.CLOCK})"
    request = re.fullmatch(
        window + r"(?:这段时间)?有空,?"
        r"(?:在这段时间|这段时间|就)?(?:麻烦|请|帮我|替我|给我)*"
        r"(?:(?:把|将)(?P<name>[^,]{1,100}?)(?:安排|排|放)(?:进去|进来|在这里|进这段时间|进日历)|(?:安排|排)(?:一下)?(?P<topic>[^,]{1,100}?))(?:吧)?",
        text,
    )
    reserve = bool(request)
    if not request:
        request = re.fullmatch(
            window
            + r"(?:我)?(?:能不能|可不可以|可以|能)(?:用来|拿来)?(?:写|做|复习|学)(?P<topic>[^,]{1,100}?)(?:吗|呢|么)?",
            text,
        )
    if not request:
        return None
    scope = request.groupdict().get("name") or request["topic"]
    if re.search(
        r"别|不要|没让|未必|取消|以后|每周|同时|顺便|再把|截止|到期|不想|先不|如果|不用|否|是否", scope
    ):
        return dict(op="unclear", message="请只说一项任务和一段想用的时间，日历还没改。")
    day = request["day"]
    period = request["part"] or ""
    first = re.fullmatch(dates.CLOCK, request["left"])
    infer = (
        not period
        and not first[1]
        and day not in ("今早", "今晚", "明早", "明晚")
        and not first[3]
        and 1 <= dates.number(first[2]) <= 6
    )
    if infer:
        period = "下午"
    interval = day + period + request["left"] + "到" + request["right"]
    return dict(op="free", text=interval, scope=scope, reserve=reserve, inferred=infer)


def request(turn, text):
    """Prefer a question over inferring a new weekly routine from weekday words."""
    if re.search(
        r"提醒|推送|通知|同步|订阅|新建任务|添加任务|创建任务|记住|作息|专注|锁定|解锁|打开|每隔|每周|每天|如何|怎么|假如|假设|记一下|记下来|记上|记下|加到清单|加个待办|建个任务",
        text,
    ):
        return None
    if targeted := time_request(turn, text):
        return targeted
    if (
        (re.search(FREE, text) or re.search(r"(?:几点|什么时候|什么时间|哪段时间)(?:比较)?方便", text))
        and (
            re.search("可用|可支配|空余|空着|能腾出", text)
            or not re.search(
                r"(?:已经|已|有|安排了|排了|约了|预约了|排好|定好|已有|预留了)(?:什么|哪些|多少|几段|的)?学习(?:时间|时段|安排|计划)",
                text,
            )
        )
        and (
            re.search(QUESTION, text)
            or re.search(r"[？?]$", turn.text)
            or re.search(
                r"没课|我还有|空余时间|空档|时间够不够|(?:明天|今天|今晚|明晚|后天|这周|本周|下周|下星期|这个周末).+有空",
                text,
            )
        )
        and not re.search(r"设置|修改|记住|默认|偏好|锁定|第.+段.*(?:写|做|学习)", text)
    ):
        return dict(op="free", text=text)
    if re.search(
        r"可能|或许|只说|举例|(?<!识)别|不要|不想|暂不|没有|不是|先不|放弃|未必|如果|能否告诉|是否|要不要|说过|听说|禁止|暂时不|不需要|不用|没打算|不打算|不愿意|不准备|不希望|没让|还没说|只是问|为什么|确认过|我没|不可以|从没|^没|^不",
        text,
    ):
        return None
    index = re.search(INDEX, text)
    if (
        index
        and turn.displayed("gaps")
        and re.search(r"用|留|写|做|安排|排给|练习|复习", text)
        and not re.search(REMOVE + "|" + MOVE, text)
    ):
        return pick(turn, text, index)
    booking = re.search(BOOKING, text)
    adjust = re.search(MOVE, text)
    cancel = re.search(REMOVE, text)
    shift = re.search(SHIFT, text)
    if booking and (adjust or cancel or shift):
        # “调研计划” (a title) is different from “调研计划的计划” (a booking).
        if re.search(r"截止|due|ddl|到期|交作业|改标题|改名|改备注|的名称|的标题|的优先级|标为", text):
            return None
        if not index and re.match(
            r"^(?:把|将|设置|修改|我|的|默认|以后|每周)*(?:学习时[间段]|可用时段)", text
        ):
            return None
        scope = re.sub(INDEX, "", text)
        scope = re.sub(BOOKING, "", scope)
        if shift:
            delta = dates.minutes(re.fullmatch(dates.SPAN, shift[2]))
            if not delta or adjust or cancel or delta > 90 * 1440:
                return dict(
                    op="unclear",
                    message="请给出一个明确的位移时长，例如“把《实验报告》的学习时段推迟半小时”。",
                )
            if shift[1].startswith(("提", "往前")):
                delta = -delta
            return dict(
                op="booking",
                mode="move",
                scope=topic(scope.replace(shift[0], "")) or "它",
                index=dates.number(index[1]) if index else None,
                shift=delta,
            )
        scope = re.sub(MOVE + "|" + REMOVE, "", scope)
        return booking_request(turn, "remove" if cancel else "move", scope, index)
    if booking and re.search("往[前后]|提前|推迟|移除|延期|延后|后移|取消|清空", text):
        return dict(op="unclear", message="要调整哪一段学习？请说任务名和目标时间。")
    if re.search(r"取消|删掉|删除|改期|挪到|改到|改为|改成", text):
        if re.search(r"(?:晚[上间]?|下午|上午|今天|明天|今[晚早]|明[晚早])的?学习(?:取消|删掉|删除|$)", text):
            return dict(op="unclear", message="要取消哪项任务的第几段学习安排？请告诉我任务名。")
        return None
    if not re.search(dates.CLOCK, text) or not re.search(NEW + r"|留.{1,8}(?:分钟|小时)", text):
        return None
    if re.search(
        r"截止|交[给了上作]|要交|到期|ddl|计时|定时|每晚|工作日|周末|作息|设置|设为|设成|我一般|通常|固定|习惯|的是|学习时间|可用时间|学习时段|早报|收尾|有哪些|几项|查看|查询|什么|几份|列出|看看|安排了|还有|之前|以前|之后|超过|^记|^(?:建|添加|新增|创建)",
        text,
    ):
        return None
    if not re.search(dates.DAY, text) and not re.search(r"日历|留出|预留|预约|第.+段", text):
        return None
    return booking_request(turn, "book", text)


def label(start, end):
    return start.strftime("%m月%d日 %H:%M") + "–" + end.strftime("%H:%M")


def length(text):
    values = [dates.minutes(m) for m in re.finditer(dates.SPAN, text) if m[3] not in ("天", "周", "星期")]
    if len(values) > 1 or values and not 0 < values[0] <= 1440:
        raise ValueError()
    return values[0] if values else None


def topic(text):
    scope = re.sub(r"(?:加进|加到|加入|放进|排进|安排到|安排在|放到|安排进)日历|[,，。?？]", "", text)
    scope = re.sub(r"(?:安排到|安排在|安排一段|排在|留出|预留|预约|留|从|在|吧)+$", "", scope)
    scope = re.sub(
        r"^(?:给我|帮我|替我|给|为|把|将|在|用来|用|帮|一段|排给|留给|留出|留|时间段|安排到|安排在|安排一段|预留|预约|做一下|做|写|复习|准备|学习|放到|整理|拿来|我会|打算|想|计划|去|来|的|从)+",
        "",
        scope,
    ).removesuffix("的")
    return scope


def booking_request(turn, mode, text, index=None):
    day = None
    found = list(re.finditer(dates.DAY, text))
    if len(found) > 1 or re.search("下周末|(?:周|星期).+到(?:周|星期)|每天|每周", text):
        return dict(op="unclear", message=ADVICE)
    if found:
        day = dates.parse_day(found[0][0], turn.now.date()).isoformat()
    # Strip the date first. Otherwise the clock in 明晚八点 consumes 晚 and
    # leaks 明 into the task name. Preserve the period for both clock endpoints.
    if found:
        replacement = {"今晚": "晚上", "明晚": "晚上", "今早": "早上", "明早": "早上"}.get(found[0][0], "")
        text = text[: found[0].start()] + replacement + text[found[0].end() :]
    if re.search("下午|晚上|早上|上午|傍晚|中午", text) and not re.search(dates.CLOCK, text):
        return dict(op="unclear", message="请告诉我具体时刻，暂时没有移动原来的安排。")
    remaining, times = dates.time_filter(text, turn.now)
    minutes = length(remaining)
    scope = topic(re.sub(dates.SPAN, "", remaining))
    if re.search(r"分别|然后|并且|另外|再给|顺便|同时|接下来|明早|今晚|这周|下周", scope):
        return dict(op="unclear", message=ADVICE)
    if not scope:
        if mode == "book":
            return dict(op="unclear", message="要为哪项任务预留时间？" + ADVICE)
        scope = "它"
    start = times.get("earliest")
    end = times.get("latest")
    if start and end and end != start:
        interval = (
            datetime.fromisoformat("2000-01-01T" + end) - datetime.fromisoformat("2000-01-01T" + start)
        ).seconds // 60
        if minutes and minutes != interval:
            return dict(op="unclear", message="时段和时长对不上，先不写入。请核对起止时刻。")
        minutes = interval
    if mode == "book" and (not start or not minutes):
        return dict(op="unclear", message="需要具体的学习起止时间。" + ADVICE)
    if mode == "remove" and (day or times or minutes) or mode == "move" and not (day or start):
        return dict(op="unclear", message="请说出任务名和第几段学习安排。改期时再加上新的日期或时刻。")
    return dict(
        op="booking",
        mode=mode,
        scope=scope,
        index=dates.number(index[1]) if index else None,
        day=day,
        start=start,
        minutes=minutes,
        tentative=mode == "remove" or mode == "book" and not day,
    )


def pick(turn, text, index, reservation=None):
    choices = turn.displayed("gaps")
    i = dates.number(index[1]) - 1
    if not 0 <= i < len(choices):
        return dict(op="unclear", message="请选择刚才列出的空档编号。")
    start, end, revision, table = choices[i]
    if revision != version(turn.db, turn.uid) or table != version(turn.db, turn.uid, "timetable"):
        return dict(op="unclear", message="清单或课表有变化，请重新查一次空档。")
    left, right = datetime.fromisoformat(start), datetime.fromisoformat(end)
    if reservation and turn.now.timestamp() > reservation["expires"]:
        return dict(op="unclear", message="刚才列的空档已经过期，请重新查一次。")
    minutes = reservation.get("minutes") if reservation else length(text)
    if minutes and timedelta(minutes=minutes) > right - left:
        return dict(op="unclear", message="这段时间不够，请选更长的空档。")
    rest = re.sub(dates.SPAN, "", text.replace(index[0], "")).replace("空档", "")
    if re.search(dates.DAY + "|" + dates.CLOCK, rest):
        return dict(op="unclear", message="请直接指定一段时间，或只说空档编号和任务。")
    return dict(
        op="booking",
        mode="book",
        **(dict(ids=[reservation["task"]]) if reservation else dict(scope=topic(rest) or "它")),
        day=start[:10],
        start=start[11:16],
        minutes=minutes or int((right - left).total_seconds() // 60),
        tentative=True,
    )


def busy(turn, excluding=None):
    bookings, _ = planning_api._bookings(turn.tasks, set(), turn.now, turn.error)
    blocks = [
        (*planning_api.plan_interval(b), b.get("title") or "学习安排")
        for b in bookings
        if (b["taskId"], b["id"]) != excluding
    ]
    for event in timetable.occurrences(timetable.read(turn.db, turn.uid)["value"]):
        blocks.append(
            (
                *timetable.event_window(event),
                event["title"] + ("（考试日）" if event["kind"] == "exam" else ""),
            )
        )
    # An event with no recorded end time is a point, not an invented one-hour session.
    for task in turn.tasks:
        if (
            task.get("recycleBin")
            or task.get("status") in ("completed", "cancelled")
            or not task.get("eventAt")
        ):
            continue
        when = dates.moment(dict(eventAt=task["eventAt"]))
        if when and dates.deadline(dict(eventAt=task["eventAt"])).get("time"):
            blocks.append((when, when + timedelta(minutes=1), task["title"]))
    return sorted(blocks, key=lambda x: x[:2])


def free(turn, plan):
    text = plan["text"]
    task = None
    due = None
    if plan.get("scope"):
        rows, meta, error = selection.select(turn, dict(op="booking", scope=plan["scope"]), group=False)
        if error or len(rows) != 1 or not meta.get("exact"):
            turn.show_list("gaps", [])
            return reply(
                error or "要给哪一项任务留时间？请把课程和完整任务名一起告诉我。",
                "ask",
                items=[item(t) for t in rows[:8]],
            )
        task = rows[0]
        if (
            task.get("recycleBin")
            or task.get("status") in ("completed", "cancelled")
            or task.get("content_type") == "notice"
        ):
            turn.show_list("gaps", [])
            return reply("请先选一项还没完成的任务。", "ask")
        due = dates.moment(task, end=True)
    start, end, name, days = agenda.interval(text, turn.now)
    saved = bool(re.search("按.*学习时间|可用时段|我的学习时段|按.*学习时段", text))
    availability = workspace(turn.db, turn.uid, "availability", planning_api.DEFAULT)[0]
    first, last = agenda.bounds(
        text, (availability["startTime"], availability["endTime"]) if saved else ("08:00", "22:00"), free=True
    )
    without_clock, limits = dates.time_filter(text, turn.now)
    first = limits.get("earliest", first)
    last = limits.get("latest", last)
    point = first == last
    if point:
        last = "23:59"
    if first >= last or "before" in limits:
        return reply("请告诉我想查的起止时间，例如“明天下午三点到六点有哪些空档”。", "ask")
    minimum = plan.get("minutes") or length(without_clock) or 1
    if saved:
        first = max(first, availability["startTime"])
        last = min(last, availability["endTime"])
    taken = busy(turn)
    clock = turn.now.replace(second=0, microsecond=0)
    if turn.now > clock:
        clock += timedelta(minutes=1)
    slots = []
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        if (
            days
            and day.isoformat() not in days
            or saved
            and day.isoweekday() % 7 not in availability["weekdays"]
        ):
            continue
        lo = datetime.combine(day, time.fromisoformat(first), TZ)
        hi = datetime.combine(day, time.fromisoformat(last), TZ)
        if due:
            hi = min(hi, due)
        cursor = max(clock, lo)
        for left, right, _ in taken + [(hi, hi, "")]:
            if cursor >= hi:
                break
            if right <= cursor:
                continue
            limit = min(left, hi).replace(second=0, microsecond=0)
            if limit - cursor >= timedelta(minutes=minimum) and (not point or cursor == lo):
                slots.append((cursor, limit))
            if left >= hi:
                break
            cursor = max(cursor, right)
            if cursor.second or cursor.microsecond:
                cursor = cursor.replace(second=0, microsecond=0) + timedelta(minutes=1)
    # Only make the numbered rows addressable; keep cross-channel selection unambiguous.
    shown = slots[:12]
    rev = turn.snapshot["version"]
    table = version(turn.db, turn.uid, "timetable")
    turn.show_list("gaps", [[a.isoformat(), b.isoformat(), rev, table] for a, b in shown])
    times = first + " 起" if point else first + "–" + last
    note = (
        "已避开课表、考试日和学习安排。"
        if timetable.read(turn.db, turn.uid)["value"]
        else "还没有课表，只能参考已记下的安排。"
    )
    if any(t.get("eventAt") for t in turn.tasks):
        note += "活动只避开已知开始时刻，请预留活动时长。"
    text = f"{name} {times}"
    if slots:
        total = int(sum((b - a).total_seconds() / 60 for a, b in slots))
        text += f" 有 {len(slots)} 段空档，共 {total} 分钟。"
        if len(slots) > len(shown):
            text += "先列前 12 段。"
    else:
        text += f" 没找到{'连续 ' + str(minimum) + ' 分钟的' if minimum > 1 else ''}空档。"
    suggestions = []
    if task:
        title = f"《{task['title']}》"
        if task.get("course"):
            title = task["course"] + " · " + title
        if plan.get("inferred"):
            note = "我先按下午理解。" + note
        if due:
            # End-of-day is only the search boundary for a date-only entry.
            verb = "开始" if not task.get("due") and task.get("eventAt") else "截止"
            if dates.deadline(task).get("time"):
                note += f"{due:%m月%d日 %H:%M} {verb}。"
            else:
                note += f"{due:%m月%d日}{verb}，未设具体时间。"
        text = title + "，" + text
        minutes = plan.get("minutes")
        if shown:
            turn.context["list"]["reservation"] = dict(
                task=task["id"], minutes=minutes, expires=turn.now.timestamp() + 600
            )
            suggestions = [f"选第{i}段" for i in range(1, min(3, len(shown)) + 1)]
            if len(shown) == 1 and plan.get("reserve"):
                a, b = shown[0]
                count = int((b - a).total_seconds() // 60)
                return turn.ask(
                    f"要给{title}预留 {label(a, b)}（{count} 分钟）吗？截止时间不变。",
                    dict(
                        op="booking",
                        mode="book",
                        ids=[task["id"]],
                        version=rev,
                        day=a.date().isoformat(),
                        start=a.strftime("%H:%M"),
                        minutes=count,
                    ),
                    items=[item(task)],
                    details=[note],
                    links=[dict(target="calendar", label="查看日历", date=a.date().isoformat())],
                )
            duration = f"前 {minutes} 分钟" if minutes else "整个时段"
            note += f"回复“选第一段”可先预览{duration}。"
    return reply(
        text + note,
        suggestions=suggestions,
        details=[
            f"{n}. {label(a, b)}　{int((b - a).total_seconds() / 60)} 分钟"
            for n, (a, b) in enumerate(shown, 1)
        ],
        links=[
            dict(
                target="calendar", label="查看日历", date=(slots[0][0].date() if slots else start).isoformat()
            )
        ],
    )


def ensure_free(turn, start, end, excluding=None):
    if start < turn.now or end <= start or start.date() != end.date():
        raise turn.error(409, "只能预约尚未开始、在同一天内结束的时段。")
    for a, b, title in busy(turn, excluding):
        if start < b and a < end:
            raise turn.error(409, f"这段时间和《{title}》冲突，没有修改日历。可以先问我哪段时间有空。")


def check_undo(turn, change):
    # An intervening change to another task or timetable must not allow a restored
    # time slot to collide with a class, an exam or another study block.
    for row in change["changes"]:
        for prior in row.get("previous", {}).get("plans", []):
            if prior["id"] == change["booking"]:
                ensure_free(turn, *planning_api.plan_interval(prior), (row["id"], prior["id"]))


def apply(turn, plan, task, confirmed, exact):
    from .actions import snapshot_inverse

    mode = plan["mode"]
    blocks = task["plans"]
    if (
        task.get("recycleBin")
        or task.get("status") in ("completed", "cancelled")
        or task.get("content_type") == "notice"
    ):
        return reply("请选择还没完成的任务。", "ask")
    turn.begin()
    if version(turn.db, turn.uid) != turn.snapshot["version"]:
        raise turn.error(409, "任务有变化，请重新查看日历。")
    old = None
    if mode != "book":
        if not blocks:
            return reply("这项任务还没有学习时段，截止时间没变。" + ADVICE, "ask")
        index = plan.get("index")
        if index is None and len(blocks) == 1:
            index = 1
        if not index or not 1 <= index <= len(blocks):
            return reply(
                "要改哪一段？请说出任务名和第几段学习安排。",
                "ask",
                details=[
                    f"{n}. " + label(*planning_api.plan_interval(b)) for n, b in enumerate(blocks[:12], 1)
                ],
            )
        old = blocks[index - 1]
        if old.get("isLocked"):
            return reply(f"第 {index} 段已经锁定。请先解锁，再调整时间。", "ask")
        left, right = planning_api.plan_interval(old)
        if left <= turn.now:
            return reply("这段学习已开始，保留原来的记录。", "ask")
        start = left
        note = f"取消《{task['title']}》的学习时段 " + label(left, right)
        if mode == "move":
            note = f"把《{task['title']}》从 " + label(left, right) + " 改到 "
    else:
        note = f"给《{task['title']}》预留 "
    if mode != "remove":
        if plan.get("shift"):
            start = left + timedelta(minutes=plan["shift"])
        else:
            day = (
                date.fromisoformat(plan["day"])
                if plan.get("day")
                else left.date()
                if old
                else turn.now.date()
            )
            clock = time.fromisoformat(plan["start"]) if plan.get("start") else left.time()
            start = datetime.combine(day, clock, TZ)
        end = start + (timedelta(minutes=plan["minutes"]) if plan.get("minutes") else right - left)
        if old and start == left and end == right:
            return reply("这段学习已经在这个时间，日历没变。")
        if (due := dates.moment(task, end=True)) and end > due:
            return reply("这段学习会超过任务日期，请选更早的时间。截止时间没变。", "ask", items=[item(task)])
        ensure_free(turn, start, end, (task["id"], old["id"]) if old else None)
        note += label(start, end)
    if not confirmed and (not exact or plan.get("tentative")):
        if mode == "book":
            plan = dict(plan, day=start.date().isoformat())
        return turn.ask(
            "要" + note + "吗？任务和截止时间都会保留。",
            dict(plan, ids=[task["id"]], version=turn.snapshot["version"]),
            items=[item(task)],
        )
    with task_operations.task_write(turn.db, turn.uid, turn.error, expected=turn.expected) as (saved, _):
        current = next(t for t in saved["value"] if t["id"] == task["id"])
        if mode == "remove":
            current["plans"].pop(index - 1)
        else:
            values = dict(startAt=start.isoformat(), endAt=end.isoformat())
            if old:
                current["plans"][index - 1].update(values)
            else:
                current["plans"].append(
                    dict(
                        values,
                        id=turn.operation,
                        taskId=task["id"],
                        title=task["title"],
                        isLocked=False,
                        origin="manual",
                    )
                )
    turn.inverse = dict(snapshot_inverse([task], [current]), booking=old["id"] if old else turn.operation)
    turn.remember([current])
    return reply(
        "已" + note + "，截止时间没变。",
        "done",
        gesture="calendar",
        changed=["tasks"],
        items=[item(current)],
        links=[dict(target="calendar", label="查看日历", date=start.date().isoformat())],
    )
