"""Read the user's own conversation. Never replay a quoted instruction as an action."""

from datetime import datetime
import json
import re

from . import dates
from .store import reply, TZ


def question(text):
    """Resolve questions about state before any verb can be parsed as an instruction."""
    check = re.fullmatch(
        r"(.*?)(?:是否|是不是|有没有|已经|已|到底|做|给我|被|标记为|标为|标记成|标成|标记|标)*"
        r"(完成|做完|写完|勾掉|勾选|搞定|删掉|删除|移除|删|恢复|改期|延期|推迟|改过|标记完成)"
        r"(?:了|过|好了)?(?:没(?:有)?|吗|嘛|了没有|了没|没有啊)(?:呢|啊|呀|了)?",
        text,
    )
    if check and not re.search("能不能|可不可以|可以|帮我|麻烦|提醒|同步|推送|早报|开场|收尾", text):
        scope = re.sub(
            "^(?:查一下|看看|查看|查询|你|我|把|将|上次|之前|刚才|刚刚|想知道|的|现在|请问)+", "", check[1]
        )
        if check[2] in ("删掉", "删除", "移除", "删", "恢复"):
            return dict(op="recall", edits=True, via=None, text=text, historyQuestion=True)
        return dict(op="detail", scope=scope or "它")
    return None


def intent(text):
    # A past-tense question must not leave a write waiting for “确认”.
    history_question = re.search(
        r"(?:删除|删掉|移除|恢复|改期|修改|改动|撤回|勾掉|勾选|推迟|调整)(?:了|过|过了).{0,10}?(?:什么|啥|哪些|几项|几个|哪条|哪件)|"
        r"哪些.{0,12}?(?:被|你).{0,5}?(?:删|移除|推迟|修改|改期|恢复|勾掉)|"
        r"(?:你|我).{0,8}?哪些.{0,6}?(?:改成|改为|改到|移到|删掉).{0,8}?了",
        text,
    )
    if history_question:
        via = "wechat" if "微信" in text else "web" if re.search("网页|网站|电脑上", text) else None
        return dict(op="recall", via=via, edits=True, text=text, historyQuestion=True)
    if not (
        re.search(
            r"(?:说|聊|讲|问|办|做|改|处理|执行)(?:了|过|过了|到)(?:些什么|什么|啥|哪些|哪儿|哪里|哪一步)|"
            r"对话历史|聊天历史|聊到哪|对话记录|聊天记录|操作记录|刚才说的|刚才问的|上次说的是什么",
            text,
        )
        and re.search(
            r"微信|网页|网站|电脑上|我们|之前.*你|我.*你|你|上次|上回|刚刚|刚才|说过|问过|聊|对话|操作记录",
            text,
        )
    ):
        return None
    if re.search(r"完成了什么(?:任务|作业)|做完了什么|专注|查.*导入记录", text):
        return None
    via = "wechat" if "微信" in text else "web" if re.search("网页|网站|电脑上", text) else None
    edits = bool(re.search(r"改了|修改过|办了|帮我做|做了哪|操作记录|执行了|处理过", text))
    return dict(op="recall", via=via, edits=edits, text=text)


def summary(turn, plan):
    rows = turn.db.execute(
        "SELECT created,payload FROM butler_messages WHERE user_id=? ORDER BY id DESC LIMIT 160", (turn.uid,)
    ).fetchall()
    via = plan["via"]
    label = {"web": "网页", "wechat": "微信", None: "两端"}[via]
    window = dates.window(plan["text"], turn.now)
    history = []
    previous = None
    for row in reversed(rows):
        msg = json.loads(row["payload"])
        if msg["channel"] == "system" or via and msg["channel"] != via:
            continue
        if msg["role"] == "user":
            previous = msg
            continue
        query, previous = previous, None
        if not query or msg["text"].startswith("从保留的对话里") or "内容不记录" in query["text"]:
            continue
        if plan["edits"] and not msg.get("changed"):
            continue
        at = datetime.fromtimestamp(row["created"], TZ)
        day = at.date().isoformat()
        if (
            "start" in window
            and not window["start"] <= day <= window["stop"]
            or "days" in window
            and day not in window["days"]
        ):
            continue
        source = "微信" if msg["channel"] == "wechat" else "网页"
        question = query["text"].replace("\n", " ")
        if len(question) > 60:
            question = question[:60] + "…"
        result = msg["text"].replace("\n", " ")
        if len(result) > 80:
            result = result[:80] + "…"
        history.append(f"{at:%m-%d %H:%M}　{source}　{question}\n{result}")
    kind = "改动" if plan["edits"] else "对话"
    if plan.get("historyQuestion"):
        kind = "管家改动（含其他操作）"
    scope = label + window.get("label", "")
    if not history:
        return reply(f"从保留的对话里，没有查到{scope}的相关{kind}。")
    return reply(f"从保留的对话里，找到了{scope}最近 {min(5, len(history))} 次{kind}。", details=history[-5:])
