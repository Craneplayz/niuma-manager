"""Select which proactive messages also go to Weixin. A direct answer always follows its sender."""

import re

# A rule can have many different triggers, but is always a user-created alert.
CATEGORIES = {
    "morning": "每日开场",
    "evening": "每日收尾",
    "deadline": "临期提醒",
    "tips": "主动建议",
    "custom": "自定义提醒",
    "result": "网页导入结果",
}
FIELDS = {name: "wechat" + name.capitalize() for name in CATEGORIES}


def enabled(prefs, purpose):
    if not purpose:
        return True
    category = "custom" if purpose.startswith("rule:") else purpose
    if category not in FIELDS:
        return False
    return prefs["wechat"] and prefs.get(category, True) and prefs.get(FIELDS[category], True)


def describe(prefs):
    if not prefs["wechat"]:
        return "微信主动提醒已关闭，仍可直接提问。"
    active = [label for category, label in CATEGORIES.items() if enabled(prefs, category)]
    if not active:
        return "没有选中可发往微信的主动消息，仍可直接提问。"
    return "微信转发已选" + "、".join(active) + "。"


def prune(turn):
    """Drop unsent copies, never undo an existing rule or a web conversation."""
    for category in CATEGORIES:
        if not enabled(turn.prefs, category):
            purpose = "rule:%" if category == "custom" else category
            turn.db.execute(
                "DELETE FROM butler_outbox WHERE user_id=? AND purpose LIKE ?", (turn.uid, purpose)
            )


_KINDS = {
    "morning": r"每日开场|开场(?:总结|简报|提醒)?|早安|早报|晨报|早间简报|早间提醒|早上简报",
    "evening": r"每日收尾|收尾(?:总结|提醒)?|晚报|晚安|晚间回顾|晚间总结|晚上总结|每日回顾|睡前回顾",
    "deadline": r"(?:作业|任务)?(?:临期|临近截止|临近|快到期|截止|到期)(?:的)?(?:提醒|通知|推送)?|(?:作业|任务)(?:的)?(?:提醒|推送)",
    "tips": r"主动建议|主动提示|贴心建议|建议提醒|积压与同步异常建议",
    "custom": r"自定义(?:的)?(?:提醒|通知|规则)|自己设的提醒",
    "result": r"(?:(?:网页|网站)(?:上|端)?(?:的)?)?(?:导入|识别|同步)结果",
}
_CHANNEL = r"(?:在|用|通过|往|到|给|发到|发给|推送到|发往)?(?:我的?)?微信(?:上面|上|里面|里|端|直聊|那边)?的?"
_OFF = r"关掉|关闭|停用|取消|禁用|停掉|关了|关上|停止|(?<!相)关(?!于|系|联|注|键)|不要再?|(?<![识特分区个类级告])别再?|不用再?|不想再?|不再|不需要再?|不接收|不发"
_ON = r"开启|打开|启用|开通|开一下|开起来|开着|恢复|允许|开了|开(?!场|始|课|学|会|卷)"
_ONLY = r"只(?:想要|想|要)?|仅(?:仅)?"
_KEEP = r"(?:(?:在)?网页(?:上|里|端)?|其他|其它|其余|剩下的|(?:作业)?截止的?提醒)(?:也|的|还是|都)?(?:提醒)?(?:照常|保持原样|保持不变|照旧|不变|不动|保留|留着)(?:提醒我?|接收|发送|发|就好)?"
_PARTS = r"^(?:再|我的|给我|主动(?=发)|发给我|发来|推送|发送|接收|收到|发|收(?!尾)|保留|留|要|把|的|这个|那些|所有|这些|一下|都)+|(?:都|的|一下|了|给我|发给我|推送给我|发|(?<!作业|任务)推送|发了|吗|呢|吧|啦|哦|,)+$"
_UNCLEAR = dict(
    op="unclear",
    message="我还没改设置。你可以说“微信只发临期提醒”或“关闭微信早报”。网页和系统通知可单独设置。",
)


