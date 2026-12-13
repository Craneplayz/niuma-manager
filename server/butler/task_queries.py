"""Read-only task questions. Sorting, estimates and summaries never become write selectors."""

from collections import Counter
from datetime import datetime
import re

from . import dates
from .store import TZ


# A time needed for work is independent of a deadline or an alarm. Parse it
# before the calendar filter and only in the presence of an explicit cue.
DURATION = rf"(?:{dates.NUMBER}|半)(?:个半|个)?(?:分钟|分|小时|钟头|刻钟|[mh])"
ESTIMATE = r"(?:预计|预估|估计|估算|大约|大概)?(?:消?耗时间?|时长|用时|需要的?时间|花费时间|要花(?:多少)?时间)|(?:预计|预估|估时|估计)(?:时间)?"
ORDER = r"从(?:高到低|低到高|长到短|短到长|早到晚|晚到早|多到少|少到多)|升序|倒序|降序|逆序|正序|由(?:高到低|低到高|长到短|短到长|早到晚|晚到早)"
FIELD = r"优先级|重要(?:性|程度)|紧急(?:性|程度)|(?:截止|到期)(?:日(?:期)?|时间)?|日期|时间|(?:预计|估计|预估)?(?:耗时|用时|时长)|估时|创建时间|添加时间"
SORT_END = r"(?:重新)?(?:排(?:个?序|一?下|列|好|一排)?|列(?:一下|出来|出)|展示|显示|给我看|看看|看|整理(?:一?下)?|顺序)"
SORT = re.compile(
    rf"(?:再|改为|改成|重新)?(?:按(?:照)?(?P<key>{FIELD})(?:的)?(?:先后)?(?P<order>{ORDER})?(?:的?顺序)?(?:{SORT_END})?"
    rf"|(?P<bare>{FIELD})(?P<direction>{ORDER})(?:{SORT_END})?)"
)
GROUP = re.compile(
    r"(?:再|分别)?(?:按(?:照)?|根据|分)(?P<field>天数?|日期|日|每天|截止(?:日(?:期)?|时间)|科目|课程|课|来源|数据来源|状态|进度|优先级)"
    r"(?:来|分别)?(?P<verb>归(?:类|一下|一归)|分(?:类|组|开|一下)|[汇总小]结|统计|汇总|算一下|数一下|给我看看|列(?:出|一下)?|显示)"
)
PEAK = re.compile(
    r"哪(?:一)?天(?:的)?(?:任务|作业|事儿?|ddl|截止|要交的|最)?(?:最多|最忙|忙|最挤)|(?:任务|作业|ddl|事)最多的(?:是)?哪(?:一)?天"
)
COURSE_PEAK = re.compile(
    r"哪(?:一)?(?:门课(?:程)?|科)(?:的)?(?:任务|作业|事儿?|ddl|截止|要交的)?(?:最多|最忙)|(?:任务|作业|ddl|事)最多的(?:是)?哪(?:一)?门课(?:程)?"
)
BUDGET = re.compile(
    rf"(?:只(?:剩下?|有|能腾出|能抽出)|还剩下?|抽得出|有空|腾得出|能腾出|未来|接下来)({DURATION})(?:的?空闲时间|的?时间|可用|空档|空闲)?"
)
ASK_WORK = r"(?:可以|能|适合|建议|该|先|优先|过来)?(?:做|写|干|搞定|完成|处理)(?:完|些|点|一点|哪些|哪几[项份件条]|哪个|什么|啥|哪件|好|的)"
FINISH = r"(?:写完|干完|做得完|搞定|干掉|做完|完成|解决|弄完|处理完)"
WORK_FINISH = rf"(?:就)?(?:能够?|可以|可|来得及){FINISH}"
# "预计用时半小时内完成" describes a workload. "过去半小时内完成"
# is a historical question and must keep its completion-time filter.
WITHIN_ESTIMATE = re.compile(rf"(?:{ESTIMATE})在?{DURATION}以?内(?P<verb>{FINISH})")
LAST = re.compile(
    r"^(?:(?:再|重新|换成|现在|那|用|把|将|按|这些|它们|这几项|这几条|上面那些|就|从|都|呢|吧|给|的|我|看看|一下|显示|列出来)|[\W_])*$"
)
MISSING = re.compile(
    r"(?:还)?(?:尚未|没(?:有)?|未|无)(?:填|写|设置?|标|估过)?(?:了)?(?:预计|预估)?(?:用时|时长|耗时|估时|预计时间|预估时间)"
)
OVER = r"多于|大于|超过|高于|长于|超出"
UNDER = r"小于|少于|短于|不到|低于|不满"
AT_LEAST = r"至少|不(?:少|低|短)于|不小于|>=|≥"
AT_MOST = r"最多|至多|不超过|不(?:多|高|长)于|不大于|<=|≤"
COMPARE = rf"{AT_LEAST}|{AT_MOST}|{UNDER}|{OVER}|>|<|=|正好|只有"
RANGE = re.compile(rf"(?P<first>{DURATION}|{dates.NUMBER})(?:到|至|~|-|—)(?P<end>{DURATION})(?:之间)?")
INTERVAL = re.compile(rf"(?P<cmp>{COMPARE})?(?P<length>{DURATION})(?P<post>以内|内|以下|以上|左右|起)?")


