"""Parse related changes to one target without dropping unrecognized clauses."""

import re

from . import dates, statements

# Every qualifier is consumed in full at the end of the request. A second
# subject, a range or an unknown clause must not become a partial update.
LENGTH = rf"(?:{dates.NUMBER}|半)(?:个半|个)?(?:分钟|分|小时|钟头|刻钟|天|周|星期|[mh])"
ESTIMATE = re.compile(
    rf"(?:的)?(?:预计|预估|估计|估时)(?:需要|大概|用时|时间|时长|耗时|要用|要花|大约|约|要做|要|花|用|为|是|需|改成|改为|调整为|设为|设置为|调到|改到|:)*"
    rf"(?P<length>{LENGTH})(?:左右)?"
)
PRIORITY = re.compile(
    r"(?:的)?(?:把)?(?:优先级(?:调整为|设成|定为|改为|改成|调到|改到|改|设为|调为|设|设置为|为|是|:)?(?P<name>高|中|低|普通|重要|紧急)"
    r"|(?:调整为|标为|标成|标记为|改为|改成|设为|设成|设置为|设置|调到|改到|设)?(?P<level>高|中|低|普通|重要|紧急)优先级)"
)
ACTUAL = re.compile(
    rf"(?:再|顺便|共|总共|一共)?(?:记录|登记|补记|记录了|记下)?(?:实际)?(?:花了|用了|用时|花费|耗时|用掉)(?:共|大约|约|了|为|是|:)?(?P<length>{LENGTH})"
)
REMIND = r"(?:给我|向我|微信)?(?:提醒|通知|叫)(?:我|一下我?|我一下)?"
ALARM = re.compile(
    rf"(?:请|记得|记着|帮我|给我|别忘了|要|设个|设一个|加个|加一个|设置)?(?:在)?"
    rf"(?:(?:提前|截止前|到期前)(?P<length>{LENGTH})的?|(?P<before>{LENGTH})前){REMIND}"
)
TAIL = r"(?:吧|呀|哈|哦|谢谢你?|一下|一声|啦)*$"
SUFFIXES = [
    (key, re.compile(pattern.pattern + TAIL))
    for key, pattern in (
        ("lead", ALARM),
        ("estimatedMinutes", ESTIMATE),
        ("priority", PRIORITY),
        ("actual", ACTUAL),
    )
]
JOIN = re.compile(r"[,;。]?(?:顺便|然后|再|并且|同时|并|还要|另外|而且|顺带){0,2}$")
DATE_ACTION = r"改到|改至|改期|改为|改成|挪|后延|延到|延至|推迟|延期|往后|往前|提前|移到|定到|推到|调整到|设为|放到|延后|顺延"
DONE_ACTION = r"做完|写完|写好|完成|交了|交完|搞定|弄好|勾掉|勾上|打勾|划掉"
UNCLEAR = "这些要求还没能全部对上，我先不改。可以给同一项任务一起改截止时间、提醒、优先级和预计用时，或在完成时记下实际用时。"


# The only negative clause we can detach is one that explicitly leaves
# reminders alone. The remaining request must stand on its own as a date edit.
_REMINDER = r"(?:原来|原本|之前|已有|原有|现有|原先)?的?(?:系统|账号)?(?:作业|任务)?提醒(?:的?(?:时间|时刻|设置|规则|提前量))?"
_KEEP = re.compile(
    rf"(?:但|但是|不过|并|且)?(?:"
    rf"{_REMINDER}(?:也|还|都|先|仍然)?(?:保持不变|保持原样|保持原来的|不变|不动|照旧|别动|不要动|不改|别改|不要改|不用改|也?一起顺延|跟着顺延|跟着改|一起挪)"
    rf"|(?:不用重新设置|不要改|不改|别改|别动|不用改|保留|保持){_REMINDER}(?:不变|原样)?"
    r"|(?:其他|其余)的?(?:不动|别动|不变|保持原样|都不变)|别动其他的?)(?:了|吧|就行)?"
)


def keep_reminders(text, parse_core, declined):
    parts = re.split("[,;。]", text)
    if len(parts) != 2:
        return None
    if _KEEP.fullmatch(parts[1]):
        core = parts[0]
    elif _KEEP.fullmatch(parts[0]):
        core = parts[1]
    else:
        return None
    if not re.search(DATE_ACTION, core) or re.match("新建|新增|创建|记个|添加|识别|导入", core):
        return None
    if declined(core) or re.search(
        "不|别|假|如果|已经|之前|当时|提醒|通知|撤销|撤回|取消|完成|有几|改名|标题|删除|安排|学习时段|专注|优先级|预计",
        core,
    ):
        return dict(op="unclear", message="还没改动。请单独告诉我要调整的任务和新截止时间。")
    plan = parse_core(core)
    if not plan or plan["op"] != "deadline" or plan.get("clear") or not plan.get("scope"):
        return dict(op="unclear", message=UNCLEAR)
    return dict(plan, tentative=True, keepReminders=True)


