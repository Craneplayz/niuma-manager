"""A duration in a task edit is not permission to replace the account's reminder schedule."""

import re

from . import dates, selection


# Only consume a known, complete set of account qualifiers. A date, course, title,
# quoted phrase, unhandled negation or extra instruction must survive this check.
_TERM = re.compile(
    rf"{dates.CLOCK}|{dates.SPAN}|"
    r"只有日期|只写了日期|只有天|只有日子|没有时刻|没有时间|没写时刻|没写时间|没写几点|无时间|"
    r"具体时间|精确时间|明确时间|有时间|有时刻|有具体时间|写了几点|"
    r"提前|截止前|到期前|当天|截止|到期|"
    r"以后|今后|往后|平时|固定|一直|统一|全部|所有|每个|每一项|每份|每一份|默认|账号|系统|"
    r"提交|作业|任务|待办|通知|提醒|推送|时间|时刻|设置为|设置成|设置|"
    r"修改为|调整为|调整到|调到|调为|改成|改为|改到|改下|设成|设为|换成|"
    r"关掉|关闭|取消|禁用|停用|停止|不再|不要再|不用再|不需要|不要|不用|不想|别再|别|关了|关上|"
    r"开启|打开|启用|开通|设为开|开一下|开起来|开着|恢复|允许|开了|"
    r"一下|和|以及|还有|同时|[在把将给我向交为对的都吧哈哦也请了前再及只、,]"
)
_ACCOUNT = re.compile("作业|任务|待办|默认|账号|统一|系统|全部|所有|推送设置")
_UNCLEAR = dict(
    op="unclear",
    message="我还没改账号的作业提醒。要改某一项，可以说“实验报告提前一小时提醒我”。要统一设置，可以说“作业提前一小时提醒”。",
)


def account(text):
    if not _ACCOUNT.search(text):
        return False
    pos = 0
    while pos < len(text):
        term = _TERM.match(text, pos)
        if not term:
            return False
        pos = term.end()
    return True


def schedule(text, patch):
    if not patch:
        if re.search("改到|改成|调整|设置为|调到|改为", text):
            return dict(_UNCLEAR)
        return dict(op="push", patch={})
    if not account(text):
        return dict(_UNCLEAR)
    if re.search("关|取消|停用|停止|禁用|不要|不想|不用|别|不再", text) and (
        re.search("开启|打开|启用|恢复|允许|开了|开着", text)
        or re.search(dates.SPAN + "|" + dates.CLOCK, text)
    ):
        return dict(op="unclear", message="原来的作业提醒还在。要关掉整类提醒，还是只调整其中一个时间？")
    return dict(op="push", patch=patch)


def named(text, clean_scope):
    """Resolve a single named lead or propose removing the matching rule, never the global schedule."""
    if "提醒" not in text or account(text):
        return None
    if re.search(
        r"微信|clawbot|网页|所有|每次|每周|每天|周末|工作日|周[一二三四五六日天]|以后|星期|如果|没有|取消完成|"
        r"浏览器|系统通知|设备|本机|自定义|设置页|怎么|如何|什么时候|几条|[,;]|"
        r"刚才|刚刚|刚设|刚加|第.+条|作业提醒时间不变|开场|收尾|临期|教学网|同步|课前|早八|上课|默认为",
        text,
    ):
        return None
    action = re.fullmatch(
        rf"(?P<subject>.+?)(?:的)?(?:作业|任务)?提醒(?:时间)?(?:调整为|设为|设置为|设成|改成|改为|调到|改到)"
        rf"(?P<lead>{dates.SPAN})(?:吧)?",
        text,
    )
    stop = re.fullmatch(
        r"(?:关掉|关闭|取消|停掉|停用|停止)(?P<subject>.+?)的?(?:作业|任务)?提醒(?:吧)?", text
    ) or re.fullmatch(r"(?P<subject>.+?)的?(?:作业|任务)?提醒(?:关了|关掉|关闭|停掉|取消|停用)(?:吧)?", text)
    inspect = re.fullmatch(
        r"(?:看看|查看|查下|查一下|查询)?(?P<subject>.+?)的(?:作业|任务)?提醒(?:时间|设置|规则|是什么|提前多久|是什么时候)?",
        text,
    )
    match = action or stop or inspect
    if not match:
        return None
    subject = clean_scope(match["subject"])
    if not subject or re.fullmatch(
        "作业|任务|待办|默认|系统|提醒|所有|全部|账号|以后|我的|提前|查看|看看|查下|我设置", subject
    ):
        return None
    if inspect and not action and not stop:
        if re.search(
            "提前|截止前|通知|关掉|关闭|推送|开启|提醒|取消|有时间|写了|日期|几点|时刻|勾掉|改期|改到|改成|新建|添加|时间|每天|每晚|每个|专注",
            subject,
        ):
            return None
        if not re.search(selection.QUOTED, subject) and not re.search(
            "看看|查看|查下|查询|设置|规则|是什么|提前多久", text
        ):
            return None
        return dict(op="rules", query=subject)
    bare = re.sub(selection.QUOTED, "", subject)
    if re.search("不是|没说|不|别|曾经|以前|昨天|假如|为什么|听说|你|删除|改期|完成|设置|提醒|取消", bare):
        return dict(_UNCLEAR)
    if action:
        return dict(
            op="watch_task", scope=subject, lead=dates.spans(action["lead"])[0], replace=True, tentative=True
        )
    return dict(op="unwatch", query=subject.strip('《》「」“”"'))
