"""Dates in the same Beijing civil time used by task due fields and reminders."""

from datetime import date, datetime, time, timedelta
import re
import unicodedata

from task_bulk import deadline
from .store import TZ

DIGITS = "零一二三四五六七八九"
NUMBER = r"(?:[0-9]{1,4}|[零〇一二两三四五六七八九十百]{1,5})"
WEEKDAY = r"(?:(?:上上|下下|上|下|本|这)个?)?(?:周|星期|礼拜)[一二三四五六日天1-7]"
RELATIVE = r"大后天|后天|后日|明天|明日|明早|明晚|今天|今日|今早|今晚|昨天|昨日|前天"
DAY = (
    rf"(?:{RELATIVE}|{WEEKDAY}|(?:{NUMBER})天[前后]|(?:\d{{4}}[-/.年])?\d{{1,2}}[-/.月]\d{{1,2}}(?:日|号)?"
    rf"|(?:下个?月|本月|这个?月)?{NUMBER}[号日])"
)
PERIOD = r"(凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|晚间|夜里|早|晚)"
CLOCK = rf"{PERIOD}?\s*({NUMBER})(?:[:：]([0-9]{{1,2}})|[点時时](半|一刻|三刻|{NUMBER}分?)?)"
SPAN = rf"({NUMBER}|半)\s*(个半|个)?(分钟|分|小时|钟头|刻钟|天|周|星期|[mh])"
LABEL = {
    "overdue": "已过期",
    "undated": "没设日期",
    "date_only": "只写了日期",
    "all": "全部",
    "near": "未来 7 天",
    "today": "今天",
    "tomorrow": "明天",
    "this_week": "这周",
    "next_week": "下周",
}


def normalize(text):
    return unicodedata.normalize("NFKC", text).strip()


def norm(text):
    return re.sub(r"\s+", "", normalize(text or "").casefold())


def number(value):
    value = value.replace("两", "二").replace("〇", "零")
    if value.isascii() and value.isdigit():
        return int(value)
    if not value:
        return 0
    for unit, amount in (("百", 100), ("十", 10)):
        if unit in value:
            left, right = value.split(unit, 1)
            return (number(left) if left else 1) * amount + number(right)
    return int("".join(str(DIGITS.index(v)) for v in value))


def minutes(match):
    n, half, unit = match.groups()[:3]
    n = 0.5 if n == "半" else number(n) + (0.5 if half == "个半" else 0)
    scale = {"刻钟": 15, "天": 1440, "周": 10080, "星期": 10080, "小时": 60, "钟头": 60, "h": 60}
    return int(n * scale.get(unit, 1))


def spans(text):
    return [minutes(m) for m in re.finditer(SPAN, text)]


def parse_clock(match, period=""):
    part, hour, minute, tail = match.groups()[:4]
    h = number(hour)
    if minute:
        m = int(minute)
    elif tail in ("半", "一刻", "三刻"):
        m = {"半": 30, "一刻": 15, "三刻": 45}[tail]
    else:
        m = number((tail or "").rstrip("分"))
    part = part or period
    if part in ("晚", "下午", "晚上", "傍晚", "夜里", "晚间") and 0 < h < 12:
        h += 12
    if part == "中午" and 1 <= h <= 4:
        h += 12
    if part == "凌晨" and h == 12:
        h = 0
    return time(h, m).strftime("%H:%M")


