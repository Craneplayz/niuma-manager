"""Distinguish reports about a task from requests to change it."""

import re

from . import alarm_series, dates, selection

# Keep the user's phrasing here. Stripping conversational prefixes too early
# can turn a question about a previous setting into a new instruction.
RETELLING = re.compile(
    r"^(?:(?:我|你|咱们)?(?:刚才|刚刚|上次|上回|之前|先前|曾经)(?:我|你|让你|帮我|已经|把|将|是不是|有没有|是否))"
    r"|^(?:我|你)(?:刚才|上次|上回|之前|曾经)"
    r"|不是说|没(?:有)?说(?:过)?|(?:我|你)(?:曾经|之前)?说(?:过|的是)|我的意思不是|你没把|你没有把"
    r"|(?:举(?:个)?例|示例|打比方|比方说|假设|假如|比如说|假使)|(?:了还是没|了没|了没有)(?:动|改|做)?[啊呀呢]?$"
)
INQUIRY = re.compile(
    r"^(?:请问|请|麻烦|能否|能不能|可以|帮我|替我|请你|你能)*(?:告诉我|说说|看看|看下|查查|查询|查一下|查看|解释|回答|分析)"
    r"|(?:是不是|是否|有没有|为什么|什么时候可以|会怎样|会怎么样|会不会|怎么才能|想知道|由我决定|要不要|是不是应该)"
)
PROSPECT = re.compile(
    r"(?<!主)要是|不应该|(?:我|暂时|肯定|今天|明天)不会|(?<!能)不能|先别急|或许|打算|计划要|考虑(?:一下)?|还在想|暂时不想|不能确定"
)
NOT_DONE = re.compile(
    r"(?:并?没(?:有)?|尚?未|没能|不算|快要?|就快|准备|差(?:一)?点(?:就)?|没来得及|不一定|才刚要|还差.{0,8}才[能可]?|计划)"
    r"(?:真的?|完全|都|已经|能|就)?(?:搞定|弄好|完成|做完|写完|交了|提交|交完|交好|交啦)"
)
READ = {
    "help",
    "guide",
    "list",
    "list_all",
    "more",
    "detail",
    "memory",
    "history",
    "review",
    "recall",
    "rules",
    "free",
    "agenda",
    "material_help",
    "submission",
    "sync_status",
    "mail_status",
    "public_list",
    "wechat_status",
    "unclear",
}


