"""Build explicit, reviewable task lists without dropping a second title or date."""

import re

from . import changes, dates, selection
from .dates import NUMBER, SPAN, norm, number

TRIM = " ，,。!！?？、:：～~"
CREATE = r"(?:新建|新增|创建|添加|加上?|记下|记一下|建|帮我记|记(?:一?[个件]事儿?|个|一条|一件)|录入)(?:一?[件条个份]|一个新的|一项|下|新的?|一个)?(?:待办事项|待办|任务|作业|事项|日程)?(?:名字叫|名称为|叫做|叫|是|为)?"
LEAD = r"(?:在)?(?:截止前|到期前|提前)\s*" + SPAN
NUDGE = r"(?:给我|向我|微信)?(?:提醒|通知|叫)(?:我|一下我?|我一下)?"
LEAD_CLAUSE = rf"(?:{LEAD}\s*{NUDGE}|{NUDGE}\s*{LEAD})"


def create(original, now):
    core = re.sub("^(?:帮我|请|我想|我要|给我|在清单里|往清单里)*", "", original)
    matched = re.match(CREATE, core)
    if not matched or re.match("加入|加到|加进|加入到|记住|建[议筑]|加油|加个?提醒", core):
        return None
    title = core[matched.end() :].strip(TRIM)
    if matched[0] in ("加", "建") and not re.search(
        rf"任务|作业|待办|日程|事项|一条|一下|个|件|{NUMBER}[项条份]", core
    ):
        return None
    if not title:
        return dict(op="request_title")
    count = re.match(
        rf"^({NUMBER})[件条项个份](?:新的?)?(?:待办事项|待办|任务|事项|日程|作业)?(?:分别是|分别为)?", title
    )
    requested = number(count[1]) if count else None
    if count:
        title = title[count.end() :].strip(TRIM)
    title = dates.due_text(title)
    return _list(title, now, requested) or _single(title, now)


def _ask(reason):
    return dict(
        op="unclear",
        message=reason + "我还没添加。可以说“新建任务《调研》和《答辩》周五交”，日期不同就每行写一项。",
    )


def _list(text, now, requested):
    """Only split outside titles. Never turn a partial parse into a single write."""
    quoted = list(re.finditer(selection.QUOTED, text))
    outside = re.sub(selection.QUOTED, lambda m: "_" * len(m[0]), text)
    starts = list(re.finditer(dates.DAY, outside))
    # A week or a month is not an exact day. Otherwise the parser could assign
    # the other task's only precise date to the whole sentence.
    remainder = re.sub(dates.DAY, " ", outside)
    if re.search(
        r"(?:本|这|下下?|上)个?(?:周|星期|礼拜|月)(?:末|初|底|[交要前做写完内,，\s]|$)|周末|月底", remainder
    ):
        return _ask("还需要每项任务具体哪天截止。")
    if requested is not None and not 1 <= requested <= 10:
        return _ask("一次能核对 1 到 10 项。")
    if len(quoted) > 10:
        return _ask("一次最多能核对 10 项。")
    glue = r"(?:和|与|跟|以及|还有|、|,|，|及|并|加上|\+)"
    if len(quoted) >= 2 and all(
        re.fullmatch(glue, norm(text[left.end() : right.start()])) for left, right in zip(quoted, quoted[1:])
    ):
        # A list of quoted names, all sharing one set of fields.
        prefix, suffix = text[: quoted[0].start()], text[quoted[-1].end() :]
        pieces = [prefix + m[0] + suffix for m in quoted]
    else:
        hard = r"[;\n；]+"
        explicit = requested is not None and requested != 1
        many = explicit or len(quoted) > 1 or len(starts) > 1
        if not many and not re.search(hard, outside):
            if re.search(
                r"[,，、](?:再|然后|另外|还要|和)?(?:帮我)?(?:再)?(?:新建|添加|新增|创建)(?:个|[一两]条)?(?:任务|待办)",
                outside,
            ):
                many = True
            elif not re.search(r"、", outside):
                return None
        pattern = hard + r"|、"
        if many:
            # Commas introducing a reminder / metadata belong to the preceding item.
            pattern += r"|[,，](?!\s*(?:提前|截止前|到期前|提醒|课程|科目|优先级|高优先级|低优先级))"
            if len(quoted) > 1:
                pattern += r"|(?:以及|还有|和|跟|与)(?=\s*_)"
            elif explicit and not quoted:
                pattern += r"|(?:以及|还有|和|跟|与)"
        cuts = list(re.finditer(pattern, outside))
        if not cuts:
            if len(quoted) > 1 or explicit or len(starts) > 1:
                return _ask("我没分清任务名和各自的日期。")
            return None
        pieces = []
        start = 0
        for cut in cuts:
            pieces.append(text[start : cut.start()])
            start = cut.end()
        pieces.append(text[start:])
        if len(starts) == 1 and len(quoted) < 2 and not re.search(hard, outside):
            # For unquoted lists only infer a common date when it is marked.
            shared = re.search(r"(?:全部|都|统一)(?:在|于)?(?=" + dates.DAY + r")", outside)
            if not shared:
                return _ask("只有一个日期，没听清是给哪几项的。")
            common = text[shared.end() :]
            if shared.start() < cuts[-1].end():
                return _ask("请把共用的日期放在列表末尾。")
            pieces[-1] = text[cuts[-1].end() : shared.start()]
            pieces = [p.strip(TRIM) + " " + common for p in pieces]
    if requested is not None and len(pieces) != requested:
        return _ask(f"你说了 {requested} 项，我只能分出 {len(pieces)} 项。")
    if not 2 <= len(pieces) <= 10:
        return _ask("一次最多能核对 10 项。")
    entries = []
    for raw in pieces:
        part = re.sub(
            r"^(?:然后|另外|再|还要)?(?:帮我)?(?:新建|添加|新增|创建)(?:个|一条)?(?:任务|待办)",
            "",
            raw.strip(TRIM),
        )
        if not part or len(re.findall(selection.QUOTED, part)) > 1:
            return _ask("我没有分清每一项。")
        entry = _single(part, now, strict=True)
        if (
            entry["op"] != "create"
            or not 1 <= len(entry["title"].strip()) <= 240
            or entry.get("period")
            or (entry.get("time") or "lead" in entry)
            and not entry.get("date")
            or entry.get("lead", 0) % 1440
            and not entry.get("time")
        ):
            return _ask("我没有分清每项的标题、日期或提醒时间。")
        entries.append(entry)
    return dict(op="create_batch", entries=entries)