def completed_list(text):
    """Both ‘做完了几项’ and ‘有几项做完了’ refer to completion time, not due time."""
    if not re.search("哪[几些]|几[项个件份条]|多少|什么|有啥|啥|统计", text):
        return None
    if re.search(
        r"没|未|不|该|必须|要做|要写|要完成|需要|得完成|预计|将|准备|截止|到期|提前|逾期|过期|通知|提醒|"
        r"优先级|用时|专注|计时|补记|设置|推迟|改到|改回|改[为成]|取消|删除|删掉|恢复|重开|导入|哪些课",
        text,
    ):
        return None
    if re.search(WORK_FINISH, text):
        return None
    result = re.search(
        r"(?:已(?:经)?)?(?:写完|搞定|弄好|做完|完成|勾掉)(?:了|过)?(?=什么|哪些|哪几|几[项个件份条]|多少|啥|$|的|[呢呀吧])|"
        r"做了(?=什么|哪些|哪几|几[项个件份条]|多少|啥)",
        text,
    )
    if not result:
        return None
    scope = text[: result.start()] + "已完成" + text[result.end() :]
    scope = re.sub(r"一共|总共|有(?=哪[几些]|几[项个件份条]|多少)", "", scope)
    scope = re.sub(r"(?:最近|近)(?=" + dates.NUMBER + r"(?:天|周|个?星期))", "过去", scope)
    return dict(op="list", scope=scope, when="completedAt")


def inspect(text):
    """Identify read requests before a word like '排一下' can start a calendar proposal."""
    if re.search(
        "提醒|提前|专注|同步|课表|日程|记住|拆解|用时记录|休息|新建|新增|添加(?!时间)|改到|修改|预约|创建(?!时间)|排进|安排到|定时",
        text,
    ):
        return False
    return bool(
        SORT.search(text)
        or GROUP.search(text)
        or PEAK.search(text)
        or COURSE_PEAK.search(text)
        or MISSING.search(text)
        or BUDGET.search(text)
        and re.search(ASK_WORK, text)
        or re.search(rf"{DURATION}(?:以内|内|以下|就)?{WORK_FINISH}", text)
        or WITHIN_ESTIMATE.search(text)
        or re.search(ESTIMATE, text)
        and re.search(
            rf"{COMPARE}|哪些|什么|多久|多长|多少|几[项件份]|查询|按|列出|几点|{RANGE.pattern}|{DURATION}(?:以内|以下|以上|内)",
            text,
        )
        or re.search(
            r"每(?:门课|科)|各(?:科|门课)|事儿?多[么吗]|哪天最忙|还有多少事|优先做|做事的先后顺序|要紧的事",
            text,
        )
        or re.search(rf"最近(?:的)?(?:这|那)?(?:{dates.NUMBER}|仨|俩)(?:个|项|条|份|件|ddl|任务|作业)", text)
    )


def duration(value):
    return dates.minutes(re.fullmatch(dates.SPAN, value))