def suffixes(text):
    data = {}
    for _ in range(5):
        for key, pattern in SUFFIXES:
            part = pattern.search(text)
            if not part:
                continue
            if key in data:
                return text, None
            if key == "priority":
                value = part["level"] or part["name"]
                data[key] = {"低": "low", "普通": "medium", "中": "medium"}.get(value, "high")
            else:
                raw = part["length"] or part["before"]
                data[key] = dates.minutes(re.fullmatch(dates.SPAN, raw))
            text = JOIN.sub("", text[: part.start()])
            break
        else:
            break
    return text, data


def request(text, parse_core, clean_scope):
    if re.search(
        r"^(?:新建|新增|创建|记个|记一|记下|录入|建|加|识别|导入)|(?:设置|打开|查看|检查|修改)?(?:定时同步|自动同步|推送|作业提醒)|"
        r"以后|假如|如果|每当|每周|每天|一旦|提醒规则|多少|多久|哪些|哪天|是否|怎么|多长时间|是不是|哪一项",
        text,
    ):
        return None
    if not re.search("设为|改为|改期|改到|调到|延期|改成|设成", text) and re.search(
        r"查看|统计|按.+排序|查查|查一下|看看|多于|少于|大于|小于|以上|以下|超过|以内|列出|能做完|内完成|需要多少",
        text,
    ):
        return None
    estimate = bool(re.search("预计|估时|预估|估计", text))
    priority = "优先级" in text
    lead = bool(re.search("提醒|通知我|叫我", text))
    actual = bool(
        not estimate and re.search("用时|用了|花了|耗时|花费|用掉", text) and re.search(DONE_ACTION, text)
    )
    if not (priority or lead or actual or estimate):
        return None
    changed_date = bool(
        re.search(DATE_ACTION, text)
        and (
            re.search(dates.DAY + "|" + dates.CLOCK, text)
            or re.search("推迟|延期|往[前后]|顺延|延后|后延|挪.{1,5}(?:天|小时|分钟|周)", text)
        )
    )
    mixed = actual or sum([estimate, priority, lead, changed_date]) >= 2
    if (
        not mixed
        or not re.search(dates.SPAN, text)
        and not (priority and changed_date or lead and (priority or changed_date))
    ):
        return None
    if lead and not (
        estimate
        or re.search("改|延|推|挪|提前[到至]|移到|放到|定到|调到|设为|设成|设置|标成|标为|优先级设", text)
    ):
        return None
    if re.search(
        r"不要|不需要|不用|别(?!忘了)|没完成|没写完|没做完|没交|未做完|未交|未提交|不想|暂不|(?<!能)不能|清空|移除|删掉|删除|取消|勾错|还没|保留|不要动|不变|先不|没让|改名|(?:备注|标题|名称|课程)(?:改为|改成|设为)",
        text,
    ):
        return dict(op="unclear", message=UNCLEAR)
    core, data = suffixes(text)
    if not data or any(
        mark in core
        for mark in (
            ",",
            ";",
            "。",
            "以及",
            "然后",
            "同时",
            "顺便",
            "提醒",
            "通知我",
            "叫我",
            "优先级",
            "预计",
            "预估",
            "估时",
            "估计",
        )
    ):
        return dict(op="unclear", message=UNCLEAR)
    if any(not 0 < data[k] <= 100000 for k in ("estimatedMinutes", "actual") if k in data):
        return dict(op="unclear", message="请核对用时，分钟数需要大于零。这次没有改动。")
    if "actual" in data:
        plan = statements.status(core, clean_scope) or parse_core(core)
        if set(data) != {"actual"} or not plan or plan["op"] != "complete" or plan.get("isNotice"):
            return dict(op="unclear", message=UNCLEAR)
        return dict(plan, actual=data["actual"], tentative=False)
    lead_minutes = data.pop("lead", None)
    if re.search(DATE_ACTION, core):
        plan = parse_core(core)
        if not plan or plan["op"] != "deadline" or plan.get("clear") or not plan.get("scope"):
            return dict(op="unclear", message=UNCLEAR)
        if lead_minutes is not None:
            plan["lead"] = lead_minutes
        if data:
            plan["patch"] = data
        return plan
    if not core or len(data) + int(lead_minutes is not None) < 2:
        return dict(op="unclear", message=UNCLEAR)
    field = "priority" if "priority" in data else "estimatedMinutes"
    plan = dict(op="edit", scope=clean_scope(core), field=field, value=data.pop(field))
    if data:
        plan["patch"] = data
    if lead_minutes is not None:
        plan["lead"] = lead_minutes
    return plan