def _single(title, now, *, strict=False):
    quoted = re.search(selection.QUOTED, title)
    if quoted:
        # A book title can be part of a longer task such as 写《围城》读后感.
        if "\ufffc" in title:
            return _ask("请核对任务名。")
        title = title.replace(quoted[0], "\ufffc", 1)
    lead = None
    offset = re.search(rf"[,，\s]*(?:并且|并|然后|另外|记得|顺便|再)?\s*{LEAD_CLAUSE}(?:吧|哦)?$", title)
    if offset:
        lead = dates.spans(offset[0])[0]
        title = title[: offset.start()].strip(TRIM)
    if re.search(r"提醒我|通知我|给我提醒|提前.+提醒|设个?提醒", title):
        return dict(
            op="unclear",
            message="要给新任务设提醒吗？请给我一个截止时间和提前量，比如“新建任务《报告》周五晚八点截止，提前两小时提醒我”。",
        )
    title = re.sub(r"^(?:我有个事|有个事|有个待办|我得|有件事)[,，]?", "", title)
    # Preserve the verb, but avoid turning “文献报告周五交” into “文献报告交”.
    due_at_end = re.fullmatch(
        rf"(.+?)[,，\s]*(?:在)?({dates.DAY}\s*(?:{dates.CLOCK})?)\s*(?:前|之前)?(?:提交|交)(?:一下)?", title
    )
    if due_at_end and not re.search(dates.DAY, due_at_end[1]) and not quoted:
        title = "交" + due_at_end[1].strip(TRIM) + " " + due_at_end[2]
    estimates = list(changes.ESTIMATE.finditer(title))
    estimate = None
    if estimates:
        part = estimates[0]
        estimate = dates.minutes(re.fullmatch(SPAN, part["length"]))
        if (
            len(estimates) > 1
            or not 0 < estimate <= 100000
            or re.match(r"(?:到|至|~|-|—|或|和)" + changes.LENGTH, title[part.end() :])
        ):
            return dict(op="unclear", message="每项任务请给一个明确的预计用时。我先不添加。")
        title = (title[: part.start()].rstrip(TRIM) + " " + title[part.end() :].lstrip(TRIM)).strip()
    try:
        day, clock, title, period = dates.due_parts(title, now)
    except ValueError:
        return dict(op="unclear", message="没能确定截止时间。请给我一个明确的日期和时刻。")
    if day:
        title = re.sub(
            r"^(?:我得|我要|我需要|我会(?=去|参加)|我(?=交|参加|去|把|跟)|我?有一?[个场次节件])", "", title
        )
    title = re.sub(r"^(?:[,，:\s]|之前|以前|我得|我需要)+", "", title)
    if re.search(dates.DAY + "|" + dates.CLOCK, title):
        return dict(
            op="unclear", message="这里有多个时间。请告诉我一项任务的截止时间，或说“识别”后粘贴整段内容。"
        )
    priority = re.search("高优先级|低优先级|优先级高|优先级低|紧急", title)
    if priority:
        title = title.replace(priority[0], "")
    course = re.search(r"(?:课程|科目)(?:是|为|[:=])\s*([^,，\s]+)", title)
    if course:
        title = title.replace(course[0], "")
    title = re.sub(
        r"^(?:[,:\s]|截止(?:时间|日期)?(?:是|为|到)?|之前|以前|前|提醒我|记得|要|需要|叫做|标题是|标题为)+",
        "",
        title,
    )
    title = re.sub(
        r"(?:[,:\s]|截止(?:时间|日期)?(?:是|为|到)?|到期|之前|前交|前完成|前提交|要交|交上去|due|ddl)+$",
        "",
        title,
        flags=re.I,
    )
    if quoted:
        remainder = title.replace("\ufffc", "")
        if re.fullmatch(
            r"(?:均|一起|一并|都|全部|统一|在|于|要|交|提交|完成|前|之前|最晚|应|截止|到期|的任务|[,，:：\s])*",
            remainder,
        ):
            title = quoted[1]
        elif strict or re.search(r"[,，;；]|还要|提醒|然后|并且|只要|别再|不要|除了|顺便|添加", remainder):
            return _ask("我没有分清这是一项还是多项任务。")
        else:
            title = title.replace("\ufffc", quoted[0]).strip(TRIM)
    else:
        title = re.sub("的任务$", "", title.strip(TRIM))
    if not quoted and day:
        title = re.sub(r"^把(.+?)(?:交一下|交上去|提交一下|提交了|交了)$", r"交\1", title)
    return dict(
        op="create",
        title=title,
        date=day,
        time=clock,
        course=course[1] if course else None,
        priority="medium" if not priority else "low" if "低" in priority[0] else "high",
        **({"lead": lead} if lead is not None else {}),
        **({"estimatedMinutes": estimate} if estimate else {}),
        **({"period": period} if period else {}),
    )