def workload(text, options):
    if MISSING.search(text):
        options["estimate"] = "missing"
        return MISSING.sub("", text)
    limit = BUDGET.search(text)
    if limit and re.search(ASK_WORK, text) and not re.search("截止|到期|ddl", text):
        options["budget"] = duration(limit[1])
        text = text.replace(limit[0], "")
        return re.sub(
            r"(?:(?:我|你|帮我|建议|觉得|应该|该|今天先|到底|优先|先|想|可以|能|还有|有|比较|适合|推荐|选|最)*)"
            r"(?:做|搞定|写|干|处理|完成)(?:完)?(?:点|些|一点)?(?:什么|哪些|哪几个|哪一件|哪件|哪些事|哪几项|哪几个|哪一个|啥)?(?:比较)?好?",
            "",
            text,
        )
    if re.search(
        r"(?:任务|作业|事项).*(?:共|一共|总共|还要|还有|需要|要花).*(?:几分钟|多少分钟|多久|多少小时|多长时间)",
        text,
    ) and not re.search("到期|截止|ddl", text):
        text = "预计" + text
    if not re.search(ESTIMATE + "|" + WORK_FINISH, text):
        return text
    text = WITHIN_ESTIMATE.sub(lambda m: m[0][: -len(m["verb"])], text)
    text = re.sub(rf"({ESTIMATE})在(?={DURATION})", r"\1", text)
    total = re.search(
        r"共(?:计)?|合计|总共|加起来|总(?:耗时|时长|时间)|要多久|多长时间|多少(?:分钟|时间|小时)", text
    )
    interval = RANGE.search(text)
    length = INTERVAL.search(text)
    if not (interval or length or total):
        return text
    if total:
        options["total"] = True
        text = re.sub(
            "一共|合计|总共|加起来|总(?=时长|时间|耗时)|(?:起来)?(?:大概|一共)?(?:要|需要|花|得用|用|得)?(?:多久|多长时间|多少(?:分钟|时间|小时))",
            "",
            text,
        )
    if interval:
        left, right = interval["first"], interval["end"]
        if re.fullmatch(dates.NUMBER, left):
            left += re.fullmatch(dates.SPAN, right)[3]
        options["lo"], options["hi"] = duration(left), duration(right)
        if options["lo"] > options["hi"]:
            options["invalid"] = True
        text = text.replace(interval[0], "")
    elif length:
        n = duration(length["length"])
        op = length["cmp"] or ""
        suffix = length["post"] or ""
        if suffix == "左右":
            options["invalid"] = True
        elif re.fullmatch(AT_LEAST, op) or suffix in ("以上", "起"):
            options["lo"] = n
        elif re.fullmatch(AT_MOST, op) or suffix in ("以内", "内", "以下"):
            options["hi"] = n
        elif re.fullmatch(OVER + r"|>", op):
            options["lo"] = n + 1
        elif re.fullmatch(UNDER + r"|<", op):
            options["hi"] = n - 1
        elif re.search(WORK_FINISH, text):
            options["hi"] = n
        else:
            options.update(lo=n, hi=n)
        text = text.replace(length[0], "")
    if interval or length:
        options["estimate"] = "range"
    text = re.sub(WORK_FINISH, "", text)
    text = re.sub(ESTIMATE, "", text)
    return re.sub("需要做|要做|需要|要用|花费|用掉|得用|能做完|大约|大概|可以|预计|预估|做完|搞定", "", text)