def protect(turn, plan):
    """A rhetorical or historical question must not leave '确认' armed."""
    if plan and (
        plan["op"] in READ
        or plan["op"] == "focus"
        and plan.get("mode") == "status"
        or plan["op"] in ("push", "mail_profile")
        and not plan.get("patch")
        or plan["op"] == "mail_ignored"
        and "index" not in plan
        or plan["op"] == "timetable"
        and plan.get("mode") == "list"
        or plan["op"] == "import"
    ):
        return plan
    raw = turn.text
    text = re.sub(selection.QUOTED, "《》", dates.norm(raw)).strip("!。?~,")
    op = plan["op"] if plan else None
    if op in ("prefs", "schedule", "push", "availability", "completion") and not (
        op == "prefs" and set(plan["patch"]) == {"notes"}
    ):
        if re.search(
            r"听说|据说|好像已经|昨天|前天|早些时候|上次|曾经|已经|不是(?:叫|让|要)|我没(?:叫|要求)|"
            r"^(?:我|你|请问|请|帮我|麻烦|,)*(?:之前|刚才|上回|过去|以前|上周|上个月)",
            text,
        ):
            return dict(op="memory", audit=True)
        if (
            op == "prefs"
            and not plan.get("dailyDigest")
            and {"morning", "evening", "deadline", "tips", "wechat", "custom"}.intersection(plan["patch"])
        ):
            if re.search(
                "周末|工作日|每周|周[一二三四五六日天]|星期|这个月|本周|下周|这周|今天|今晚|明天|明晚|明早|后天|本次|这一次",
                text,
            ):
                return dict(
                    op="unclear",
                    message="这是每天生效的设置。你提到的时段更短，我还没改。可以单独设一次提醒或临时免打扰。",
                )
    if op in ("create", "create_batch") and re.match(
        r"^(?:请|帮我|给我|麻烦|我要|我想)*(?:新建|新增|创建|添加)(?:一?[件条个份项])?(?:任务|待办|事项|作业|日程)",
        text,
    ):
        return plan
    # A quoted past request or denial is not a new subscription, even when it
    # contains both a complete time and an action. Test the instruction before
    # the call, preserving a note such as “提醒我不要再刷手机”.
    if op in ("watch", "watch_task", "nudge", "choose_lesson", "lesson_day", "unwatch"):
        trigger = alarm_series.CALL.split(text, maxsplit=1)[0]
        if RETELLING.search(trigger) or re.search(
            r"不是(?:要|叫|让)|并非|先不|暂时?不|不可以|不应该|不准|(?<!能)不能|不打算|"
            r"不需要你|没(?:有)?让|没叫|你忘了|我忘了|忘记了|说的是|(?:昨天|前天|上周|以前)(?:我|你|对你|曾)?(?:说|叫|让|问|提过)|只是想问|刚才说|例如|比如|举例",
            trigger,
        ):
            return dict(
                op="unclear", message="没有更改提醒。如果想核对以前设过的提醒，可以说“查看提醒规则”。"
            )
    # A valid trigger has an event or a clock preceding the notification.
    if op in ("watch", "nudge") and not re.search(r"^(?:请|能否|帮我|麻烦)*(?:告诉我|看看|查查)", text):
        if re.search(
            r"(?:如果|要是|每|一旦|以后|当|之后|前|后|时候|结束|变化|截止|过期|点|:).+(?:提醒|通知|告诉|说一声)",
            text,
        ):
            return plan
    if (
        op in ("complete", "step", None)
        and NOT_DONE.search(text)
        and NOT_DONE.search(
            selection.mentioned(text, [dates.norm(t["title"]) for t in turn.tasks if len(t["title"]) > 2])[1]
        )
        and not re.search(r"(?:未完成|没做完|没写完|还没完成)(?:的)?(?:任务|作业|都|全部|统统)", text)
    ):
        return dict(op="unclear", message="听起来还没做完，我先保留现在的状态。")
    if op in ("undo", "restore") and not re.search(r"假设|要是|[吗么]|怎么|以前|没有|不是|[?？]", raw):
        if re.match(r"^(?:帮我|请|麻烦)?(?:撤销|撤回|恢复|找回|从回收站)", text):
            return plan
    if (
        PROSPECT.search(text)
        or RETELLING.search(text)
        or INQUIRY.search(text)
        or re.search(r"了(?:吗|没)|了么|了吗|了没有", text)
    ):
        if op in ("push", "prefs", "schedule") and re.search(
            "早报|晚报|开场|收尾|提醒|推送|同步|主动消息", text
        ):
            return dict(op="memory", audit=True)
        if op in ("trash", "restore", "complete", "deadline", "reopen", "edit") and RETELLING.search(text):
            return dict(op="recall", edits=True, via=None, text=text, historyQuestion=True)
        return dict(op="unclear", message="我先不改。需要执行时，可以直接告诉我具体操作。")
    return plan