def parse_day(raw, today):
    relative = {
        "大后天": 3,
        "后天": 2,
        "后日": 2,
        "明天": 1,
        "明早": 1,
        "明日": 1,
        "明晚": 1,
        "今天": 0,
        "今日": 0,
        "今晚": 0,
        "今早": 0,
        "昨天": -1,
        "昨日": -1,
        "前天": -2,
    }
    if raw in relative:
        return today + timedelta(days=relative[raw])
    if raw.endswith(("天后", "天前")):
        return today + timedelta(days=number(raw[:-2]) * (1 if raw.endswith("后") else -1))
    if re.fullmatch(WEEKDAY, raw):
        last = raw[-1].replace("天", "日")
        day = int(last) - 1 if last.isdigit() else "一二三四五六日".index(last)
        offset = day - today.weekday()
        if raw.startswith(("下", "上")):
            offset += 7 * (raw.count("下") - raw.count("上"))
        elif offset < 0 and not raw.startswith(("本", "这")):
            offset += 7
        return today + timedelta(days=offset)
    parts = re.split(r"[-/.年月]", raw.rstrip("号日"))
    if len(parts) == 3:
        return date(*map(int, parts))
    if len(parts) == 2 and parts[0].isdigit() and parts[0].isascii():
        month, day = map(int, parts)
        return date(today.year + int((month, day) < (today.month, today.day)), month, day)
    day = number(parts[-1])
    shift = raw.startswith("下") or len(parts) == 1 and day < today.day
    month = today.month + int(shift)
    return date(today.year + int(month > 12), (month - 1) % 12 + 1, day)


def extract(text, now):
    """Return explicit date/time and remainder; never supply a fictional end-of-day clock."""
    text = normalize(text)
    found = re.search(DAY, text)
    day, clock, period = None, None, ""
    if found:
        day = parse_day(found[0], now.date()).isoformat()
        if found[0] in ("明晚", "今晚"):
            period = "晚"
        text = text[: found.start()] + text[found.end() :]
    match = re.search(CLOCK, text)
    if match:
        clock = parse_clock(match, period)
        text = text[: match.start()] + text[match.end() :]
    return day, clock, text.strip()


def due_text(text):
    """Remove padding at date/time units only. Keep title spaces and separate digits intact."""
    text = normalize(text)
    digit = r"[0-9零〇一二两三四五六七八九十]"
    text = re.sub(rf"(?<={digit})[ \t]+(?=[年月日号点时時分:])", "", text)
    text = re.sub(rf"(?<={digit}[年月点时時:])[ \t]+(?={digit}|半|一刻|三刻)", "", text)

    text = re.sub(
        r"([零〇一二三四五六七八九]{4})年(?=[0-9一二三四五六七八九十])",
        lambda m: f"{number(m[1]):04}年",
        text,
    )

    def month_day(match):
        return f"{number(match[1])}月{number(match[2])}{match[3]}"

    # Without the day unit '一月二' could be the beginning of a title.
    return re.sub(rf"({NUMBER})月({NUMBER})([号日])", month_day, text)


def due_parts(raw, now):
    """Keep unresolved day parts for a follow-up. Quoted titles are already opaque."""
    raw = due_text(raw)
    day, clock, rest = extract(raw, now)
    found = re.search(DAY, raw)
    period = ""
    if not clock:
        if found and found[0] in ("明晚", "今晚", "今早", "明早"):
            period = "晚上" if found[0][-1] == "晚" else "早上"
        else:
            # Keep title words like 晚自习 and 早读 intact.
            hint = re.search(
                r"凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|晚间|夜里|[早晚](?=前|交|$|[,，])", rest
            )
            if hint:
                period = hint[0]
                rest = (rest[: hint.start()] + rest[hint.end() :]).strip()
                if period == "中午":
                    clock, period = "12:00", ""
    if re.search(r"凌晨|早上|早晨|上午|中午|下午|傍晚|晚上|晚间|夜里", rest) and (clock or period):
        raise ValueError("multiple day parts")
    return day, clock, rest, period


def moment(task, *, end=False):
    due = deadline(task)
    try:
        day = date.fromisoformat(due["date"])
        clock = time.fromisoformat(due["time"]) if due.get("time") else (time.max if end else time.min)
        return datetime.combine(day, clock, TZ)
    except (ValueError, TypeError, KeyError):
        return None


def overdue(task, now):
    due = moment(task, end=True)
    return bool(due and due <= now)


def expand_ranges(text):
    """Called after masking titles so names containing dates remain literal."""
    text = re.sub("今明(?:两|2)?天|这两天|这两日|今明两日", "今天和明天", text)
    text = re.sub("明儿(?:个)?", "明天", text)
    text = re.sub(r"(周|星期|礼拜)([一二三四五六日天])([上下本这])(?:周|星期|礼拜)(?=的)", r"\3周\2", text)
    return re.sub(rf"(?:从)?(?:今天|今日|现在)起?({NUMBER})天以?内", r"未来\1天", text)