def modifiers(text, *, previous):
    """Titles are masked first. These transforms apply only to read operations."""
    opts = {}
    group = GROUP.search(text)
    if group:
        name = group["field"]
        opts["group"] = (
            "course"
            if name in ("课", "课程", "科目")
            else "source"
            if "来源" in name
            else "status"
            if name in ("状态", "进度")
            else "priority"
            if name == "优先级"
            else "day"
        )
        text = text.replace(group[0], "")
    if COURSE_PEAK.search(text):
        opts["topCourse"] = True
        text = COURSE_PEAK.sub("", text)
    if PEAK.search(text):
        opts["peak"] = True
        text = PEAK.sub("", text)
    sort = SORT.search(text)
    if sort:
        key, direction = sort["key"] or sort["bare"], sort["order"] or sort["direction"] or ""
        field = (
            "priority"
            if re.search("优先级|重要|紧急", key)
            else "estimate"
            if re.search("耗时|用时|时长|估时", key)
            else "created"
            if re.search("创建|添加", key)
            else "due"
        )
        opts.update(
            order=field,
            reverse=bool(re.search("高到低|长到短|晚到早|多到少|倒序|降序|逆序", direction))
            if direction
            else field == "priority",
        )
        text = text.replace(sort[0], "")
    if (
        (opts.get("group") or "order" in opts or opts.get("peak") or opts.get("topCourse"))
        and previous
        and LAST.fullmatch(text)
    ):
        text = "只看"
    if re.search("按.+(?:排序|排列|从.+到|分组|统计|分类|升序|倒序|降序)", text):
        opts["invalid"] = True
    if re.search(r"(?:现在|目前|手上|眼下)?(?:各(?:科|门课)|每(?:科|门课))|几门课", text):
        opts["group"] = "course"
    if re.search("几门课", text):
        opts["courses"] = True
    text = re.sub("各门课(?:程)?|各科|每门课(?:程)?|每科|分别", "", text)
    text = re.sub(
        r"找下|顺便算下|需要一份|需要个|剩余|会(?=有)|(?<=业)么$|未做(?!完)|搞得定",
        lambda m: "能做完" if m[0] == "搞得定" else "",
        text,
    )
    text = re.sub(
        rf"(?:(?:从)?(?:今天|今日|现在)起?|接下来|未来|这)?({dates.NUMBER})天以?内", r"未来\1天", text
    )
    text = workload(text, opts)
    text = re.sub(
        r"(?:做事的先后顺序|今天先做什么|哪些事得先做)",
        lambda m: "今天优先做什么" if "今天" in m[0] else "优先做什么",
        text,
    )
    text = re.sub(
        rf"最近(?:的)?(?:这|那)?({dates.NUMBER}|仨|俩)(?:项|条|个|件|份)?(?=ddl|截止|任务|作业)",
        lambda m: "最近前" + {"仨": "3", "俩": "2"}.get(m[1], m[1]) + "项",
        text,
    )
    text = re.sub(
        "还有多少事|(?:还剩|还有|剩下的?|未做的|哪)?几(?:份|条|门课|门|个|件|项)|(?:任务|作业|事儿?)多(?:不多|[吗么嘛])",
        "",
        text,
    )
    text = re.sub("还没(?:有)?碰过?|没有碰过?|没碰过?|还没动笔|完全没动过|没动过", "未开始", text)
    text = re.sub("要紧的?|特别重要的?", "高优先级", text)
    text = re.sub("(?<!没)(?<!未)(?:已(?:经)?)?搞定的", "已完成的", text)
    text = re.sub("忘了(?:交|提交|做)|忘记(?:交|提交|做)|没来得及交|未交|没交|没提交|未提交", "未完成", text)
    text = re.sub(r"(?:要|该|得|需要)写(?=什么|哪些|哪几|的|啥)", "", text)
    text = re.sub(
        r"放(?:到)?一起|手上|眼下|手头|现在|之前(?=搞定)|剩下的?|再看|按时交|排一下|先后顺序|先后|放一块|分别|进来的|待处理|跟|呢|哇|嘛|呗|啦|啊|哈|(?<!什)么$",
        "",
        text,
    )
    text = re.sub(r"事情|(?<![同故从人做本纪趣理大民办要])事儿?(?!件|故|务)|活儿?(?!动)", "", text)
    text = re.sub("(?<=的)事|(?<=要紧)事|(?<=多少)事|刚才列的|(?:截止|交)在几点|哪一项|(?<=课)还剩", "", text)
    return text, opts


PRIORITY = {"high": "高", "medium": "中", "low": "低"}
STATUS = {"not_started": "未开始", "in_progress": "进行中", "completed": "已完成"}


def estimate(task):
    value = task.get("estimatedMinutes")
    return value if type(value) in (int, float) and 0 < value <= 100000 else None


def ordered(rows, field, reverse):
    def key(t):
        if field == "priority":
            return {"high": 3, "medium": 2, "low": 1}.get(t.get("priority"), 2)
        if field == "estimate":
            return estimate(t)
        if field == "created":
            try:
                stamp = datetime.fromisoformat(t.get("createdAt"))
            except (ValueError, TypeError):
                return None
            return stamp if stamp.tzinfo else stamp.replace(tzinfo=TZ)
        return dates.moment(t, end=True)

    values = [(key(t), t) for t in rows]
    known = [(k, t) for k, t in values if k is not None]
    known.sort(key=lambda pair: pair[0], reverse=reverse)
    return [t for _, t in known] + [t for k, t in values if k is None]


