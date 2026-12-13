"""Translate commands to bounded plans. Selectors are resolved against current account facts."""

from datetime import timedelta
import re

from . import (
    agenda,
    alarm_edits,
    catalog,
    changes,
    dates,
    delivery,
    digests,
    focus_alerts,
    learning,
    lessons,
    mailbox,
    recall,
    reminder_scope,
    selection,
    statements,
    study,
    task_queries,
)
from .creation import LEAD, LEAD_CLAUSE, TRIM, create
from .dates import NUMBER, CLOCK, SPAN, norm, number, normalize

YES = re.compile(
    r"(?:确认|确定|好的确认|好啊|好的?|嗯嗯?|可以|行|对的?|是的?|同意|没问题|没错|就这样|执行|就这么办|当然可以|可以的|做吧|ok|yes)(?:的|了|吧|执行|修改|保存|合并|添加|开始|应用|完成|删除|勾选|改期|更新|开启|加入|写入|安排|重试|操作)?[!。,.~]*$",
    re.I,
)
NO = re.compile(
    r"(?:不用(?:了)?|算了|不了|不|不对|先不|否|不是|取消(?:操作|确认|这次)?|停|不要(?:了)?|不改了|别改了|no)[!。,.~]*$",
    re.I,
)
UNDO = re.compile(
    r"^(?:请|帮我|我要|麻烦)?(?:撤[销回]|回退|取消刚才|恢复上次|还原)(?:刚才|刚刚|最近|上一步|上次|上一|之前|这个|那个|这一|一步|的|那一步|那步|这步|那|操作|修改|改动|设置|一下|次|个|吧|了|更改)*$"
)
UNDO_TIME = re.compile(
    r"(?:撤回|撤销|还原|回退)(?:刚才|刚刚|上次|上一步|刚)(?:的|那|这|一|次|个|步){0,5}"
    r"(?:改(?:了|动|的)?(?:提醒|截止|作业|任务)?(?:的)?时间|改期|改截止日期|改提醒时刻)(?:的)?(?:操作|改动|修改)?(?:吧)?"
)
UNCERTAIN = re.compile(
    r"也许|可能|要不|考虑|好像|大概|应该|似乎|我猜|不确定|试试看|想不想|是不是|能不能|能否|可不可以|是否|要不要|会不会|到底|[吗嘛么？?]|了没(?:有)?\s*$"
)
OFF = r"关掉|关闭|停用|取消|禁用|不要再|不再|不用再|不需要|不要|(?<![识特分区个类级告])别|不用|停止|关了|关上|不想"
ON = r"开启|打开|启用|开通|设为开|开一下|开起来|开着|恢复|允许|开了"
PREF = {
    "morning": r"早安|早报|早间简报|早上简报|开场|晨报|早间提醒",
    "evening": r"收尾|晚报|晚安|晚间回顾|睡前回顾|晚间总结|晚上总结|每日回顾",
    "tips": r"主动建议|主动提示|贴心建议|建议提醒",
    "deadline": r"临期提醒|临近截止提醒|临近提醒|快到期提醒",
    "wechat": r"微信(?:主动)?(?:消息|提醒|推送|通知)",
}
IMPORT = r"^(?:(?:帮我|请|给我|直接|重新|麻烦|你|一下|从这段话里|把这段话|下面的内容|下面这段|把下面的|尝试)*)(?:识别|导入|提取|解析|录入文本)(?:一下|这段(?:文字|通知|话)?|以下(?:内容|文字|通知)?|文本|文字|作业|任务|待办|通知内容|通知|内容|出来|下|吧|[:\s,])*(.*)$"
TASK_MUTATION = r"删除|移除|勾掉|划掉|勾上|勾选|打(?:上|个)?[勾钩]|设成|标记|标成|设为|改成|改为|改到|挪到|移到|推迟|延期|提前|取消完成|新建|添加|排程|归档|批量"
COUNTER = r"(?:第)?(" + NUMBER + ")[个项件条份]"
QUERY = r"列一下|列一列|未做|瞧瞧|瞅瞅|哪[天些里个项]儿?|几[点号个项门份件条]|查|看|多少|清单|有啥|有哪些|还剩|什么|有没|啥时候|何时|总结|统计|列出|汇总|待办|日程|到期|逾期|过期|进度|完成了吗|做完了吗|截止|是否|最近|下周|近期|未完成|要做|ddl|deadline"


def trim(text):
    return re.sub(
        r"^(?:请问|请你|请|帮我|麻烦你|麻烦|你能不能|你能|能否|能不能|可不可以|要不然|要不|不确定|似乎|可能|大概|好像|应该|也许|可以|给我|我想要?|我要|能帮我|替我|想要|帮忙|顺便|牛马管家|小牛|小马|管家(?!记忆|设置)|[,\s])*",
        "",
        normalize(text),
    ).strip(TRIM)


def undo_request(raw):
    """Keep a named time change separate from the generic undo stack."""
    text = norm(trim(raw))
    scoped = UNDO_TIME.fullmatch(text)
    if not scoped and not UNDO.fullmatch(text):
        return None
    if UNCERTAIN.search(raw) or re.match("^(?:请问|可以|你能)", norm(raw)):
        return dict(op="unclear", message="我还没撤回。请核对要恢复的改动，在那条回执上点“撤回”。")
    if not scoped:
        return dict(op="undo")
    scope = "rule" if "提醒" in text else "tasks" if re.search("截止|作业|任务|改期", text) else "time"
    return dict(op="undo", timeScope=scope)


def clean_scope(text):
    return (
        re.sub(
            r"^(?:先把|先将|请把|把|给我的|给我|给|将|对|为|和|跟|帮我|请|用|这次|我|一下子|一下|[,:\s])*",
            "",
            text,
        )
        .strip(TRIM)
        .removesuffix("吧")
        .removesuffix("一下")
        .strip(TRIM)
    )


def mixed_switches(text):
    """Never propagate one off switch to a second clause asking to turn something on."""
    keep = r"保留|保持|照旧|不动|不变|留着|维持"
    if not re.search(OFF + "|" + ON, text) or not (
        re.search(OFF, text) and re.search(ON, text) or re.search(keep, text)
    ):
        return None
    mail = bool(re.search("邮箱|邮件", text) and re.search("识别|偏好|导入|提取", text))
    if not mail and not any(re.search(pattern, text) for pattern in PREF.values()):
        return None
    unclear = dict(op="unclear", message="我听到了不同的设置要求。请分开告诉我，哪一项要开，哪一项要关？")
    split = (
        r"[,，;；。]|然后|同时|并且|另外|但是?|再(?=打开|关闭|关掉|开启|启用)|并(?=打开|关闭|关掉|开启|启用)"
    )
    pieces = [p for p in re.split(split, text) if p]
    if len(pieces) < 2 or re.search(CLOCK + "|" + SPAN, text):
        return unclear
    patch = {}
    for clause in pieces:
        if re.search(keep, clause):
            continue
        on, off = bool(re.search(ON, clause)), bool(re.search(OFF, clause))
        if on == off:
            return unclear
        keys = (
            mailbox.categories(clause, on)
            if mail
            else {k: on for k, p in PREF.items() if re.search(p, clause)}
        )
        if not keys or set(keys) & patch.keys():
            return unclear
        patch.update(keys)
    if not patch:
        return unclear
    if mail:
        from contracts.mail_import import TYPES

        labels = {k: TYPES[k][0] + "邮件识别" for k in patch}
    else:
        from .preferences import NAMES

        labels = NAMES
    description = "，".join(("开启" if on else "关闭") + labels[k] for k, on in patch.items())
    return dict(
        op="mail_profile" if mail else "prefs",
        patch=dict(types=patch) if mail else patch,
        tentative=True,
        description=description + "，其他设置保持原样",
    )


