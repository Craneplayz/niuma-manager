"""One message can request several distinct, one-off reminders with the same subject."""

from datetime import datetime
import re

from . import dates, nudges, selection
from .store import TZ, encode, muted, reply, token

CALL = re.compile(
    r"(?:在微信上?|通过微信|用微信|微信上?)?(?:提醒一下我|提醒我|告诉我|通知我|喊我|叫我|敲我|(?:给我发消息|发微信给我|给我发微信)(?:提醒我|告诉我|通知我)?|跟我说一声)(?:一下|一声)?"
)
SEP = re.compile(r"(?:还有|以及|然后|和|及|、|,)")
UNCLEAR = "我没分清每次提醒的时间，暂时没有设置。可以说“今晚八点和九点分别提醒我交表”。"


def message(label):
    """Extract the user's words without turning an empty call (叫我一下) into a note."""
    parts = CALL.split(label, maxsplit=1)
    return parts[1].strip(" ,，。") if len(parts) == 2 else ""


def times(parts, now):
    # “1小时、25小时、73小时后” shares the trailing 后.
    if all(re.fullmatch(rf"(?:过)?{dates.SPAN}(?:(?:之|以)?后)?", t) for t in parts):
        if not parts[-1].endswith("后"):
            return []
        return [nudges.timing(t, now)[0] for t in parts]
    # “周二和周四晚上八点” shares the clock. A new explicit
    # date breaks the carry of an earlier period in “今晚八点和明早七点”.
    last = re.fullmatch(rf"(?P<day>{dates.DAY})(?P<clock>{dates.CLOCK})", parts[-1])
    if last and all(re.fullmatch(dates.DAY, d) for d in parts[:-1]):
        parts = [d + last["clock"] for d in parts[:-1]] + parts[-1:]
    carry = {}
    targets = []
    for part in parts:
        if not re.fullmatch(rf"(?:{dates.DAY})?{dates.CLOCK}", part):
            return []
        target, day, _ = nudges.timing(part, now, carry)
        match = re.search(dates.CLOCK, part)
        period = match[1] or (
            "晚" if re.search("今晚|明晚", part) else "早" if re.search("今早|明早", part) else ""
        )
        if not re.search(dates.DAY, part):
            period = period or carry.get("period", "")
        carry = dict(day=day or target.date().isoformat(), period=period)
        targets.append(target)
    return targets


def parse(turn, plan):
    raw = plan["text"]
    masked = re.sub(selection.QUOTED, "《》", raw)
    calls = list(CALL.finditer(masked))
    if not calls:
        return None
    head = masked[: calls[0].start()].strip(",")
    if len(calls) > 1:
        return reply("不同的提醒内容请分开发，我先不设置。", "ask")
    if re.search("开始专注|开启专注|开个?计时|开始计时", head) and re.search("结束|到时", head):
        return reply(
            "要先开始计时，还是设置每次结束时的提醒？我还没开始计时。",
            "ask",
            suggestions=["开始专注", "每次专注结束时提醒我休息", "取消"],
        )
    # Ignore secondary dates in the message being delivered. A class lead
    # with multiple spans must not silently collapse to only the first one.
    spans = dates.spans(head)
    clocks = re.findall(dates.CLOCK, head)
    days = re.findall(dates.DAY, head)
    repeated_days = len(days) > 1 and not re.search(r"每(?:个)?(?:周|星期|礼拜)", head)
    if len(spans) < 2 and len(clocks) < 2 and not repeated_days:
        return None
    if (
        any(
            x in head
            for x in (
                "如果",
                "只要",
                "要是",
                "每",
                "当",
                "一旦",
                "的话",
                "若",
                "假如",
                "有课就",
                "有早八就",
                "有早8就",
                "有考试就",
            )
        )
        and len(clocks) < 2
        and len(spans) < 2
    ):
        return None
    lead = re.sub(
        "^(?:请|帮我|在|分别|各|再过|过|用微信|通过微信)*|(?:分别|各|各自|都|再|用微信|通过微信|在微信上)*$",
        "",
        head,
    )
    parts = SEP.split(lead)
    content = message(plan.get("label") or raw)
    if (
        len(parts) == 1
        and len(spans) == 2
        and (lead.endswith("后") or "过" in head)
        and re.fullmatch(rf"{dates.NUMBER}个?(?:小时|钟头)零?{dates.NUMBER}分钟?(?:以?后)?", lead)
    ):
        if 0 < spans[1] < 60 and 0 < sum(spans) <= 43200:
            return dict(plan, text=f"{sum(spans)}分钟后")
    if (
        not 2 <= len(parts) <= 10
        or not content
        or len(content) > 130
        or "《》" in head
        or re.search(r"如果|才提醒|只要|每当|一旦|的话|或者|分别在", content)
    ):
        return reply(UNCLEAR, "ask")
    targets = times(parts, turn.now)
    if not targets or any(t <= turn.now for t in targets):
        return reply(UNCLEAR, "ask")
    if len({t.strftime("%Y-%m-%d %H:%M") for t in targets}) != len(targets):
        return reply("有重复的提醒时刻，请核对时间。这次没有设置。", "ask")
    return dict(op="watch", text=raw, series=[t.timestamp() for t in sorted(targets)], content=content)