def filter_rows(rows, opts):
    if "estimate" in opts or "budget" in opts:
        known = [t for t in rows if estimate(t) is not None]
        opts["unknown"] = len(rows) - len(known)
        if opts.get("estimate") == "missing":
            return [t for t in rows if estimate(t) is None]
        rows = [t for t in known if opts.get("lo", 0) <= estimate(t) <= opts.get("hi", float("inf"))]
    if "budget" in opts:
        # Earliest due first, high priority and shorter jobs break ties. A
        # missing estimate can never be counted as a zero-minute task.
        remaining = opts["budget"]
        chosen = []
        for t in sorted(
            rows,
            key=lambda t: (
                dates.moment(t, end=True) or datetime.max.replace(tzinfo=TZ),
                {"high": 0, "medium": 1, "low": 2}.get(t.get("priority"), 1),
                estimate(t),
            ),
        ):
            if estimate(t) <= remaining:
                chosen.append(t)
                remaining -= estimate(t)
        rows = chosen
    if opts.get("topCourse"):
        counts = Counter(t.get("course") for t in rows if t.get("course"))
        highest = max(counts.values(), default=0)
        opts.update(topCount=highest, topCourses=sorted(c for c, n in counts.items() if n == highest))
        rows = [t for t in rows if t.get("course") in counts and counts[t["course"]] == highest]
    if opts.get("peak"):
        days = Counter(dates.deadline(t).get("date") for t in rows if dates.deadline(t).get("date"))
        highest = max(days.values(), default=0)
        peaks = sorted(day for day, n in days.items() if n == highest)
        opts.update(peakDays=peaks[:8], peakCount=highest, peakTotal=len(peaks))
        rows = [t for t in rows if days.get(dates.deadline(t).get("date")) == highest]
    if "order" in opts:
        rows = ordered(rows, opts["order"], opts["reverse"])
    return rows


def annotation(task, options):
    notes = []
    if options.get("order") == "priority" or options.get("group") == "priority":
        name = PRIORITY.get(task.get("priority") or "medium")
        if name:
            notes.append(name + "优先级")
    if (
        options.get("order") == "estimate"
        or options.get("budget")
        or options.get("estimate")
        or options.get("total")
    ):
        n = estimate(task)
        notes.append(f"预计 {n:g} 分钟" if n else "未填预计用时")
    return " · ".join(notes)


def describe(rows, options):
    """Return a short lead and optional evidence. Counts cover all pages."""
    lead = ""
    details = []
    group = options.get("group")
    unknown = options.get("unknown")
    if "budget" in options:
        used = sum(estimate(t) for t in rows)
        budget = options["budget"]
        if rows:
            lead = f"有 {budget} 分钟，建议先做这 {len(rows)} 项，预计共 {used:g} 分钟。"
        else:
            lead = f"暂时没找到预计 {budget} 分钟内能做完的任务。"
        details.append("按截止时间优先挑选，时间相同时先考虑优先级。没有改动日历。")
    elif options.get("topCourse"):
        courses = options["topCourses"]
        if courses:
            names = "、".join(courses[:4])
            if len(courses) > 4:
                names += f"等 {len(courses)} 门课"
            lead = names + ("各有" if len(courses) > 1 else "有") + f" {options['topCount']} 项，数量最多。"
        else:
            lead = "没查到标明课程的任务。"
    elif options.get("peak"):
        peak_days = options.get("peakDays", [])
        if peak_days:
            count = options["peakCount"]
            days = "、".join(peak_days[:4])
            if len(peak_days) > 4:
                days += f"等 {options['peakTotal']} 天"
            lead = days + ("各有" if len(peak_days) > 1 else "有") + f" {count} 项截止，数量最多。"
        else:
            lead = "没查到带截止日期的任务，暂时比较不了哪天最忙。"
    if options.get("total") and rows:
        minutes = [estimate(t) for t in rows if estimate(t) is not None]
        msg = f"{len(minutes)} 项预计共 {sum(minutes):g} 分钟。" if minutes else "这些任务都还没填预计用时。"
        if minutes and len(minutes) < len(rows):
            msg += f"另有 {len(rows) - len(minutes)} 项没填，未计入。"
        details.append(msg)
    if unknown and options.get("estimate") != "missing":
        details.append(f"{unknown} 项没填预计用时，未计入。")
    if options.get("estimate") == "range" and not rows and unknown:
        lead = "有任务没填预计用时，已填写的任务里没有符合时长要求的。"
    if group and rows:
        labels = {
            "course": lambda t: t.get("course") or "未分课程",
            "source": lambda t: t.get("source") or "未标来源",
            "priority": lambda t: PRIORITY.get(t.get("priority") or "medium", "未设置"),
            "status": lambda t: STATUS.get(t.get("status"), "其他"),
            "day": lambda t: dates.deadline(t).get("date") or "未设日期",
        }
        counts = Counter(labels[group](t) for t in rows)
        pairs = sorted(counts.items()) if group == "day" else counts.most_common()
        if options.get("courses"):
            details.append(f"涉及 {len(counts) - ('未分课程' in counts)} 门已标明的课程。")
        for i in range(0, min(len(pairs), 32), 4):
            details.append("、".join(f"{label} {n} 项" for label, n in pairs[i : i + 4]))
        if len(pairs) > 32:
            details.append(f"共 {len(pairs)} 组。这里先列前 32 组，可以缩小范围再查。")
    return lead, [detail for detail in details if detail]