def quiet_plan(turn, text):
    """A time-limited request is never permission to disable all reminders forever."""
    if re.fullmatch(
        r"(?:今天|今日|今晚)(?:先|暂时)?(?:不要|别|不用)再?催我(?:了|啦)?(?:,?明天再(?:提醒|催)我?)?", text
    ):
        until = (turn.now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return dict(
            op="prefs",
            patch=dict(snoozeUntil=int(until.timestamp())),
            tentative=True,
            description="今天剩余时间只在对话里保留主动消息，明天零点恢复，不补发错过的提醒，系统通知不变",
        )
    if not re.search(
        "免打扰|勿扰|打扰|来找我|保持安静|别吵|别再吵|安静模式|(?:别|不要|不用|不想)(?:再|主动|给我)*发消息",
        text,
    ):
        return None
    if re.search("什么时候|是否|有没有|现在是|查看|几点|开了吗|关了吗|我的设置|什么时间", text):
        return dict(op="memory")
    if re.fullmatch(
        r"(?:关闭|结束|取消|关掉|退出|我?不需要)(?:每日|今天的|临时)?(?:免打扰|勿扰|安静)(?:模式)?了?|(?:免打扰|勿扰|安静)(?:模式)?(?:关闭|结束|取消|关掉|退出)",
        text,
    ):
        if "临时" in text or "今天" in text:
            return dict(op="prefs", patch=dict(snoozeUntil=0))
        return dict(op="prefs", patch=dict(quiet=False, snoozeUntil=0))
    if re.search(
        "上课|课堂|专注|考试|开会|自习|有课|工作日|周末|周[一二三四五六日天]|除外|除了|只要|如果|不要打扰.*(?:别|除)|只在|不要设置",
        text,
    ):
        return dict(
            op="unclear", message="我能设固定的每日免打扰时段，也可以暂停一段时间。其他条件还需要说得更具体。"
        )
    clocks = list(re.finditer(CLOCK, text))
    spans = dates.spans(text)
    if len(clocks) > 2:
        return dict(op="unclear", message="请告诉我一个免打扰的开始和结束时间。")
    temporary = re.search("今天|今晚|这一次|这次|现在|明天|明早|接下来|暂时|临时", text)
    if not clocks and len(spans) == 1 and 1 <= spans[0] <= 10080:
        until = turn.now + timedelta(minutes=spans[0])
        return dict(op="prefs", patch=dict(snoozeUntil=int(until.timestamp())))
    if temporary:
        if not clocks and re.search("今天|今晚|今日", text):
            until = (turn.now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            return dict(op="prefs", patch=dict(snoozeUntil=int(until.timestamp())))
        if len(clocks) == 1 and re.search("到|之前|以前|为止", text):
            hour, minute = map(int, dates.parse_clock(clocks[0], "晚" if "今晚" in text else "").split(":"))
            until = turn.now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if re.search("明天|明早", text):
                until += timedelta(days=1)
            if until > turn.now:
                return dict(op="prefs", patch=dict(snoozeUntil=int(until.timestamp())))
        return dict(op="unclear", message="要安静到什么时候？比如“接下来两小时别打扰我”。")
    start, end = turn.prefs["quietStart"], turn.prefs["quietEnd"]
    if len(clocks) == 2:
        start = dates.parse_clock(clocks[0])
        end = dates.parse_clock(clocks[1])
    elif len(clocks) == 1 and re.search("以后|过后|之后|起|开始", text):
        start = dates.parse_clock(clocks[0])
    elif len(clocks) == 1 and re.search("到|之前|以前", text):
        end = dates.parse_clock(clocks[0])
    elif clocks or not re.search("免打扰|勿扰|安静模式", text):
        return dict(
            op="unclear", message="要暂停多久？可以说“今天别打扰我”或“每天晚上十一点到早上七点免打扰”。"
        )
    if not clocks and not re.search("开|启用|恢复|设置", text):
        return dict(op="memory")
    next_day = "次日" if end < start else ""
    return dict(
        op="prefs",
        patch=dict(quiet=True, quietStart=start, quietEnd=end),
        tentative=len(clocks) != 2,
        description=f"每天 {start} 至{next_day} {end} 安静记录提醒，网页不弹出，微信不推送",
    )


def setting(turn, text):
    toggle = False if re.search(OFF, text) else True if re.search(ON, text) else None
    clocks = list(re.finditer(CLOCK, text))
    spans = dates.spans(text)
    if re.search("记得我的|记住了哪些|记录我的喜好|记得哪些|我的偏好是什么|偏好有哪些|你知道我的", text):
        return dict(op="memory")
    if not re.search(
        "清空|忘记|忘掉|删掉记忆|删除记忆|默认|喜欢|记住我|偏好是|习惯是|睡觉|起床|拆分|拆解|设置我的习惯",
        text,
    ) and re.search(
        "记住了什么|记得什么|记了什么|记得我|我的习惯|记住了哪些|我的偏好|查看记忆|看看记忆|你的记忆|我的设置|偏好设置|设置了哪些|我的作息|提醒和设置|查看设置",
        text,
    ):
        return dict(op="memory")
    if re.search(r"忘掉|忘记|删掉记忆|删除记忆|清空(?:你的|我的|管家)?记忆", text):
        if re.search("所有|全部|清空", text):
            return dict(
                op="prefs",
                patch=dict(address="", tone="自然", focusMinutes=25, stepMinutes=25, split="", notes=[]),
                tentative=True,
                description="清空称呼、语气、专注和拆解偏好，以及所有文字记忆",
            )
        if re.search("怎么称呼|称呼|名字", text):
            return dict(op="prefs", patch=dict(address=""))
        notes = list(turn.prefs["notes"])
        found = re.search(COUNTER, text)
        idx = number(found[1]) - 1 if found else next((i for i, n in enumerate(notes) if norm(n) in text), -1)
        if not 0 <= idx < len(notes):
            return dict(op="memory")
        notes.pop(idx)
        return dict(op="prefs", patch=dict(notes=notes))
    # “叫我” also means “alert me”. Only an entire naming request can change this preference.
    name = re.search("(?:昵称|用户名)(?:改成|改为|设成|设为|设置为|换成|叫)(.+)", text)
    if name:
        return dict(op="nickname", name=name[1].strip('「」"《》“”'))
    name = re.fullmatch(
        r"(?:我叫[^,]{1,24},)?(?:以后|今后|平时|通常|一直|往后|记住|请|都|就|可以|你|管家|,)*"
        r"(?:称呼我为?|叫我)([^,;。]{1,24}?)(?:就好|就行|吧)?",
        text,
    )
    if name:
        if re.search(
            "起床|出门|喝水|吃饭|带书|带上|提交|交|上课|到期|提醒|记得|作业|学习|写|去|睡|完成|[点时分]|"
            "^(?:一下|一声|一次|一遍|起来|了|干嘛|干什么|什么|吗|嘛|呢|啊|呀|吧|别的名字)",
            name[1],
        ):
            return dict(
                op="unclear", message="想什么时候提醒你做什么？如果要改称呼，可以说“以后称呼我为小青”。"
            )
        return dict(op="prefs", patch=dict(address=name[1].strip('「」"《》“”')))
    if re.search("(?:不喜欢|讨厌|不要|别).*(?:长篇大论|太长的回答|说太多|写太多|太啰嗦)", text):
        return dict(op="prefs", patch=dict(tone="简短"))
    if re.search(
        "简短|温柔|简洁|话少|简明|精简|温和|自然一点|正常说话|口吻|语气|说话方式|少说点|别啰嗦", text
    ):
        return dict(
            op="prefs",
            patch=dict(
                tone="简短"
                if re.search("简短|简洁|话少|简明|精简|少说点|别啰嗦", text)
                else "温柔"
                if re.search("温柔|温和", text)
                else "自然"
            ),
        )
    remember = re.search(
        r"记(?:住|一下我的)|默认|习惯|偏好|以后|今后|通常|平时|一般|喜欢|每(?:次|步)|都按|我想让你|我希望你",
        text,
    )
    if remember and re.search("拆解|拆分|步骤|小步|每步|分步", text):
        patch = dict(split=re.sub("^(请|记住|我的偏好是|以后|,)*", "", text)[:200])
        if spans:
            patch["stepMinutes"] = spans[-1]
        return dict(op="prefs", patch=patch)
    if spans and "专注" in text and (remember or "时长" in text):
        if len(spans) > 1:
            if re.search("专注" + SPAN + "[,、]?休息" + SPAN, text):
                return dict(
                    op="prefs",
                    patch=dict(focusMinutes=spans[0]),
                    tentative=True,
                    description=f"把默认专注改为 {spans[0]} 分钟，休息时长暂不自动填写",
                )
            return dict(op="unclear", message="我听到不止一个时长。每轮专注需要多少分钟？")
        return dict(op="prefs", patch=dict(focusMinutes=spans[0]))
    if re.fullmatch(
        r"(?:以后|今后)?(?:每次|每当)?(?:我)?(?:完成|做完|勾掉|勾选)(?:作业|任务)?(?:以?后|时|的时候)(?:都|请|记得)*(?:问我|让我填|让我记)(?:一下|实际)?(?:用时|耗时|花了多久|用了多久|多长时间|用了多长时间)",
        text,
    ):
        return dict(op="completion", enabled=True)
    if toggle is not None and re.search("用时|实际时长|花了多久|完成后.*问|耗时", text):
        return dict(op="completion", enabled=toggle)
    if re.search("定时同步|自动同步|同步间隔|同步频率|每隔?.*同步|同步间隔.*一次", text) and not re.search(
        "邮箱|邮件", text
    ):
        if toggle is not None or spans:
            return dict(
                op="schedule", enabled=toggle is not False, **({"interval": spans[-1]} if spans else {})
            )
        return dict(op="memory")
    keys = [key for key, p in PREF.items() if re.search(p, text)]
    if keys and (toggle is not None or clocks):
        patch = {}
        for key in keys:
            patch[key] = toggle is not False
            if clocks and key in ("morning", "evening"):
                patch[key + "At"] = dates.parse_clock(
                    clocks[-1] if key == "evening" else clocks[0], "晚" if key == "evening" else "早"
                )
        return dict(op="prefs", patch=patch)
    if toggle is not None and re.search(
        "(?:所有|全部|任何)的?(?:主动消息|主动提醒|管家提醒|问候)|管家的?(?:任何|所有|全部)?(?:提醒|消息)|主动说话|别打扰|别来找我",
        text,
    ):
        return dict(
            op="prefs", patch=dict.fromkeys(("morning", "evening", "tips", "deadline", "custom"), toggle)
        )
    if re.search("睡觉|起床|就寝|入睡|睡前|睡眠|晚睡|早起|夜猫子", text) and (
        remember or "记成" in text or ("起床" in text and "睡觉" in text and len(clocks) == 2)
    ):
        if len(clocks) == 2 and "起床" in text and re.search("睡觉|就寝|入睡", text):
            times = sorted(dates.parse_clock(clock) for clock in clocks)
            if times[0] < "12:00" and times[1] >= "18:00":
                from datetime import datetime

                pm = (datetime.strptime(times[1], "%H:%M") - timedelta(minutes=30)).strftime("%H:%M")
                return dict(
                    op="prefs",
                    tentative=True,
                    description=f"记住作息，把每日开场调到起床时的 {times[0]}，收尾调到睡前半小时 {pm}，保留原有开关",
                    patch=dict(
                        morningAt=times[0],
                        eveningAt=pm,
                        notes=list(dict.fromkeys([*turn.prefs["notes"], turn.text])),
                    ),
                )
        note = re.sub(r"^(?:请)?记住[:,\s]*", "", normalize(turn.text)).strip(TRIM)
        return dict(op="prefs", patch=dict(notes=list(dict.fromkeys([*turn.prefs["notes"], note]))))
    if re.search(
        "学习时间|学习时段|可用时段|空闲时间|空闲时段|作息|有空|每天.*学习|(?:周末|工作日|周[一二三四五六日天]).*学习|学习安排在|在.*学习|可用时间",
        text,
    ) and (len(clocks) >= 2 or re.search("周末|工作日|周[一二三四五六日天]", text)):
        patch = {}
        days = "一二三四五六日"
        if "每天" in text or "每日" in text:
            patch["weekdays"] = list(range(7))
        elif "周末" in text:
            patch["weekdays"] = [0, 6]
        elif "工作日" in text:
            patch["weekdays"] = [1, 2, 3, 4, 5]
        elif re.search("周|星期", text):
            found = re.search(r"(?:周|星期)([一二三四五六日天、,和到至周星期\-]+)", text.replace("天", "日"))
            if found:
                values = [days.index(d) + 1 for d in found[1] if d in days]
                if len(values) == 2 and re.search("到|至|-", found[1]) and values[1] >= values[0]:
                    values = list(range(values[0], values[1] + 1))
                if values:
                    patch["weekdays"] = sorted({d % 7 for d in values})
        if len(clocks) == 2:
            patch.update(
                startTime=dates.parse_clock(clocks[0]), endTime=dates.parse_clock(clocks[1], clocks[0][1])
            )
        if patch:
            if re.search(study.QUESTION, text):
                return dict(op="memory")
            if not re.search(
                "默认|固定|每[天日周晚]|工作日|周末|平时|一般|习惯|以后|今后|只在|学习时间|可用时段|设置|记住|作息|调成|设为",
                text,
            ):
                hours = patch.get("startTime")
                days_text = "、".join("周" + "日一二三四五六"[n] for n in patch.get("weekdays", []))
                return dict(
                    op="availability",
                    patch=patch,
                    tentative=True,
                    description="把每周的学习时间设为"
                    + days_text
                    + (" " + hours + "–" + patch["endTime"] if hours else "，保持原来的起止时刻"),
                )
            return dict(op="availability", patch=patch)
    if re.search("推送|提醒|系统通知|作业通知|截止通知|截止前|通知我", text) and not re.search(
        "同步.*失败|新的.*作业|当.*时|自定义|规则", text
    ):
        if toggle is not None and not re.search(
            "作业|推送|通知|任务|截止|到期|提醒设置|^(开|关).{0,2}提醒$", text
        ):
            return dict(op="unclear", message="要调整哪种提醒？可以说“关闭每日开场”或“关闭作业提醒”。")
        if toggle is not None and re.search(
            "系统通知|系统推送|本机|这台|这个设备|桌面通知|浏览器|通知权限", text
        ):
            return dict(op="guide", text="推送" if toggle else "关闭本机推送")
        date_only = bool(
            re.search("当天|日期|没有时间|没有时刻|没写时间|没写几点|没写时刻|只写了天|无时间", text)
        )
        timed = bool(re.search("具体时间|精确时间|有时间|有时刻|写了几点", text))
        patch = {}
        if date_only and (clocks or spans or toggle is not None):
            patch["dateDays"] = [] if toggle is False else [n // 1440 for n in spans if n % 1440 == 0] or [0]
            if clocks:
                patch["dateTime"] = dates.parse_clock(clocks[-1])
        elif toggle is False:
            patch = dict(timedMinutes=[])
            if not timed:
                patch["dateDays"] = []
        elif spans and re.search("提前|截止前|到期前|作业提醒|提醒时间|提醒改|提醒设|默认|提醒提前", text):
            patch["timedMinutes"] = list(dict.fromkeys(spans))
        elif toggle:
            patch = dict(timedMinutes=[60], dateDays=[0])
        if patch or re.search(
            "提醒设置|提醒时间|作业提醒|推送设置|提醒开|提醒关|提醒是|查看提醒|多久提醒", text
        ):
            return reminder_scope.schedule(text, patch)
    if re.match("^(?:请)?(?:记住|我?喜欢|我?习惯|我?通常|我?一般)", text):
        note = re.sub(r"^(?:请)?记住[:,\s]*", "", normalize(turn.text)).strip(TRIM)
        if note:
            return dict(op="prefs", patch=dict(notes=list(dict.fromkeys([*turn.prefs["notes"], note]))))
    return None


def source(text, original, *, material=False):
    if material:
        match = re.match(IMPORT, original, re.S)
        return dict(op="import", text=(match[1].strip() if match else original))
    kind = next(
        (
            key
            for key, pat in [
                ("teaching", "教学网"),
                ("mail", "邮件|邮箱"),
                ("file", "文件|材料|图片|截图|pdf|docx"),
                ("text", "文本|文字"),
                ("public", "公开活动|学院"),
            ]
            if re.search(pat, text)
        ),
        None,
    )
    ordinal = re.search(r"第(" + NUMBER + ")[条次个项份]", text)
    idx = number(ordinal[1]) if ordinal else None
    if re.search("重试|重新识别失败|再试一次|重跑失败|重新处理失败|再试试|再试(?:一)?下", text):
        if kind == "mail" and not re.search("导入记录|条|次", text):
            return dict(op="mail", index=idx)
        return dict(op="retry", source=kind, index=idx)
    if re.search(
        "导入记录|导入历史|识别结果|导入结果|失败项|导入失败|同步记录|最近导入|上次导入|导入进度|同步历史|导入了什么|识别了什么",
        text,
    ):
        return dict(op="history", source=kind, failed="失败" in text, index=idx)
    if re.search("活动结果|活动列表|已获取的活动|看看活动", text):
        return dict(op="public_list")
    match = re.search(r"(加入|添加|导入|报名)第(" + NUMBER + r")(?:个|场|条|项)(?:公开)?(?:活动|讲座)", text)
    if match:
        return dict(op="public_list", index=number(match[2]))
    if re.search("活动|讲座|学院|论坛", text) and re.search(
        "拉取|获取|同步|抓取|搜索|有哪些|导入|找找|看看|查查", text
    ):
        for key, pattern in [("bio", "生命|生科"), ("gse", "教育"), ("cs", "计算机|cs|信科")]:
            if re.search(pattern, text):
                return dict(op="public", source=key)
        if kind == "public":
            return dict(op="guide", text="公开活动")
    if re.search(
        "同步|更新教学网|拉取|查收|检查邮箱|检查邮件|导入教学网|抓取教学网|刷新教学网|抓一下教学网", text
    ):
        if re.search(
            "状态|情况|上次|最近一次|同步了没|同步了吗|进度|成功|失败|什么时候|同步完|同步好|结果", text
        ):
            return dict(op="sync_status") if kind != "mail" else dict(op="history", source="mail")
        if re.search("停止|终止|取消|中止", text):
            return dict(op="stop_sync")
        if kind == "mail":
            return dict(op="mail")
        if kind == "teaching" or re.fullmatch(
            "(?:现在|手动|立即|重新|直接|再|开始|执行|触发|启动)*(?:同步|拉取)(?:下|一下|一次|一遍|任务|吧)*",
            text,
        ):
            return dict(op="sync")
    match = re.match(IMPORT, original, re.S)
    if match:
        return dict(op="import", text=match[1].strip()) if match[1].strip() else dict(op="request_import")
    if len(original) > 20 and re.search(
        r"同学们|课程通知|各位同学|(?:请|务必).{1,24}(?:提交|上传)|截止时间[:：]", original
    ):
        return dict(op="import", text=original)
    return None


# An offset tied to a particular assignment must not replace the user's account-wide
# reminder schedule. Resolve the named task using the normal list selection path.
def specific_reminder(turn, text):
    if not re.search("提醒|通知我|叫我", text) or not re.search(LEAD, text):
        return None
    if re.search("课前|每节课|课程开始|怎么|哪[里天]|何时|什么时候|几[点时]|以前有|查看|是否|有没有", text):
        return None
    text = re.sub(
        r"(?:的)?(?:提醒|通知)(?:时间)?(?:改成|改为|设为|设成|设置为|调到|调整为)(?=提前|截止前|到期前)",
        "提醒我",
        text,
    )
    text = re.sub(r"(?:设个|设一个|加个|加一个)(?=提前|截止前|到期前)", "", text)
    text = re.sub(r"(?<=天)的提醒|(?<=时)的提醒|(?<=钟)的提醒", "提醒", text)
    if re.search("只有日期|没有时间|只有天|无时间|没写几点|(?:明确|具体|精确)时间的作业|上课|开课", text):
        return None
    # Strip only account-wide qualifiers. A remaining object (including an
    # unknown course) cannot silently become a global push setting.
    bare = re.sub(LEAD_CLAUSE + "|" + SPAN, "", text)
    bare = re.sub(
        r"截止前|到期前|所有|全部|每个|以后|今后|统一|默认|平时|作业|任务|待办|提醒|通知|改为|调为|改到|改成|设为|设置|提前|截止|到期|推送|时间|提交|天前|分前|"
        r"[我把将给为对的都吧哦哈交和及或、,，再请在就也了只\s]",
        "",
        bare,
    )
    if not bare:
        if re.fullmatch(rf"(?:再|在|请|就|也)*{LEAD_CLAUSE}(?:一下|吧|哦)?", text):
            if turn.context.get("refs"):
                return dict(op="watch_task", scope="它", lead=dates.spans(text)[0])
            return dict(
                op="unclear",
                message="想提醒哪一项？请给我任务名或先查课表。如果是所有作业，请明确说“所有作业”。",
            )
        return None
    unclear = dict(op="unclear", message="请说清要提醒的任务和提前多久。其他作业的提醒时间没有变。")
    if re.search("每当|以后|每次|每周|每晚|每天|如果|一旦|只要|有新|所有|全部|默认|每一", text):
        aliases = selection.course_aliases(turn.tasks)
        known = any(
            norm(t["title"]) in text
            for t in turn.tasks
            if len(t["title"]) >= 2 and t["title"] not in ("任务", "作业", "待办")
        )
        if (
            known
            or re.search(selection.QUOTED, text)
            or any(len(name) >= 2 and name in text for variants in aliases.values() for name in variants)
            or re.search("高优先级|低优先级|中优先级|没开始|未开始|教学网|邮箱", text)
        ):
            return dict(op="watch", text=text, label=turn.text)
        return unclear
    matches = list(re.finditer(LEAD_CLAUSE, text))
    leftover = re.sub(LEAD_CLAUSE, " ", text)
    scope = re.sub(
        r"^(?:请|帮我|把|对|只对|为|只给|给|我|关于|在|记得|记住|一定要|提交|完成|交|做|一下|要|[,，\s])+"
        r"|(?:的|一下|一声|吧|哦|哈|前|到期|截止|交|[,，\s])+$",
        "",
        leftover,
    )
    if (
        len(matches) != 1
        or not scope
        or re.search(
            SPAN
            + "|[,，;；]|其余|除了|除外|其他|另外|再把|也要|并且|关闭|不要|不用|别提醒|打开|修改|删除|改期|改到|清空|暂停|勾掉",
            scope,
        )
    ):
        return unclear
    return dict(
        op="watch_task",
        scope=scope,
        lead=dates.spans(matches[0][0])[0],
        replace=bool(re.search("改成|改为|调整为|调到", turn.text)),
    )


def avatar_command(text):
    return (
        "头像" in text
        and re.search(
            "更换|替换|换个|换成|换下|换一下|换头像|修改|改变|改头像|更新|设为|做头像|当头像|设置|改成|用.*头像|上传",
            text,
        )
        and not re.search("识别|导入|哪里|怎么|如何|教程|不[要想]|别", text)
    )


def tasks(turn, text, original):
    if re.fullmatch("更多|继续看|下一页|还有呢|再看一些|后面呢|再来一页|继续列", text):
        return dict(op="more")
    required = re.search("(?:需要|还要|得|要|必须|应该)(?:我)?(?:做完|写完|完成)的?", text)
    if required and not re.search(TASK_MUTATION, text):
        return dict(op="list", scope=text[: required.start()] + "未完成" + text[required.end() :])
    if re.search("(?:标记|标)为?(?:已)?完成(?:了)?的(?:是|有)?哪|(?:哪些|多少).*标记为?(?:已)?完成", text):
        return dict(
            op="list", scope=re.sub("(?:标记|标)为?(?:已)?完成(?:了)?", "已完成", text), when="completedAt"
        )
    added = re.search(
        "(?:新(?:增|加)|添加|创建|新建)(?:了|过)?(?:哪些|哪几|什么|多少|几个|几条|几项|的(?:任务|作业))", text
    )
    if added and not re.search(
        "删|除|改为|改成|推迟|提前|取消|标记|标为|批量|恢复|都勾|打勾|勾选|截止", text
    ):
        return dict(op="list_all", scope=text[: added.start()] + text[added.end() :], when="createdAt")
    past = re.search(
        r"(?<!未)(?<!没)(?<!要)(?<!得)(?<!须)(?:已(?:经)?)?(?:完成|做完|写完|勾掉)(?:了|过)?(?=什么|哪些|哪几|几个|几项|多少|啥|的(?:作业|任务|有|呢|$))",
        text,
    )
    if past and not re.search(
        "删|除|移到|移除|改为|改成|改到|推迟|提前|取消|标记|标为|批量|恢复|都勾|打勾|打钩|勾选|还没|没有|未完成|没完成|未做完|没做完|要完成|需要做完|得完成|截止|到期|啥时",
        text,
    ):
        return dict(op="list", scope=text[: past.start()] + "已完成" + text[past.end() :], when="completedAt")
    if re.search("锁定|解锁|解除锁定|取消锁定", text) and re.search(
        "学习|安排|时段|第" + NUMBER + "段|任务", text
    ):
        idx = re.search("第(" + NUMBER + ")段", text)
        scope = clean_scope(
            re.sub(
                "取消锁定|解除锁定|锁定|解锁|第" + NUMBER + "段|学习时段|学习时间|学习安排|学习计划", "", text
            )
        )
        return dict(
            op="block",
            scope=scope or "它",
            index=number(idx[1]) if idx else None,
            locked=not re.search("取消锁定|解除锁定|解锁", text),
        )
    estimate = re.fullmatch(r"(.+?)" + changes.ESTIMATE.pattern, text)
    if estimate:
        return dict(
            op="edit",
            field="estimatedMinutes",
            value=dates.spans(estimate["length"])[0],
            scope=clean_scope(re.sub("改为$|改成$|设为$|设成$", "", estimate[1])),
        )
    note = re.search(
        r"(?:(?:备注|描述)(?:写上|写下)|(?:加个|加上|添加|追加|补充|补个|写个|加一条|加)(?:备注|说明|描述))\s*[:,]?\s*(.+)$",
        original,
    )
    if note:
        return dict(
            op="edit",
            field="description",
            append=True,
            value=note[1].strip(TRIM),
            scope=clean_scope(original[: note.start()]) or "它",
        )
    priority = re.search(r"(?:的)?优先级(?:调|设|改|变)(?:成|到|为)?(高|低|中)$", text)
    if priority:
        return dict(
            op="edit",
            field="priority",
            value={"高": "high", "中": "medium", "低": "low"}[priority[1]],
            scope=clean_scope(text[: priority.start()]) or "它",
        )
    if re.search("查重|去重|重复项|重复任务|有没有重复|合并重复|哪些重复", text):
        return dict(op="duplicates")
    if re.search(
        "(?:教学网|我)?.*(?:交(?:了没|了[吗嘛]|上了|上去|没[有]?|过没)|提交(?:记录|状态|了[吗没]|成功|过[吗没])|是否.*提交|有没有.*提交|真的.*提交)",
        text,
    ):
        return dict(op="submission", scope=text)
    read_status = re.search(
        r"(?:都|全部)?(?:标记?|设|改)(?:成|为|回)(已读|未读)(?:状态)?(?:吧|吗|嘛|呢)?$", text
    )
    if read_status:
        scope = clean_scope(text[: read_status.start()]) or "它"
        if read_status[0].startswith(("都", "全部")):
            scope += "全部"
        return dict(
            op="complete" if read_status[1] == "已读" else "reopen",
            scope=scope,
            isNotice=True,
            noticeOnly=True,
        )
    if re.search("通知", text) and re.search("处理|应用|按.*通知|接受|落实|采纳|执行", text):
        return dict(op="notice", scope=re.sub("处理|应用|按照?|接受|落实|采纳|执行", "", text))
    if re.fullmatch("(?:现在|这一轮|这轮|本轮)?(?:还有|还剩|剩下)(?:几|多少|多长)(?:分|分钟|时间)", text):
        return dict(op="focus", mode="status")
    if "专注" in text or "番茄钟" in text or "计时" in text:
        # Only a complete standalone timer request can follow an aside. Never
        # discard a task name or treat a vague feeling as a command to start.
        standalone = re.fullmatch(
            rf"(?:(?:我)?(?:现在|今天|刚才)?(?:有点儿?)?(?:学不进去了?|没状态|走神了?|写不动了?|看不进去了?),)?"
            rf"(?:现在|先|帮我|开个|开一个|开始|来个|来一轮){{0,4}}(?:专注|番茄钟|计时)({SPAN})(?:吧|好了)?",
            text,
        )
        if standalone:
            return dict(op="focus", mode="start", scope="", minutes=dates.spans(standalone[1])[0])
        if re.search("结束|停止|关掉|取消|完成本轮|停下|终止", text):
            return dict(op="focus", mode="end")
        if re.search("暂停|先停", text):
            return dict(op="focus", mode="pause")
        if re.search("继续|恢复|重启", text):
            return dict(op="focus", mode="resume")
        if re.search("还剩|状态|多长|多久|现在|查看|到几点|计时了吗|还有|进度", text) and not re.search(
            "开始|来一|启动|关联", text
        ):
            return dict(op="focus", mode="status")
        linking = bool(re.search("关联|绑定|切换", text) and not re.search("开始|启动|开一|开个", text))
        spans = dates.spans(text)
        timer = re.sub(rf"开(?={SPAN}的?(?:专注|计时|番茄钟))", "开始", text)
        scope = re.sub(SPAN, "", timer)
        scope = re.sub(
            r"[,，](?:帮我|请|给我)?(?:记|算|记到|算到)在(.+?)(?:的名下|上|里|名下)$", r"，\1", scope
        )
        scope = clean_scope(
            re.sub(
                "现在|加一个|加一次|加个|加|开始|启动|来一次|来一个|来一轮|来个|开个|开一轮|开一个|开启|专注|番茄钟|计时器?|一轮|一下|关联到?|绑定到?|切换到?|时长|分钟|本轮|当前|针对|的?,|做一下",
                "",
                scope,
            )
        )
        scope = re.sub(r"^(?:先|一个|一段|一次|一轮|个|的|给|为)+|的$", "", scope)
        without_verb = re.sub("^(?:写|做|复习|准备|看|用来写|用来做)", "", scope)
        titles = {norm(t["title"]) for t in turn.tasks}
        if without_verb in titles and scope not in titles:
            scope = without_verb
        if len(spans) > 1:
            return dict(op="unclear", message="我听到多个时长，你想先专注多少分钟？")
        return dict(
            op="link_focus" if linking else "focus",
            mode="link" if linking else "start",
            scope=scope,
            **({"minutes": spans[0]} if spans else {}),
        )
    if (
        re.search("补记|耗时|用了|用时|实际花了|花费", text)
        and not re.search("预计|预估|估计|估时", text)
        and dates.spans(text)
    ):
        scope = clean_scope(
            re.sub("补记|耗时|用了|用时|实际花了|实际|花费|记录|登记|花了", "", re.sub(SPAN, "", text))
        )
        return dict(op="feedback", scope=scope, minutes=dates.spans(text)[0])
    step = re.search(r"第(" + NUMBER + ")步", text)
    if step and re.search("勾|完成|做完|取消|复原|重开", text):
        scope = clean_scope(
            re.sub(
                "取消完成|未完成|完成|标记|标为|改成|设为|勾掉|勾选|打勾|做完|复原|重开",
                "",
                text.replace(step[0], ""),
            )
        )
        return dict(
            op="step",
            scope=scope or "它",
            index=number(step[1]),
            status="not_started" if re.search("未完成|取消|复原|重开", text) else "completed",
        )
    if re.search("(?:已(?:经)?做完|(?<![未没])完成)的(?:任务|作业|有|呢|$)", text) and not re.search(
        TASK_MUTATION, text
    ):
        return dict(op="list", scope=text)
    if re.match(
        "查看|看看|查询|查查|看下|看一眼|显示|列出|统计|找出|有哪些|帮我找|汇总|总结|有没有|还有哪些", text
    ) and not re.search("详情|详细|进度|原文|证据|来源|依据|具体内容", text):
        return dict(
            op="list_all" if re.search("全部任务|所有任务|含已完成|包括已完成", text) else "list", scope=text
        )
    if re.search("拆成|拆一下|拆开|拆解|分解|拆分|分成几步|拆小|生成步骤|分步计划|拆任务", text):
        scope = clean_scope(
            re.sub(
                "ai|拆成.*步.*|拆一下|拆开|拆解|分解|拆分|分成几步|拆小|生成步骤|分步计划|拆任务|成(?:几个|几|多个|一些)?小?(?:步骤|任务|步)|步骤",
                "",
                text,
            )
        )
        return dict(op="decompose", scope=scope or "它")
    if re.search(
        "排程|安排(?:一下|时间|任务|学习|到|进)|学习安排|排一下|排个|做个计划|学习计划|规划|重排|排到|排进|分配时间",
        text,
    ) and not re.search("查看|看看|哪些|有什么|已有|怎么|如何", text):
        scope = clean_scope(
            re.sub(
                "重新|安排|排程|排一下|排个|做个|排到|排进|分配时间|学习时间|学习计划|学习安排|规划|重排|学习|一下|日历|合理|计划|自动|没做完的|时间|ai",
                "",
                text,
            )
        )
        return dict(op="plan", scope=scope, replan=bool(re.search("重新|重排", text)))
    if re.search(r"(?<!未)完成了吗|是否.*完成|做完了[吗没]|做完了吗|有没有完成", text):
        return dict(op="detail", scope=re.sub("是否|有没有|完成了吗|完成|做完了[吗没]", "", text))
    relative = r"(提前|推迟|延期|延后|后延|往后推|往前挪|往后挪|顺延|推后|挪)"
    adjust = re.fullmatch(r"(.+?)(早|晚)(" + SPAN + ")(?:交|截止|结束|到期)", text)
    if adjust:
        delta = dates.spans(adjust[3])[0]
        if not 0 < delta <= 60 * 24 * 365:
            return dict(op="unclear", message="要调整多久？请给出具体时间。")
        return dict(
            op="deadline", scope=clean_scope(adjust[1]), shiftMinutes=delta if adjust[2] == "晚" else -delta
        )
    offset = re.search(relative + r"((?:" + NUMBER + r"|半)(?:个半|个)?(?:小时|钟头|分钟|刻钟)|半天)", text)
    if offset:
        minutes = dates.spans(offset[2])[0]
        if not 0 < minutes <= 60 * 24 * 365:
            return dict(op="unclear", message="要调整多久？请给出具体时间。")
        direction = -1 if offset[1] in ("提前", "往前挪") else 1
        return dict(
            op="deadline",
            scope=clean_scope(text.replace(offset[0], "")) or "它",
            shiftMinutes=direction * minutes,
            tentative=offset[1] == "挪",
        )
    shift = re.search(relative + "(" + NUMBER + r")(天|周|星期)", text)
    if shift:
        offset = (
            number(shift[2]) * (1 if shift[3] == "天" else 7) * (-1 if shift[1] in ("提前", "往前挪") else 1)
        )
        scope = clean_scope(text.replace(shift[0], ""))
        if not 0 < abs(offset) <= 365:
            return dict(op="unclear", message="请给出明确的新截止日期，或说明一年内要调整几天。")
        return dict(
            op="deadline",
            scope="它" if scope in ("", "那就", "就", "那") else scope,
            shift=offset,
            tentative=shift[1] == "挪",
        )
    remove_date = re.search(
        r"(取消|清空|去掉|移除|删掉|删除)(?:这项任务的|它的|这个任务的)?(?:截止日期|截止时间|截止|ddl|日期)",
        text,
    )
    if remove_date:
        return dict(
            op="deadline",
            scope=clean_scope(text.replace(remove_date[0], "")) or "它",
            clear=True,
            tentative=True,
        )
    change = re.search(
        r"(?:的?(截止(?:日期|时间)?|日期|时间|到期日|ddl|活动时间|标题|名称|名字|任务名|描述|备注|课程|科目|优先级|(?:预计|预估|估计)(?:用时|耗时|时长|时间)|估时|状态|类型|进度))?(?:调整(?:为|到|成)|改期(?:到|至|为)?|挪到|放到|移到|重新定到|定在|提前[到至]|推迟到?|延期(?:到|至|(?=[明今后周下0-9]))|顺延到?|延至|推到|换到|延到|改到|改至|改回|改名为?|重命名为?|改为|改成|设(?:置)?(?:为|成)|修改为|更新为|变成|换成|改一下|改下)(.+)$",
        original,
        re.I,
    )
    if change:
        left = clean_scope(original[: change.start()])
        field = (change[1] or "").lower()
        right = change[2].strip(TRIM)
        quoted = re.fullmatch(selection.QUOTED, right)
        if quoted:
            right = quoted[1]
        exclude = re.search(r"[,，](除了?.+|(?:跳过|排除).+|.+除外)$", right)
        if exclude and not quoted and not field:
            left += "," + exclude[1]
            right = right[: exclude.start()]
        scope = left or "它"

        def edit(key, value):
            return dict(op="edit", scope=scope, field=key, value=value)

        if field in ("标题", "名称", "名字", "任务名") or re.search("改名|重命名", change[0]):
            return edit("title", right)
        if field in ("描述", "备注"):
            return edit("description", right)
        if field in ("课程", "科目"):
            return edit("course", right)
        if field.startswith(("估时", "预计", "预估", "估计")):
            value = re.fullmatch(r"(?:约|大概)?(" + SPAN + r")(?:左右|吧|谢谢)?", norm(right))
            if not value:
                return dict(op="unclear", message="请告诉我一个明确的预计用时，例如 45 分钟。")
            return edit("estimatedMinutes", dates.spans(value[1])[0])
        if field == "优先级" or "优先级" in right and not quoted:
            value = re.fullmatch(r"(高|中|低|紧急|重要|普通)(?:优先级)?(?:吧|谢谢)?", norm(right))
            if not value:
                return dict(op="unclear", message="请核对优先级，暂时没有改动。")
            return edit("priority", {"中": "medium", "普通": "medium", "低": "low"}.get(value[1], "high"))
        if right in ("任务", "通知"):
            return edit("content_type", "notice" if right == "通知" else "task")
        if right in ("进行中", "正在做", "开始了", "已开始"):
            return edit("status", "in_progress")
        if right in ("未完成", "未开始", "没开始"):
            return dict(op="reopen", scope=scope)
        if right in ("完成", "已完成", "已读", "做完"):
            return dict(op="complete", scope=scope)
        if "回收站" not in right and "垃圾箱" not in right:
            day, clock, remaining, period = dates.due_parts(right, turn.now)
            remaining = re.sub(
                "日期|之前|以前|时间|截止|到期|只留|不用写|不要|不设|谢谢你?|麻烦了|吧|呀|了|的|到|交|,",
                "",
                remaining,
            ).strip()
            if day or clock or period:
                if remaining:
                    return dict(
                        op="unclear", message="我只看懂了部分改期要求。请告诉我一个明确的新日期或时间。"
                    )
                verb = change[0][: change.start(2) - change.start()]
                direction = (
                    -1 if "提前" in verb else 1 if re.search("推迟|延至|延到|延期|顺延|推到", verb) else 0
                )
                return dict(
                    op="deadline",
                    scope=scope,
                    **({"direction": direction} if direction else {}),
                    date=day,
                    time=clock,
                    dateOnly=bool(re.search("只留日期|不设时间|不要时间", right)),
                    **({"period": period} if period else {}),
                )
            if quoted or re.search("改成|改为|换成", change[0]) and not field:
                return dict(edit("title", right), tentative=True)
            return dict(op="unclear", message="要改到哪一天？请带上任务名，或者说“把它改到周五晚上八点”。")
    if not re.search("没|未|别|不要|是否|吗|有无|[?？]", text):
        finished = re.fullmatch(
            r"(?:我|已经|已|刚刚|刚|刚才|终于)*(?:搞定|完成|做完|写完)了?(.+?)(?:了|啦|咯)", text
        )
        if finished and not re.search("几|多少|什么|谁|哪|啥|的任务|的作业", finished[1]):
            return dict(op="complete", scope=clean_scope(finished[1]))
        marked = re.fullmatch(
            r"(.+?)(?:我|刚才|刚刚|已|已经|终于)*(?:搞定|提交|写完|做完|补完|交完|交)(?:了|啦|咯|好啦)?[,。](?:帮我|请|麻烦|全部|都|给我)*(?:勾一下|勾上|勾掉|标记?成?为?(?:已)?完成)(?:吧|啦)?",
            text,
        )
        if marked:
            scope = clean_scope(marked[1])
            if "全部" in text and not re.search(selection.ALL, scope):
                scope += "全部"
            return dict(op="complete", scope=scope)
    checked = re.search(r"(?:标个(?:已)?完成|点(?:一下)?完成|勾一下|勾上|打个[勾钩])$", text)
    if checked:
        target = re.sub(r"[,，]?(?:帮我|请|顺便)?$", "", text[: checked.start()]).strip(TRIM)
        target = re.sub(r"(?:我)?(?:已(?:经)?)?(?:写完|交完|提交|做完|交|完成)(?:了|啦|咯|好啦)$", "", target)
        return dict(op="complete", scope=clean_scope(target) or "它")
    for action, pattern in [
        ("reopen", r"取消(?:完成|勾选|打勾)|标(?:记)?为未完成|恢复为未完成|重新打开|重开|标回未完成"),
        ("restore", r"从回收站(?:里)?(?:找回|恢复|还原)|找回|恢复|还原|救回来|捞回来"),
        (
            "trash",
            r"删除|删掉|移除|扔掉|扔进回收站|移(?:到|入|进)回收站|放(?:到|进)回收站|丢(?:进|到)?回收站|丢到垃圾箱|删了|删",
        ),
        (
            "complete",
            r"标(?:记)?(?:为|成)?(?:已)?(?:完成|做完|已读)|设为已完成|勾(?:掉|选|上)|打(?:上)?[勾钩]|打个勾|做完了|写完了|写好了|完成了|已搞定|搞定了|^完成(?!情况|进度|时间)|(?<![未已])完成$",
        ),
    ]:
        match = re.search(pattern, text)
        if match:
            if action == "complete" and (
                re.match("已完成|完成了的|做完了的", text)
                or re.search("哪些|多少|几项|统计|看看|查询|做完了什么", text)
            ):
                break
            scope = clean_scope(text[: match.start()] + text[match.end() :])
            if action == "trash":
                scope = re.sub(r"(?:不用了|不需要了|不要了)[,。]?(?:直接|干脆)?$", "", scope)
            if action == "reopen":
                scope = re.sub(r"^上次|(?:我)?勾错了[,。]?$", "", scope)
            result = dict(op=action, scope=scope if scope else "它")
            if action == "complete" and match[0] in ("写完了", "写好了"):
                result["tentative"] = True
            return result
    if re.search(
        "来源|依据|根据什么|从哪|详情|详细|多久到期|多久截止|看看它|说说它|原文|证据|几点|什么时候|哪天|进度|包含哪些步骤|具体内容",
        text,
    ):
        return dict(op="detail", scope=text)
    if (
        re.search(dates.DAY, text)
        and re.search("提交|要交|上传|交|上交|参加|准备好|完成|归还|打印|开会", text)
        and not re.search(
            "哪些|什么|啥|哪门|几[个项件门]|看|查|总结|统计|列|提醒|改|删|勾|已|没|吗|么|有|还|优先|要做|都|全部|如何|之前|以前|几点|多少|是否|安排|后面|截止的|交了|最早|最晚|交的作业",
            text,
        )
    ):
        candidate = create("新建任务 " + original, turn.now)
        if (
            candidate
            and candidate["op"] == "create"
            and candidate.get("title")
            and len(candidate["title"]) > 1
        ):
            return dict(candidate, tentative=True)
    if re.search(r"(?:这|那)一[个项份条]|第" + NUMBER + "次作业", text):
        return dict(op="list", scope=text)
    ref = selection.follow_up(turn, text)
    if ref:
        return dict(op="list", scope=ref)
    if re.search(
        QUERY
        + "|超期|到点|查一查|延期公告|做到一半|进行到一半|"
        + selection.ORDINAL
        + "|"
        + selection.REFINE
        + "|"
        + dates.DAY
        + "|只有日期|只写了日期|没设日期|无日期|没写时间|没截止|未开始|进行中|优先级|这个?月|本月|上个?月|下个?月|本周|这周|本星期|这星期",
        text,
    ) or re.fullmatch(
        r"全部任务|所有任务|今天|明天|本周|这周|下周|通知|任务|作业|最近|明日|上周|本月|回收站|已完成", text
    ):
        return dict(
            op="list_all" if re.search("全部任务|所有任务|含已完成|包括已完成", text) else "list", scope=text
        )
    return None


# Run before consuming a pending choice as well as before parsing a new command.
# An explicit opt-out ("不要再提醒") is itself a preference. Negating an
# operation ("不想关提醒") must not turn that operation on or off.
def declines_action(raw):
    text = re.sub(selection.QUOTED, "", norm(raw))
    return bool(
        re.search(
            r"(?:先别|不要|(?<![识特分区个类级告])别|不想|不希望|不打算|不准|不许|不允许|禁止|不需要|不必|不可以|不用|不是要|不是把|不是让|没(?:有)?说过?要|没(?:有)?让你|没(?:有)?要你|先不|暂不)"
            r"(?:再|去|帮我|给我|自动|直接|先|替我|你|把|将|对|现在)*.{0,24}?"
            r"(?:选第|选中|确认|执行|勾|划掉|完成|删|移除|关掉?|开启|开通|打开|启用|停用|停止|改|设成|设为|取消|移到|"
            r"清空|推迟|挪|后延|延后|往后推|顺延|调到|调成|调为|调整|换到|改为|恢复|还原|撤回|撤销|添加|新增|新建|记一下|记下来|记个事|记着|记下|加日程|加到日历|开始|专注|计时|暂停|结束|继续|重试|安排|切换|设置|保存|处理|同意)"
            r"|(?:先不动|我再想想|先不要动|别做任何|没让你|只是举例|举个例子|不要执行|仅供参考|暂时不做|不许|禁止执行|只是问问|我就问问)",
            text,
        )
    )


def wechat_request(text):
    """Separate delivery questions from opt-in, pairing and one-off reminders."""
    if "微信" not in text and "clawbot" not in text:
        return None
    text = text.replace("clawbot", "微信")
    if re.fullmatch(
        r"(?:查看|查查|看看|查询|核对|看下|看|显示)?(?:一下)?(?:我的?)?(?:最近|最新)?(?:收到|发出)?的?"
        r"微信(?:上|直聊)?的?(?:最近的?)?(?:主动)?(?:提醒|推送|消息|通知)?"
        r"(?:(?:发送|投递|送达|收发|接收)?(?:回执|记录|状态|情况|历史)|"
        r"(?:有没有|是否)(?:发出(?:去)?|发送|送达|收到|发)|(?:发出(?:去)?|发送|送达|收到|发)(?:了吗|了没|了没有|吗))",
        text,
    ) and re.search("回执|提醒|通知|推送|送达|投递|接收|发送|收发", text):
        return dict(op="wechat_status", topic="receipts")
    if re.fullmatch(
        r"(?:查查|看看|查看|查询|检查|检测|测试)?(?:一下)?(?:我的|你的?)?(?:现在|当前)?微信(?:现在|目前)?还?"
        r"(?:连接|绑定|直聊|同步|连上|连着|在线|断开|掉线|断线|正常)(?:的)?"
        r"(?:状态|情况|了吗|了没|了没有|没有|吗|正常吗|还好吗|怎么样)?",
        text,
    ) and text not in ("微信直聊", "微信绑定"):
        return dict(op="wechat_status")
    if re.fullmatch(
        r"(?:怎么|如何)?(?:发|发送)?(?:一?[条个次])?(?:给我)?微信(?:直聊)?(?:测试消息|消息测试|连接测试|测试)(?:怎么发|怎么做|一下)?",
        text,
    ) or re.fullmatch(r"(?:测试|试试)(?:一下)?微信(?:直聊|提醒|消息|推送|收发)", text):
        return dict(op="wechat_status", topic="test")
    if re.search(
        r"微信(?:上)?(?:能不能|能否|可不可以|可以|能|会不会|会)(?:主动)?(?:提醒|通知|联系|叫)我|"
        r"每天.{0,10}(?:说话|发消息|发言|报到|聊天|打招呼)|静默|保持连接|长期在线|不说话|不聊天|不发消息|多端|手机和电脑|"
        r"(?:还|能|会|可以)(?:不能|不会|否|能|可以)?收到?(?:微信)?(?:通知|提醒|消息)|(?:提醒|消息|推送).{0,4}能收到",
        text,
    ) and re.search("吗|么|多久|需要|能不能|能否|是否|可不可以|怎么|如何|为什么", text):
        return dict(op="wechat_status", topic="delivery")
    # Whole-channel opt-out. Dated requests and specific reminders must
    # continue through the rule selector without changing this switch.
    if re.fullmatch(
        r"(?:以后|今后|每天|再也|微信上?|在微信[里上]?|你|我)*"
        r"(?:不要|别|不必|不用|不想|不需要|不再|停止|取消)"
        r"(?:再|给我|跟我|向我|你|主动|通过微信|在微信[里上]?|用微信)*"
        r"(?:发(?:送)?微信(?:消息|提醒|通知)?|发(?:送)?(?:主动)?(?:消息|提醒|通知)|"
        r"发微信给我|提醒我|通知我|联系我)(?:啦|了|吧)?",
        text,
    ):
        return dict(op="prefs", patch={"wechat": False})
    destination = re.fullmatch(
        r"(?:以后|今后)?(?P<stop>不要|别|不必|不用)?(?:再)?(?:把|将|收到)?(?:主动)?提醒(?:的时候|时|消息)?"
        r"(?:也|都|同时|一并)?(?:发|发送|同步|推送)(?:到|至|给)(?:我的?)?微信(?:上)?(?:了|吧)?",
        text,
    )
    if destination:
        return dict(op="prefs", patch={"wechat": not destination["stop"]})
    return None


def needs_confirmation(text, plan):
    """Preserve uncertainty even when a polite prefix was removed to parse the action."""
    op = plan["op"]
    if op in (
        "guide",
        "help",
        "list",
        "list_all",
        "agenda",
        "free",
        "submission",
        "more",
        "review",
        "memory",
        "history",
        "sync_status",
        "wechat_status",
        "rules",
        "recall",
        "detail",
        "unclear",
        "request_title",
        "request_import",
        "import",
        "undo",
        "duplicates",
        "notice",
        "avatar",
        "mail",
    ) or plan.get("tentative"):
        return False
    if op == "schedule" and plan.get("enabled"):
        return False  # schedule_sync always asks for explicit consent before enabling
    if op == "push" and not plan.get("patch") or op == "focus" and plan.get("mode") == "status":
        return False
    return bool(UNCERTAIN.search(re.sub(selection.QUOTED, "", text)))


# Quoted titles are data. A task called “删除讨论提纲” can itself be queried,
# postponed or renamed without interpreting its title as a command.
def parse(turn):
    original = trim(turn.text)
    if not re.search(selection.QUOTED, original):
        return _parse(turn, original)
    values = {}

    def mask(match):
        # Use a single private character so numbers and dates stay opaque.
        code = chr(0xE000 + len(values))
        values[code] = match[1]
        return "《" + code + "》"

    if re.search("[\ue000-\uf8ff]", original):
        return dict(op="unclear", message="请用文字描述任务名称。")
    masked = re.sub(selection.QUOTED, mask, original)

    def restore(value):
        if isinstance(value, str):
            return value.translate(str.maketrans(values))
        if isinstance(value, dict):
            return {k: restore(v) for k, v in value.items()}
        if isinstance(value, list):
            return [restore(v) for v in value]
        return value

    plan = _parse(turn, masked)
    if plan and plan["op"] == "import":
        # Retain the spelling and punctuation of original source material.
        return source(norm(original), original, material=True)
    return restore(plan)


def _parse(turn, original):
    text = norm(original)
    if (
        len(original) > 600
        and not re.match(IMPORT, original, re.S)
        and not re.search("各位同学|截止时间|务必|课程通知", original)
    ):
        return dict(op="unclear", message="这是要识别的原文吗？请在开头加上“识别”，我会从里面提取任务。")
    fixed_day = re.fullmatch(
        r"(.+?)[,，]?(?:日期|日子)(?:先)?(?:不变|不动|别动|照旧|保持不变)[,，]?(?:只)?(?:把时间|时间)?(?:改|调|换)(?:成|为|到)?(.+?)(?:交|截止|到期)?",
        text,
    )
    if fixed_day and not re.search(OFF, fixed_day[1]) and not re.search(study.BOOKING, fixed_day[1]):
        clock = re.fullmatch(CLOCK, fixed_day[2])
        if clock:
            return dict(
                op="deadline",
                scope=clean_scope(fixed_day[1]) or "它",
                time=dates.parse_clock(clock),
                keepDate=True,
            )
    if re.match(
        r"^(?:我|你|刚才|上次|昨天|其实|现在|到现在|可|都|也|只是)*(?:还没|并没|尚未|没能|没有)(?:有|再|给我|让我|去|想过|帮我|做过|要|说过|说|请|你|把|将)*"
        r".{0,35}?(?:开启|打开|停止|关闭|删除|移除|勾掉|勾选|同步|取消|调整|恢复|暂停|改到|改为|改成|设成|设为|启动|执行|清空)",
        text,
    ) and not re.search("有哪些|哪些|什么|几[项个件]|哪些|还没完成的|还没开始的|还没做完的", text):
        return dict(op="unclear", message="我还不确定是否要操作，暂时没有做改动。")
    if not re.match(IMPORT, original, re.S):
        preservation = changes.keep_reminders(text, lambda core: tasks(turn, core, core), declines_action)
        if preservation:
            return preservation
    if declines_action(text) and not re.match(IMPORT, original, re.S):
        return dict(op="unclear", message="这次没有做改动。")
    if undo := undo_request(turn.text):
        return undo
    if not text or re.fullmatch(
        "你好呀?|嗨|hello|hi|帮助|功能|你是谁|你能做什么|能做什么|你会什么|在吗|菜单|怎么用|使用指南", text
    ):
        return dict(op="help")
    if re.match("^(清除|清空|删除)(?:历史|聊天|对话|所有对话|全部聊天|全部对话)(?:记录)?$", text):
        return dict(
            op="clear", tentative=True, description="清空两端共用的对话和撤回记录，保留偏好与提醒规则"
        )
    # Explicit source text must never be treated as commands or preferences.
    if re.match(
        r"^(?:识别|导入|解析|提取)(?:一下|文本|文字|任务|以下通知|这段话|通知|内容|以下|作业)*[:,\n]",
        original,
    ) or (len(original) > 20 and re.match("^(?:同学们|各位同学|课程通知|群公告|【通知】)", original)):
        return source(text, original, material=True)
    memory_edit = re.fullmatch(
        r"(?:把|修改|更新)?第("
        + NUMBER
        + ")[条个](?:文字)?记忆(?:的内容)?(?:改成|改为|设为|替换为|换成|为)(.+)",
        original,
    )
    if memory_edit:
        index = number(memory_edit[1]) - 1
        notes = list(turn.prefs["notes"])
        if not 0 <= index < len(notes):
            return dict(op="memory")
        prior = notes[index]
        notes[index] = memory_edit[2].strip(TRIM)
        return dict(
            op="prefs",
            patch=dict(notes=notes),
            tentative=True,
            description=f"把记忆“{prior}”改成“{notes[index]}”",
        )
    explicit_create = bool(
        re.match(r"^(?:新建|创建|添加|新增)(?:一?[条个项件份])?(?:任务|作业|待办|日程)", text)
    )
    if not explicit_create:
        if correction := alarm_edits.request(turn, text):
            return correction
        stop = re.fullmatch(
            r"(?:以后|今后|请|你|管家|,)*(?:不要|不用|别|停止|不再)(?:再)?(?:叫我|称呼我为?)(.{0,24}?)(?:了|吧)?",
            text,
        )
        if stop:
            previous = dates.norm(turn.prefs["address"])
            if (stop[1] and stop[1].strip('「」"《》“”') == previous) or (not stop[1] and "称呼" in text):
                return dict(op="prefs", patch=dict(address=""))
            return dict(op="unclear", message="要取消哪一条提醒？如果是改称呼，可以说“忘掉我的称呼”。")
        if re.fullmatch(r"(?:你|以前|一直|会|现在|一般|平时|都|是)*(?:叫我|称呼我为?)什么[呀啊呢]?", text):
            return dict(op="memory")
        if briefing := digests.request(turn, text):
            return briefing
        if short := focus_alerts.short_request(turn, text):
            return short
        lesson = lessons.request(turn, text)
        if lesson:
            return lesson
        question = recall.question(text)
        if question:
            return question
    remembered = None if explicit_create else recall.intent(text)
    if remembered:
        return remembered
    if (
        re.search("课表|课程表", text)
        and not re.search("怎么|如何|哪里|在哪|提醒我|告诉我|通知我|待办|作业|任务", text)
        and not explicit_create
    ):
        if re.search("导入|上传|添加|识别|发给你", text) and not re.search("已导入|导入了几|导入了哪", text):
            return dict(op="timetable", mode="upload")
        if re.search("移除|删除|删掉|清除|清空", text):
            order = re.search("第(" + NUMBER + ")[个张份条]", text)
            return dict(op="timetable", mode="remove", index=number(order[1]) if order else None)
        if re.search("已保存|哪几份|多少份|课表列表|现有课表|已有课表|管理课表|我的课表|已导入", text):
            return dict(op="timetable", mode="list")
    if re.search("截图|图片|附件|文件", text) and re.search(
        "能发|能传|能收|支持|格式|大小|上限|可以发|能不能发|怎么传|怎么发", text
    ):
        return dict(op="material_help")
    if re.search(
        "(?:谁|哪天|什么时间|啥时候|几点|谁在|何时|为什么).{0,14}(?:开|关|改|删|完成|同步|订阅|设|启用|停用|取消|暂停|恢复|移除|重置|撤回)|(?:开|关|改|删|完成|同步|设置|取消|暂停|恢复|移除|重置|撤回).{0,12}(?:是谁|什么时候|何时)(?:的)?$",
        text,
    ):
        if re.search("早报|开场|收尾|晨报|主动|提醒|推送|偏好|同步|晚安|晚报", text):
            return dict(op="memory", audit=True)
        return dict(op="unclear", message="我没有完整的操作人记录。可以告诉我任务名，查一下现在的状态。")
    if not explicit_create:
        channel = wechat_request(text) or delivery.request(turn.prefs, text)
        if channel:
            if channel["op"] == "prefs" and re.match("请问", norm(turn.text)):
                return dict(op="wechat_status", topic="categories")
            return channel
    if not explicit_create and re.search("我不会|我还不会|我不懂|教教我|我没学过", text):
        return dict(op="guide", text=text)
    if (
        not explicit_create
        and re.search(
            "(?:听说|记得你|已经|之前|上次|刚刚|刚才|到底|你把|你给我|昨天|我有|是否|是不是|有没有).*(?:了没|[么吗嘛]|对不对|没有|过没)$|(?:了没(?:有)?|过没(?:有)?|对不对|对吗|真的么)$",
            text,
        )
        and re.search(
            "定时同步|自动同步|作业提醒|微信提醒|早报|晚报|开场|收尾|推送|主动提醒|学习时间|专注时长|默认专注|管家提醒",
            text,
        )
    ):
        return dict(op="memory")
    if re.search(
        "微信.*(?:收不到|不同步|断线|连不上|掉线|连接过期|同步失败|失败|失效)|(?:收不到|连不上).*微信", text
    ) and (
        not re.search("以后|每次|如果|提醒我|告诉我", text)
        or re.search("怎么办|怎么处理|怎么解决|怎么设置", text)
    ):
        return dict(op="wechat_status")
    if re.search(
        "怎么|如何|在哪里|在哪(?!一?门课)|去哪|哪里能|哪儿能|教程|教我|解释|干什么用|有什么用|是什么意思",
        text,
    ):
        return dict(op="guide", text=text)
    if re.search(catalog.OPEN, text) and re.search(
        "页面|入口|按钮|面板|推送设置|提醒设置|通知设置|同步设置|设置页", text
    ):
        return dict(op="guide", text=text)
    if (
        not explicit_create
        and re.fullmatch(
            r"告诉我(?!.*(?:当|如果|每|以后|一旦|时候|时就|再提醒|通知我|上课前|有新|新增|失败|变化|超过|后告诉我))(.+)",
            text,
        )
        and re.search("有哪些|有什么|啥时候|什么课|还有几|我有几|多少|什么安排|哪些|有什么ddl", text)
    ):
        text = text.removeprefix("告诉我")
        original = original.removeprefix("告诉我")
    if not explicit_create:
        from . import nudges

        at_end = focus_alerts.request(turn, original, lambda start: tasks(turn, start, start))
        if at_end:
            return at_end
        nudge = nudges.request(turn, text)
        if nudge:
            return nudge
        if re.fullmatch(r"(?:查看|看看|列出|查下|看一下)(?:我的|我设置的|已有的|全部的?)?提醒", text):
            return dict(op="rules")
        single = reminder_scope.named(text, clean_scope)
        if single:
            return single
        combined = changes.request(text, lambda core: tasks(turn, core, core), clean_scope)
        if combined:
            return combined
        overview = agenda.overview_request(turn, text)
        if overview:
            return overview
        periods = agenda.study_inquiry(turn, text)
        if periods:
            return periods
        history = learning.request(turn, text)
        if history:
            return history
        done = task_queries.completed_list(text)
        if done:
            return done
        if task_queries.inspect(text):
            return dict(op="list_all" if re.search("含已完成|包括已完成", text) else "list", scope=text)
        booking = study.request(turn, text)
        if booking:
            return booking
    custom = re.fullmatch(
        r"(?:先|暂时)?(开启|打开|恢复|启用|暂停|停止|停用|关闭|关掉)(?:所有|全部)?的?自定义提醒", text
    )
    if custom:
        return dict(op="prefs", patch={"custom": bool(re.fullmatch(ON, custom[1]))})
    cancel_rule = re.fullmatch(
        r"(?:取消|停掉|停用|停止|移除|删除|关掉|关闭)(?:那条|这个|这条|那一个|有关|关于)?(.{0,90}?)(?:的)?(?:自定义提醒|提醒规则|订阅规则|通知规则|规则|订阅|提醒)",
        text,
    )
    if cancel_rule:
        keyword = cancel_rule[1]
        index = re.fullmatch(COUNTER, keyword)
        if index:
            return dict(op="unwatch", index=number(index[1]))
        if (
            re.search("规则|订阅|自定义|每天|每晚|每周|每隔|告诉我|提醒我|同步失败|上课前", text)
            or keyword
            and not re.search(
                "作业|任务|临期|每日开场|收尾|建议|早间|通知|主动|推送|微信|截止|到期|日期|所有|全部|系统",
                keyword,
            )
        ):
            return dict(op="unwatch", query=keyword)
    cancel = re.fullmatch(r"取消(.{1,100}?)的?完成状态", text)
    if cancel:
        return dict(op="reopen", scope=clean_scope(cancel[1]))
    # A negative clause blocks the whole request. A direct preference like
    # “别再提醒我” still goes through the explicit reminder controls below.
    if re.search(
        r"(?:(?<![识特分区个类级告])别|不要|不想|不必|不用|无需|没有要|不要再|暂不|不要帮我|不要给我|先不|取消|不需要)"
        r"(?:再|先|帮我|给我|把|去|对|替我|让你|现在|自动|直接)*.*?"
        r"(?:删除|删掉|删了|勾|完成|改动|修改|改到|改成|改期|移除|移到|推迟|延期|同步|识别|新建|导入|开启|打开|关闭|关掉|开始|结束|执行|重新打开|安排|重试|清空|恢复|保存|绑定|关联|更新|撤销|撤回)"
        r"|不(?:要)?(?:打开|关掉|关闭|开启|同步|删除|开始|结束)|先别动|仅供参考|只是问|先不操作|不做改动|假如|假设",
        text,
    ) and not re.search("取消(?:完成|勾选|打勾)|(?:取消|停止)同步(?:任务)?$|取消专注|取消定时同步", text):
        return dict(op="unclear", message="好的，没有做改动。")
    if not explicit_create:
        status = statements.status(text, clean_scope)
        if status:
            return status
    if re.search(
        r"(?:没|未|还没|尚未|没有|并未|不是|并不是)(?:做完|搞定|完成|提交|删除|勾选|标记|改期|开启|关闭)(?:了|的|吧|吗|呀|啊|呢|过|哦)*$",
        text,
    ) and not re.search("标为|标记为|改成|改为|改回|设为|设成|恢复为|标回", text):
        return dict(op="list", scope=text)
    if re.search(
        "会怎样|会不会|会发生|会怎么样|想知道|为什么|是不是|是否|有没有|开着吗|开了吗|关了吗|启用了吗|开启了吗|关闭了吗|开了没|关了没|设置了没|状态|现在是|现在有",
        text,
    ):
        if re.search("作业提醒|推送时间|提前提醒", text):
            return dict(op="push", patch={})
        if re.search("开场|收尾|主动建议|微信提醒|临期提醒|时长偏好|定时同步|自动同步", text):
            return dict(op="memory")
    if re.search("专注|计时|番茄钟", text) and re.search(
        "还在|(?:结束|开始|暂停|停)(?:专注|计时|番茄钟)?了?[么吗没]", text
    ):
        return dict(op="focus", mode="status")
    if re.search("会怎样|会不会|会发生|想知道能否|如果.*(?:删除|修改|移动|改成|完成).*会", text):
        return dict(op="guide", text=text)
    if (
        not explicit_create
        and re.search("提醒|推送|主动消息|早报|收尾|晚报|开场|建议", text)
        and re.search("除了|除外|除去|例外|以外", text)
        and re.search(ON + "|" + OFF, text)
    ):
        return dict(op="unclear", message="这里有例外条件，我先不改设置。请分别说要保留和要关闭哪种提醒。")
    if not explicit_create:
        if re.search("上课期间|上课时|上课的时候|有课期间|专注期间|考试期间|开会时", text) and re.search(
            "不要|别|不需要|关闭|禁止|静音", text
        ):
            return dict(
                op="unclear", message="我还不能自动识别这段免打扰时间。请给出具体时段，原来的开关会保留。"
            )
        quiet = quiet_plan(turn, text)
        if quiet:
            return quiet
    switches = delivery.scoped(text, mixed_switches(text))
    if switches:
        return switches
    if re.search(
        "(?:然后|再|另外|并且|同时|并把|并|还要|,把|,再)(?:帮我|把|将|给我)?.{0,24}?(?:删|改到|改成|勾掉|标为|完成|打开|关闭|关掉|开启|同步|移除|恢复|启动专注|开始专注|结束专注|暂停专注|继续专注)",
        text,
    ) and re.search(
        "删|改到|改成|勾掉|标为|完成|打开|关闭|关掉|开启|同步|移除|恢复|启动专注|开始专注|结束专注|暂停专注|继续专注",
        re.split("然后|再|另外|并且|同时|并把|并|还要|,把|,再", text)[0],
    ):
        return dict(op="unclear", message="这里有几个不同操作。先告诉我要办哪一件，我会逐项核对。")
    if re.match(
        "^(?:告诉我|查看)?(?:有哪些|我有|看看|显示|查看|我的|我设置的)*(?:自定义提醒|提醒规则|订阅规则|自定义场景|我的规则)",
        text,
    ):
        return dict(op="rules")
    if re.match("取消|删除|移除|停止|关闭", text) and re.search(
        "自定义提醒|规则|订阅|第" + NUMBER + "条提醒", text
    ):
        match = re.search(COUNTER, text)
        return dict(op="unwatch", index=number(match[1]) if match else None)
    # A record of work belongs to the task being discussed. Only an explicit
    # creation verb, such as “新建任务”, should turn it into a new title.
    duration = re.fullmatch(
        rf"(?:记一下|记录下?|登记|补记|记下来|记下|录入)(?:一下)?(.{{0,100}}?)(?:的)?(?:实际)?(?:用时|耗时|花了|用了)(?:是|为|共)?({SPAN})(?:吧|哦|谢谢)?",
        text,
    )
    if duration:
        if dates.spans(duration[1]) or re.search(
            r"不|没|估|预计|或者|还是|大约|到|再加|只用|最多", duration[1]
        ):
            return dict(op="unclear", message="要给哪项任务记录多少分钟？请给我一个实际用时。")
        return dict(
            op="feedback", scope=clean_scope(duration[1]) or "它", minutes=dates.spans(duration[2])[0]
        )
    if re.match(r"^(?:记一下|记下|记下来|录入)(?:实际)?(?:用时|耗时|花了|用了)", text):
        return dict(op="unclear", message="想给哪项任务记录用时？请告诉我任务名和实际花了多久。")
    add_suffix = re.search(
        r"[,\s]*(?:能不能|可以|能)?(?:帮我|帮忙|请|替我|给我)?(?:记一下|记下来|记上|记下|记着|加个?日程|(?:加到|加入|记到)日历里?|加到清单|加个待办|建个任务)(?:吧|哈|哦|吗|么|谢谢)?$",
        original,
    )
    if (
        add_suffix
        and add_suffix.start() > 0
        and not re.search(
            TASK_MUTATION
            + "|什么|怎么|哪[些个]|是否|有没|想知道|能否|需不需要|没让|不用|不想|不要|不必|别帮我",
            text,
        )
    ):
        return create("新建任务 " + original[: add_suffix.start()], turn.now)
    if re.search("(?:新建|添加|创建|新增)(?:了|过)?(?:哪些|什么|多少|几个|几项)", text):
        return tasks(turn, text, original)
    if re.match(r"^(?:(?:在|往)清单里)?(?:新建|新增|创建|添加|加|记|建|录入)", original) and not re.search(
        "^(?:记住|记录|记一下我的|加个?提醒|加入第|添加第|录入文本)", original
    ):
        made = create(original, turn.now)
        if made:
            return made
    no_nudge = re.search(
        r"(?:(?<![识特分区个类级告])别(?!忘了)|不[要用必]|不需要|无需|不想|不许|不希望|不准|不再|不打算|不允许|禁止)"
        r"[^。;]{0,160}?(?:提醒(?:一下)?我|通知我|叫我|喊我|告诉我|敲我|给我发消息|发微信给我|给我发微信)",
        text,
    )
    if no_nudge and not re.search("免打扰|作业提醒|主动消息|临期提醒|开场|收尾|早报|晚报", text):
        if re.search("改到|推迟|更新|勾掉|删除|改为|改成|设置为|调整到", text):
            return dict(
                op="unclear", message="我听到了改动和取消提醒两个要求。哪条提醒要取消？任务和提醒都还没动。"
            )
        before = text[: no_nudge.start()].strip(TRIM)
        subject = (("" if before in ("我", "我也", "你", "请你") else before) + text[no_nudge.end() :]).strip(
            TRIM
        )
        subject = re.sub(
            "^(?:以后|今后|关于|给我|再|请|了|要|交|提交|写|做)|(?:了|啦|吧)$", "", subject
        ).strip(TRIM)
        if subject:
            return dict(op="unwatch", query=subject)
        return dict(op="unclear", message="要停掉哪种提醒？可以说“查看提醒规则”或“关闭所有主动消息”。")
    task_rule = None if reminder_scope.account(text) else specific_reminder(turn, text)
    if task_rule:
        return task_rule
    if re.fullmatch(
        r"(?:以后|早上|每天|早晨|今后)*(?:别|不要|不用|不必)(?:再|给我|跟我|向我|早上|每天|早晨)*(?:报任务|说任务|介绍任务|报待办|汇报日程|汇报任务|问好|打招呼)了?",
        text,
    ):
        return dict(op="prefs", patch={"morning": False})
    if re.fullmatch(
        r"(?:以后|今后|早上|早晨|每天|再|不想|别|不要|不用|不必|给我|跟我|和我|主动|再也)+(?:打招呼|问好)(?:啦|了|吧)?",
        text,
    ) and re.search(OFF, text):
        return dict(op="prefs", patch={"morning": False})
    if re.search("(?:别|不要|不希望|不用|停止|取消).*(?:每周|每天|每晚|每日|每早).*(?:提醒我|叫我)", text):
        return dict(op="rules")
    if re.search("语气|口吻|说话|交流|措辞|回复", text) and re.search(
        "简短|精简|温柔|简洁|简明|少说点|温和|自然一点", text
    ):
        return delivery.scoped(text, setting(turn, text))
    if (
        re.search(
            "告诉我|通知我|喊我|提醒我|敲我|叫我(?=起床|去|交|一下|一声|$)|(?<=[点半分])叫我|课前.{1,22}叫我|给我发消息|发微信给我|微信上告诉我|给我发微信|说一声|跟我说(?!话)|提醒一下我|提醒我一下",
            text,
        )
        and re.search(
            "每当|当|如果|一旦|以后|只要|有新|新作业|新任务|出现|失败|过期|截止前|超过|每天|每日|每早|每晚|工作日|周末|每周|每隔|每过|每个|时候|时(?:请|就|提醒|通知)|新增|变成|结束|完成后|每次|快截止|课前|上课日|考试日|有课的日子|有考试的日子|课程开始前|每节课|过(?:半|[一二三四五六七八九十两0-9]+)个?(?:分钟|小时|刻钟|钟头)|(?:分钟|小时|刻钟|钟头|天)(?:之|以)?后|明[早晚天]|今天|今晚|后天|周[一二三四五六日天]|(?:星期|礼拜)[一二三四五六日天]|点|[:：]",
            text,
        )
        and not re.search(
            "作业(?:提前|截止前)|提前.*(?:作业|ddl)|所有任务|只有日期|默认|作业提醒|怎么称呼", text
        )
    ):
        return dict(op="watch", text=text, label=turn.text)
    if re.fullmatch("(?:打开|查看|看看)?(?:我的)?(?:通知|通知列表|通知中心|未读通知)", text):
        return dict(op="list", scope="通知")
    if re.match(IMPORT, original, re.S) and len(original) > 20:
        return source(text, original)
    if re.search(
        "不要.*(?:删除|修改|完成|勾选|改期|提交|移除)|(?<![识特分区个类级告])别(?:再|给我|帮我|把|去|去给)?.*(?:删|改期|勾选|提交|完成|移除)|暂时不|先不(?:删|改|做|勾)|不用(?:删|改|做|勾)|不想(?:删|改|做|勾)|假如|假设|如果",
        text,
    ):
        return dict(op="unclear", message="没有做改动。你可以直接问我想了解的内容。")
    if re.search("恢复默认头像|移除头像|删除头像|清空头像|重置头像|还原头像|取消自定义头像", text):
        return dict(op="avatar", reset=True)
    if avatar_command(text) and not re.search(catalog.OPEN, text):
        return dict(op="avatar")
    if re.search("邮箱|邮件|发件人", text):
        mailbox_choice = re.search("第(" + NUMBER + ")(?:个|只|号)(?:绑定的?)?(?:邮箱|邮件账户)", text)
        if (
            mailbox_choice
            and re.search("检查|查收|同步|拉取|收取", text)
            and not re.search(
                "历史|情况|最近|状态|何时|多久|有没有|是否|过吗|同步了没|成功|失败|记录|结果", text
            )
        ):
            return dict(op="mail", index=number(mailbox_choice[1]))
        mailplan = mailbox.intent(
            text, False if re.search(OFF, text) else True if re.search(ON, text) else None
        )
        if mailplan:
            return mailplan
    if re.search("打开.*(?:提醒设置|通知设置|设置.*通知|定时同步设置|同步设置)", text):
        return dict(op="guide", text="教学网设置" if "同步" in text else "推送")
    if (
        "重新打开" not in text
        and re.search(catalog.OPEN, text)
        and (
            re.search(selection.QUOTED, text)
            or any(norm(t.get("title")) in text and len(norm(t.get("title"))) >= 2 for t in turn.tasks)
        )
    ):
        return dict(op="detail", scope=re.sub(catalog.OPEN, "", text), navigate=True)
    if (
        re.search("作业提醒|任务提醒", text)
        and reminder_scope.account(text)
        and re.search(ON + "|" + OFF, text)
    ):
        return setting(turn, text)
    if re.search(catalog.OPEN, text) and not re.search(
        "重新打开|打开.*(?:开关|提醒|推送|通知|同步|建议|开场|收尾|询问)|恢复", text
    ):
        return dict(op="guide", text=text)
    if not re.search(
        "新建|移除|修改|删除|导入|提醒|通知|勾掉|取消|锁定|解锁|改到|改为|改成|备注|描述|记住|安排一下|日程表设置",
        text,
    ) and re.search(
        r"课表|什么课|哪些课(?!程作业)|有课|上课(?!件)|几节课|几门考试|哪些考试|有(?:没有|什么|几场)?考试|考试安排|日程|(?:查看|看看|查询|今天|明天|本周|下周).*(?:学习安排|学习时段|学习计划|安排了.*学习时间)|(?:安排了|排了|预约了|已安排|有)(?:什么|哪些|多少|几段|的)?学习时间|有(?:哪些|什么|啥|几项|多少)安排",
        text,
    ):
        mode = (
            "class"
            if re.search("课表|什么课|哪些课|有课|上课(?!件)|几节课", text)
            else "exam"
            if "考试" in text
            else "study"
            if "学习" in text
            else "all"
        )
        return dict(op="agenda", mode=mode, text=text)
    if re.search(
        "起床|睡觉|入睡|就寝|喜好|提醒|推送|通知我|偏好|记忆|时长|习惯|语气|专注|默认|定时|同步|作息|学习时间|学习时段|空闲|可用时|有空|问我|用时|记住|叫我|称呼|昵称|以后|收尾|开场|主动|邮件|邮箱|作业通知|系统通知|别打扰|我的设置|晨报|简报|早报|早安|晚报|晚安|总结|温柔|简洁|简短|说话|设置|截止前|每步|喜欢|每天",
        text,
    ):
        plan = delivery.scoped(text, setting(turn, text))
        if plan:
            return plan
    plan = source(text, original)
    if plan:
        return plan
    if turn.displayed("imports"):
        index = re.fullmatch(
            r"(?:看看|查查|看一下|查看|显示|打开|展开)?第("
            + NUMBER
            + ")[条次个项份](?:的)?(?:详情|结果|记录|是什么|呢)?",
            text,
        )
        if index:
            return dict(op="history", index=number(index[1]))
    if re.match(
        "^(?:查看|看看|显示|去|来|给我看)?(?:日历|课表|手机日历|账号|个人资料|设置|账户设置|手机日历设置|快捷录入|头像|微信绑定|微信直聊|管家设置|教学网设置|使用指南|可用时段|导入页面|学习安排|意见反馈|系统通知|数据来源|微信管家|通知设置)$",
        text,
    ):
        return dict(op="guide", text=text)
    return tasks(turn, text, original)