def prepare(turn, plan, rows, notice):
    confirmed = "series" in plan
    if not confirmed:
        plan = parse(turn, plan)
        if not plan or "series" not in plan:
            return plan
    targets = [datetime.fromtimestamp(t, TZ) for t in plan["series"]]
    if any(t <= turn.now for t in targets):
        return reply("确认时已有时刻过去了，整组都没设置。请重新说一次时间。", "ask")
    if len(rows) + len(targets) > 30:
        return reply(
            f"还可以设 {30 - len(rows)} 条提醒，这次需要 {len(targets)} 条。整组都没设置。",
            "ask",
            suggestions=["查看提醒规则"],
        )
    subject = plan["content"]
    stamps = [t.strftime("%Y-%m-%d %H:%M") for t in targets]
    labels = [f"{stamp} 提醒我{subject}" for stamp in stamps]
    if any(row["label"] in labels for row in rows):
        return reply("已有相同时间和内容的提醒。这次没有再添加。", "ask", suggestions=["查看提醒规则"])
    details = [
        stamp + ("　免打扰，仅留在对话" if muted(turn.prefs, t) else "") for stamp, t in zip(stamps, targets)
    ]
    message = (
        f"已设好 {len(labels)} 次提醒，{subject}。"
        if confirmed
        else f"按以下 {len(labels)} 个时间提醒你“{subject}”吗？"
    )
    message, links = notice(turn, plan, message)
    if not confirmed:
        return turn.ask(message, plan, details=details, links=links)
    turn.begin()
    keys = []
    for i, (t, label) in enumerate(zip(targets, labels), 1):
        spec = dict(
            event="clock",
            date=t.date().isoformat(),
            time=t.strftime("%H:%M"),
            notBefore=t.timestamp(),
            sequence=[i, len(labels)],
        )
        if re.search("今天|明天|后天|今晚|明晚|明早|昨天", subject) and t.date() != turn.now.date():
            spec["createdDay"] = turn.now.strftime("%m月%d日")
        key = token()
        turn.db.execute(
            "INSERT INTO butler_rules VALUES(?,?,?,?,?)", (turn.uid, key, label, encode(spec), "[]")
        )
        keys.append(key)
    turn.inverse = dict(kind="rule", series=keys)
    return reply(
        message,
        "done",
        details=details,
        changed=["rules"],
        links=links,
        gesture="remind",
        suggestions=["查看提醒规则"],
    )


def undo(turn, keys):
    count = 0
    for key in keys:
        if turn.db.execute("DELETE FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, key)).rowcount:
            count += 1
            turn.db.execute(
                "DELETE FROM butler_outbox WHERE user_id=? AND purpose=?", (turn.uid, "rule:" + key)
            )
    if not count:
        raise turn.error(409, "这组提醒都已取消或触发。")
    return reply(f"已撤回剩余的 {count} 次提醒。已触发的消息会保留。", "done", changed=["rules"])