def window(text, now):
    text = expand_ranges(text)
    today = now.date()

    def dates(start, stop, label):
        return dict(start=start.isoformat(), stop=stop.isoformat(), label=label)

    if re.search(
        "没(?:有)?(?:设|写|填)?(?:截止|日期|时间|ddl)|无(?:截止|日期|期限|ddl)|未(?:设|写|填)(?:截止|日期|时间)|没有期限",
        text,
    ):
        return dict(kind="undated", label=LABEL["undated"])
    if re.search("只(?:有|写了?)日期|没(?:有)?(?:写|填|设)?(?:具体时间|几点)", text):
        return dict(kind="date_only", label=LABEL["date_only"])
    if re.search("逾期|过期|超期|超时|迟交|过了截止|已经截止|已截止|overdue", text):
        return dict(kind="overdue", label=LABEL["overdue"])
    span = re.search(rf"(未来|接下来|最近|近|过去)({NUMBER})(天|周|个?星期|个?礼拜)", text)
    if span:
        delta = timedelta(days=number(span[2]) * (1 if span[3] == "天" else 7) - 1)
        if span[1] == "过去":
            return dates(today - delta, today, span[0])
        return dates(today, today + delta, span[0])
    explicit = list(re.finditer(DAY, text))
    if explicit:
        start = parse_day(explicit[0][0], today)
        if len(explicit) == 2:
            between = text[explicit[0].end() : explicit[1].start()]
            if re.match("之后|以后", between) and re.match("之前|以前", text[explicit[1].end() :]):
                finish = parse_day(explicit[1][0], today)
                if finish <= start:
                    raise ValueError()
                return dates(
                    start + timedelta(days=1),
                    finish - timedelta(days=1),
                    explicit[0][0] + "之后、" + explicit[1][0] + "之前",
                )
        if len(explicit) == 2 and re.search("到|至|~|-", text[explicit[0].end() : explicit[1].start()]):
            finish = parse_day(explicit[1][0], today)
            if finish < start and not explicit[1][0].startswith(("上", "下", "本", "这")):
                finish += timedelta(days=7)
            return dates(start, finish, explicit[0][0] + "至" + explicit[1][0])
        if len(explicit) > 1:
            return dict(
                days=[parse_day(m[0], today).isoformat() for m in explicit],
                label="、".join(m[0] for m in explicit),
            )
        prefix = text[: explicit[0].start()]
        suffix = text[explicit[0].end() :]
        if re.match("之前|以前|前", suffix) or prefix.endswith("截至"):
            if start > today and not re.search("逾期|过期|过去|回收站|之前的全部|已经|以前的全部", text):
                return dates(today, start, "今天至" + explicit[0][0] + "（含）")
            return dates(date.min, start, explicit[0][0] + "前")
        if re.match("之后|以后", suffix):
            return dates(start + timedelta(days=1), date.max, explicit[0][0] + "之后")
        return dates(start, start, explicit[0][0])
    week = re.search(r"(?:(上上|下下|上|下|本|这)个?)?(?:周|星期|礼拜)(末)?|nextweek|thisweek", text)
    if week:
        monday = today - timedelta(days=today.weekday())
        offset = week[0].count("下") - week[0].count("上") + int(week[0] == "nextweek")
        monday += timedelta(weeks=offset)
        return dates(monday + timedelta(days=5 if week[2] else 0), monday + timedelta(days=6), week[0])
    month = re.search(r"上个?月|下个?月|本月|这个?月", text)
    if month:
        start = today.replace(day=1)
        if month[0].startswith("下"):
            start = (start + timedelta(days=32)).replace(day=1)
        elif month[0].startswith("上"):
            start = (start - timedelta(days=1)).replace(day=1)
        return dates(start, (start + timedelta(days=32)).replace(day=1) - timedelta(days=1), month[0])
    if re.search(r"最近|近期|即将|快(?:要)?(?:到|截止|交)|临近|临期|接下来|这几天", text):
        return dates(today, today + timedelta(days=6), LABEL["near"])
    return {}