def request(prefs, raw):
    """Accept complete channel-scoped switches only. Never widen an uncertain one to the account."""
    text = raw.replace("clawbot", "微信")
    if "微信" not in text:
        return None
    if re.search(
        "没收到|没收着|没提醒|没发|不推送了|没动静|没消息|收不到|没推送|没提示|为什么.{0,8}不发", text
    ):
        if not re.search("以后|如果|当.*时|每次|提醒我|告诉我", text):
            return dict(op="wechat_status", topic="delivery")
    if (
        re.search("哪些|什么|开着吗|关着吗|开了吗|关了吗|有没有开|设置情况|开了没", text)
        and re.search("提醒|推送|消息|通知|早报|晚报|开场|收尾", text)
        and not re.search("任务|今天|昨天|上周|刚刚|记录|历史|说过|聊过|问过", text)
    ):
        return dict(op="wechat_status", topic="categories")
    if re.fullmatch(
        rf"(?:看|查看|打开|去|进入|检查)?{_CHANNEL}(?:提醒|主动消息|推送|消息|通知)?设置(?:页面|页)?", text
    ):
        return dict(op="wechat_status", topic="categories")
    # A whole-channel switch is valid only if there is no subject, date or exception.
    whole = re.fullmatch(
        rf"(?:今后|以后)?(?:只|就|把|将|我的?)?(?P<act>{_OFF}|{_ON})(?:给我发)?{_CHANNEL}(?:所有的?|全部的?)?"
        rf"(?:主动)?(?:提醒|推送|通知|消息)(?:了|吧)?(?:,(?:但是?|而)?{_KEEP})?",
        text,
    ) or re.fullmatch(
        rf"(?:今后|以后)?(?:只|就|把|将)?{_CHANNEL}(?:所有的?|全部的?)?(?:主动)?(?:提醒|推送|通知|消息)(?:都)?"
        rf"(?P<act>{_OFF}|{_ON})(?:了|吧)?(?:,(?:但是?|而)?{_KEEP})?",
        text,
    )
    if whole:
        if "," in text and "网页" not in text.split(",")[1]:
            return dict(_UNCLEAR)
        return dict(op="prefs", patch=dict(wechat=bool(re.fullmatch(_ON, whole["act"]))))
    if re.search(r"就(?:发微信|提醒|告诉|通知)|提醒我(?:去|带|写|做|交)|每次|一旦|上课前|早八", text):
        return None
    if not any(re.search(p, text) for p in _KINDS.values()):
        return None
    if re.search("怎么|哪儿|如何|哪里|设置页", text):
        return None
    if re.search("改成|改为|设成|设为|调成|改到|调到|设置为", text) and re.search(
        "早报|开场|收尾|晚报|作业提醒|临期提醒", text
    ):
        return dict(
            op="unclear",
            message="微信沿用网页的提醒时间，不能单独改时。两边都没动。可以说“关闭微信早报”只调整接收内容。",
        )
    if not re.search(rf"{_ON}|{_OFF}|{_ONLY}", text):
        return None
    if re.search(
        rf"(?:{_ONLY})(?:通过|在|用)微信|只有微信|如果|假如|假设|是否|是不是|已经|听说|举例|以前|上次|没让|别关|不要关|没说|没有开|没开|不想关",
        text,
    ):
        return dict(_UNCLEAR)
    # Preserve an explicit instruction to leave other channels or categories unchanged.
    clauses = re.split(r"[,;](?:但是?|而|不过)?|但是?", text)
    keep = [piece for piece in clauses if re.fullmatch(_KEEP, piece)]
    clauses = [piece for piece in clauses if piece and piece not in keep]
    if len(clauses) != 1:
        return dict(_UNCLEAR)
    body = re.sub(
        r"^(?:以后|今后|平常|每天|从现在起|请|我想要?|我希望|我要|我|帮我|你|把|将|先|就)+", "", clauses[0]
    )
    body, count = re.subn(_CHANNEL, "", body)
    if count != 1:
        return dict(_UNCLEAR)
    # Parse the operation separately so “只关微信早报” cannot mean “只发早报”.
    body = re.sub(r"^(?:我想要?|我希望|我要|你|以后|今后|请|帮我|把|将|先|就)+", "", body)
    only = re.match(_ONLY, body)
    if only:
        body = body[only.end() :]
    actions = list(re.finditer(rf"{_OFF}|{_ON}", body))
    if len(actions) > 1 or not actions and not only:
        return dict(_UNCLEAR)
    on = not actions or not re.fullmatch(_OFF, actions[0][0])
    if actions:
        body = body[: actions[0].start()] + body[actions[0].end() :]
    titles = re.sub(_PARTS, "", body)
    kinds = []
    for title in re.split(r"、|和|以及|与|及", titles):
        category = next((key for key, pattern in _KINDS.items() if re.fullmatch(pattern, title)), None)
        if not category or category in kinds:
            return dict(_UNCLEAR)
        kinds.append(category)
    if not kinds:
        return dict(_UNCLEAR)
    limited = bool(only and on)
    if limited and any("网页" not in phrase for phrase in keep):
        return dict(_UNCLEAR)
    if any("截止" in phrase for phrase in keep) and "deadline" in kinds:
        return dict(_UNCLEAR)
    patch = {FIELDS[key]: on for key in kinds}
    labels = "、".join(CATEGORIES[k] for k in kinds)
    broad = bool(re.search(r"(?:作业|任务)的?(?:提醒|推送)", titles))
    if on and (limited or not prefs["wechat"]):
        # Re-enabling one kind must not bring every muted source back.
        patch = {field: key in kinds for key, field in FIELDS.items()}
        patch["wechat"] = True
        limited = True
    extra = [k for k in kinds if on and k in prefs and not prefs[k]]
    if extra and any("网页" in phrase for phrase in keep):
        return dict(
            op="unclear", message="网页上的这类提醒目前已关闭。请先开启对应的管家提醒，再选是否同时发到微信。"
        )
    patch.update(dict.fromkeys(extra, True))
    action = "微信只接收" if limited else "微信也接收" if on else "微信停发"
    explanation = action + labels
    if extra:
        explanation += "，同时在网页开启" + "、".join(CATEGORIES[k] for k in extra)
    else:
        explanation += "，网页设置不变"
    if broad:
        explanation += "。系统作业提醒时间不变"
        if not limited and "custom" not in kinds:
            explanation += "，单独设的提醒也不变"
    return dict(op="prefs", patch=patch, description=explanation, tentative=limited or broad or bool(extra))


def scoped(text, fallback):
    """Do not apply a channel-specific request to all devices via another parser."""
    if not re.search("微信|clawbot", text):
        return fallback
    if fallback and fallback["op"] == "push" and fallback.get("patch"):
        return dict(_UNCLEAR)
    if (
        fallback
        and fallback["op"] == "prefs"
        and (set(CATEGORIES) | {"morningAt", "eveningAt", "wechat"}).intersection(fallback["patch"])
    ):
        return dict(_UNCLEAR)
    return fallback