# An explicit target state takes precedence over a verb inside that state.
TARGET = re.compile(
    r"(.+?)(?:的?状态)?(?:标记?|设(?:置)?|改|恢复|划)(?:为|成|回|到)"
    r"(?P<negative>(?:还|尚|仍然|依然)?(?:未|没(?:有)?))?(?:已(?:经)?)?(?:完成|做完|写完)"
    r"(?:状态|了|吧|啦|呀|谢谢)*$"
)
VERB = r"完成|写完|做完|搞定|弄好|写好|补完|交完|提交|交"
MARK = r"(?:勾上|勾掉|勾选|勾一下|划掉|打(?:个|上)?[勾钩]|标记?(?:一下|成|为)?(?:已)?完成)"
EXPLICIT = re.compile(
    rf"[,。](?:帮我|请|麻烦|给我|把它|将它|在清单里|顺便|直接|把这项|把这个|把这份)*{MARK}(?:它|这项|这份)?(?:吧|啦|呀|谢谢)*$"
)
FRONT = re.compile(
    rf"^(?:我|刚刚|刚才|刚|终于|已经|已|在教学网|在网上|把它)*(?:{VERB})(?:了|啦|咯)(.+?)(?:了|啦|咯)?$"
)
END = re.compile(
    rf"^(.+?)(?:我|刚才|刚刚|刚|已|已经|终于|在教学网|在网上)*(?P<verb>{VERB})(?P<ending>了|啦|咯|好啦|了呀|了啊)?$"
)


def status(text, clean_scope):
    if re.match("^(?:记一下|记下|记个|记一条|记一件|录入|加个|建个|新建|新增|添加|创建|识别|导入)", text):
        return None
    if re.search(
        "步骤|第"
        + dates.NUMBER
        + "步|通知|已读|未读|有几|哪些|什么|多少|几项|什么时候|哪天|吗|是否|了没|怎么|有没有|详情|查询|查看|看看|了呢|好没|的任务名",
        text,
    ):
        return None
    if re.fullmatch(
        r"(?:我)?(?:终于|刚|刚刚|已经|已)*(?:做完|搞定|完成|弄好)(?:啦|了|咯)(?:啊|呀|耶|谢谢)?", text
    ):
        return dict(op="complete", scope="它")
    reverse = re.fullmatch(
        r"(?:标记?|把|恢复|设(?:置)?|改)(.+?)(?:为|成|回)(?:未|没(?:有)?)(?:完成|做完|写完)(?:吧)?", text
    )
    if reverse and not re.search("设|改|标|恢复|备注|标题|课程|内容|清空|专注|删除|提醒", reverse[1]):
        return dict(op="reopen", scope=clean_scope(reverse[1]))
    match = TARGET.fullmatch(text)
    if (
        match
        and not EXPLICIT.search(text)
        and not re.search("备注|标题|描述|课程|名字|名称|记忆|用时|提醒|专注|优先级", match[1])
    ):
        scope = clean_scope(match[1]) or "它"
        return dict(op="reopen" if match["negative"] else "complete", scope=scope)
    if re.search(
        "不|没|未|除了|除外|提醒|别|专注|计时|之前|以后|修改|优先级|备注|标题|描述|估时|清空|取消|删除|计划安排",
        text,
    ):
        return None
    mark = EXPLICIT.search(text)
    clause = text[: mark.start()] if mark else text
    direct = re.fullmatch(r"(.+?)(?:勾一下|划掉)(?:吧|一下|谢谢)?", clause)
    if direct:
        return dict(op="complete", scope=clean_scope(direct[1]) or "它")
    before = FRONT.fullmatch(clause)
    after = END.fullmatch(clause)
    if mark and before:
        return dict(op="complete", scope=clean_scope(before[1]))
    if after and (mark or after["ending"]):
        scope = clean_scope(after[1])
        if not scope or re.search(
            r"^已|标(?:记)?(?:成|为)?$|设(?:置)?[为成]$|(?:需要|还要|得|准备|要|会|才|准备要|争取)$", scope
        ):
            return None
        # Keep uncertain report-only wording as a proposal. An explicit
        # second clause such as “勾掉吧” is sufficient to proceed.
        tentative = not mark and after["verb"] in ("写完", "写好", "补完")
        return dict(op="complete", scope=scope, **({"tentative": True} if tentative else {}))
    return None