def in_window(task, filt, now):
    if not filt:
        return True
    stamp = moment(task)
    if filt.get("kind") == "undated":
        return stamp is None
    if not stamp:
        return False
    if filt.get("kind") == "overdue":
        return overdue(task, now)
    if filt.get("kind") == "date_only":
        return not deadline(task).get("time")
    day = stamp.date().isoformat()
    if "days" in filt:
        return day in filt["days"]
    return filt["start"] <= day <= filt["stop"]


# Resolve intraday boundaries separately. A missing time is not midnight, so
# date-only tasks do not match "下午三点前" or "未来两个小时".
HORIZON = rf"(?:(?:过去|接下来|未来|近|最近|接着|随后|从现在起)({NUMBER}|半)(?:个)?(小时|分钟|钟头)(?:内|以内)?|({NUMBER}|半)(?:个)?(小时|分钟|钟头)(?:内|以内))"


def time_filter(text, now, *, history=False):
    window = re.search(
        rf"(?:还剩|未来|接下来|再过)({NUMBER})(?:小时|分钟)?(?:到|至|-|~)({NUMBER})(小时|分钟)", text
    )
    if window:
        start, finish = number(window[1]), number(window[2])
        if start >= finish:
            raise ValueError()
        step = timedelta(minutes=60 if window[3] == "小时" else 1)
        return text.replace(window[0], ""), dict(
            after=now + start * step, before=now + finish * step, label=window[0]
        )
    horizon = re.search(HORIZON, text)
    if horizon:
        magnitude = horizon[1] or horizon[3]
        unit = horizon[2] or horizon[4]
        n = 0.5 if magnitude == "半" else number(magnitude)
        delta = timedelta(minutes=n * (1 if unit == "分钟" else 60))
        if n <= 0:
            raise ValueError()
        past = (
            horizon[0].startswith("过去")
            or history
            and not re.match("接下来|未来|接着|随后|从现在起", horizon[0])
        )
        after, before = (now - delta, now) if past else (now, now + delta)
        return text.replace(horizon[0], ""), dict(after=after, before=before, label=horizon[0])
    start = re.search(r"(凌晨|早上|上午|中午|下午|傍晚|晚上)(?:到|至|~|-)(?=" + CLOCK + ")", text)
    if start:
        # A period followed by a clock is a range, not an equality at the end.
        edge = {
            "凌晨": "00:00",
            "早上": "05:00",
            "上午": "00:00",
            "中午": "11:00",
            "下午": "12:00",
            "傍晚": "17:00",
            "晚上": "18:00",
        }
        text = text[: start.start()] + edge[start[1]] + "至" + text[start.end() :]
    clocks = list(re.finditer(CLOCK, text))
    if not clocks:
        return text, {}
    if len(clocks) > 2:
        raise ValueError()
    first = clocks[0]
    period = "晚" if re.search("今晚|明晚", text[: first.start()]) else ""
    clock = parse_clock(first, period)
    head, tail = text[: first.start()], text[first.end() :]
    if len(clocks) == 2:
        other = clocks[1]
        if not re.fullmatch("到|至|-|~|和", text[first.end() : other.start()]):
            raise ValueError()
        end = parse_clock(other, first[1] or period)
        if not clock < end:
            raise ValueError()
        return head + text[other.end() :], dict(earliest=clock, latest=end, label=clock + "–" + end)
    if re.match(r"(?:之|以)?[前后]|起", tail):
        mark = re.match(r"(?:之|以)?[前后]|起", tail)
        before = "前" in mark[0]
        return head + tail[mark.end() :], dict(
            **({"latest": clock} if before else {"earliest": clock}), label=clock + mark[0]
        )
    return head + tail, dict(earliest=clock, latest=clock, label=clock)


def within_clock(task, filt):
    when = moment(task)
    if not when or not deadline(task).get("time"):
        return False
    if "before" in filt:
        return filt["after"] < when <= filt["before"]
    return filt.get("earliest", "00:00") <= when.strftime("%H:%M") <= filt.get("latest", "23:59")
