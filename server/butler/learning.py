"""Read actual study time from the same ledger as the weekly review."""

from collections import Counter
from datetime import date, datetime, time, timedelta
import re

import focus_history
import weekly_review

from . import dates, selection
from .store import TZ, item, reply

WEEK = r"(?:(?:上上|上|本|这|下|下下)个?)?(?:周|星期|礼拜)(?:末)?"
MONTH = r"上个?月|本月|这个?月|下个?月"
LAST = rf"(?:最近|近|过去|这)({dates.NUMBER})(天|周|个?星期|个?礼拜)"
RANGE = rf"{LAST}|{dates.DAY}|{MONTH}|{WEEK}|最近|近期"
AMOUNT = r"多久|多长(?:时间)?|多少(?:个?小时|分钟|天|轮|时间|次)?|几(?:个?小时|分钟|轮|次)|最[多长]|总共|累计|统计|时长|记录|汇总"
REVIEW = r"学习回顾|学习报告|学习总结|学习统计|复盘|周报|回顾|周总结"
STUDY = r"专注|番茄钟|用时|实际用时|计时|耗时|花了|用了|花的时间|补记了|学习了|学了"
EXCLUDE = (
    r"提醒我|告诉我一声|通知我|每当|当我|以后|关闭|开启|暂停|继续|结束|停止|开始|启动|开个|还剩|还要|本轮|这一轮|这轮|"
    r"定时|计时器|下一轮|计时状态|设置|默认|偏好|记住|预计|估计|预估|估时|多久截止|作业提醒|打开|带我去|每日|每天|每晚|"
    r"晚间回顾|睡前回顾|同步|提醒规则|计划表|安排|课程表|课表|有空|空档|空闲|可用|删|修改|改成|改到|添加|新建|记个|导入|识别"
)


def request(turn, text):
    if re.search(EXCLUDE, text) or re.search("预计|要多少|还需|应该|打算|准备|想要|下次|能否|能不能", text):
        return None
    text = re.sub(r"(?<=周)一共|(?<=星期)一共|(?<=礼拜)一共", "总共", text)
    previous = turn.displayed("review")
    if previous and re.fullmatch(
        r"(?:那|改成|再|分别)?按(?:课程|天|日期|科目)(?:列出(?:来)?|统计|总结|分组|拆开|看|呢)?", text
    ):
        return dict(op="review", query=text, inherit=previous["subject"], window=previous["window"])
    if previous:
        bare = re.sub("^(?:那|换成|只看)|(?:的呢|呢|的)$", "", text)
        if bare and re.fullmatch(RANGE, bare) and bare != "周":
            return dict(op="review", query=bare, inherit=previous["subject"])
        if bare and any(bare in variants for variants in selection.course_aliases(turn.tasks).values()):
            return dict(op="review", query=bare, window=previous["window"])
    if re.search(REVIEW, text) and re.search(r"学|周|昨天|今天|月|星期|礼拜|复盘|几天|完成|专注", text):
        return dict(op="review", query=text)
    if (
        re.search(STUDY, text)
        and re.search(AMOUNT, text)
        and not re.search(
            r"用时.+(?:内|以上|以下)|能学多久|可以学多久|要学多久|学习时间|需要多久|(?:补记|实际).+"
            + dates.SPAN,
            text,
        )
    ):
        # “查看专注计时” is the live clock. “昨天专注了多久” is time already spent.
        if re.search(r"时长", text) and not re.search(r"统计|多久|多少|记录|累计|汇总|" + RANGE, text):
            return None
        return dict(op="review", query=text)
    return None


def window(text, now):
    match = re.search(LAST, text)
    if match:
        n = dates.number(match[1]) * (1 if match[2] == "天" else 7)
        if not 1 <= n <= 366:
            return {}
        start = now.date() - timedelta(days=n - 1)
        return dict(start=start.isoformat(), stop=now.date().isoformat(), label=f"近 {n} 天")
    if not re.search(RANGE, text) and "累计" in text:
        return dict(start="1970-01-01", stop=now.date().isoformat(), label="全部记录")
    if re.search(r"最近|近期", text):
        return window("过去七天", now)
    return dates.window(text if re.search(RANGE, text) else "本周", now)


def subject(turn, query):
    """Remove only understood query words. Never turn an unknown name into a global sum."""
    courses = selection.course_aliases(turn.tasks)
    quoted = re.findall(selection.QUOTED, query)
    if len(quoted) > 1:
        return None, query
    masked = re.sub(selection.QUOTED, "", query)
    names = {
        selection.title_key(t["title"])
        for t in turn.tasks
        if not t.get("recycleBin") and t.get("content_type") != "notice"
    }
    title = selection.title_key(quoted[0]) if quoted else ""
    if not quoted:
        named, masked = selection.mentioned(
            selection.title_key(masked),
            [
                n
                for n in names
                if len(n) >= 2 and n not in ("专注", "任务", "作业", "学习", "回顾", "复习", "总结", "计时")
            ],
        )
        if len(named) > 1:
            return None, query
        title = named[0] if named else ""
    labels, masked = selection.mentioned(masked, [v for names in courses.values() for v in names])
    remainder = re.sub(RANGE, "", masked)
    remainder = re.sub(
        r"按(?:课(?:程)?|科目|日期|天)(?:分别)?|哪(?:一)?门课(?:程)?|每门课|分组|列出(?:来)?|分布|分别|最多|最长|"
        r"帮我|让我|整理|看看|查看|看下|查查|查询|统计|总结|汇总|一下|一共|累计|累积|总共|"
        r"学习报告|学习回顾|学习时间|完成情况|回顾|复盘|专注|计时|番茄钟|记录|用时|耗时|补记|实际|学了|学习|"
        r"用掉|花费|花的时间|花在|用在|做了|写了|花了|用了|有几|多少|多久|时间|时长|分钟|小时|多长|几轮|几次|"
        r"作业|任务|课程|完成|[分秒轮次在我为上到至有了是的过个呢呀嘛吗几这那总着把和还都哪写做啊报\W_]",
        "",
        remainder,
    )
    if remainder or title and title not in names:
        return None, query
    choices = sorted(c for c, keys in courses.items() if keys.intersection(labels))
    return dict(courses=choices, title=title), masked


def duration(seconds):
    minutes, seconds = divmod(seconds, 60)
    parts = ([f"{minutes} 分钟"] if minutes else []) + ([f"{seconds} 秒"] if seconds else [])
    return " ".join(parts) or "0 分钟"


def daily(turn, start, end, ids, courses, done):
    """Seconds at midnight belong to a single calendar day, even for a resumed round."""
    counts = Counter(row["completedAt"][:10] for row in done)
    now_ms = int(turn.now.timestamp() * 1000)
    current = start
    while current < end:
        left = int(datetime.combine(current, time(), TZ).timestamp()) * 1000
        seconds = sum(
            seconds
            for row, seconds in focus_history.intervals(turn.db, turn.uid, left, left + 86400000, now_ms)
            if (row["task_id"] in ids if ids else not courses or row["course"] in courses)
        )
        yield f"{current.month}月{current.day}日 · {duration(seconds)} · 完成 {counts[current.isoformat()]} 项"
        current += timedelta(days=1)


def summary(turn, plan):
    query = plan["query"]
    turn.begin()
    if "inherit" in plan:
        filters, masked = plan["inherit"], query
    else:
        filters, masked = subject(turn, query)
    if filters is None:
        return reply(
            "我没有认准要统计的课程、任务或日期。请用清单里的名称，比如“本周《实验报告》专注了多久”。", "ask"
        )
    w = plan.get("window") or window(masked, turn.now)
    if (
        not w.get("start")
        or not w.get("stop")
        or w["start"] > w["stop"]
        or w["start"] > turn.now.date().isoformat()
    ):
        return reply("我只能统计已经发生的时间。请指定一天或一段连续的日期。", "ask")
    start = date.fromisoformat(w["start"])
    end = min(turn.now.date(), date.fromisoformat(w["stop"])) + timedelta(days=1)
    names = filters["courses"]
    ids = None
    target = "、".join(names)
    if filters["title"]:
        matches = [
            t
            for t in turn.tasks
            if selection.title_key(t["title"]) == filters["title"]
            and not t.get("recycleBin")
            and t.get("content_type") != "notice"
            and (not names or t.get("course") in names)
        ]
        if len(matches) != 1:
            turn.remember(matches[: selection.PAGE])
            return reply(
                "我没能唯一定位这项任务。请带上课程和任务名再问。",
                "ask",
                items=[item(t) for t in matches[: selection.PAGE]],
            )
        target += "《" + matches[0]["title"] + "》"
        ids = {matches[0]["id"]}
    rounds = set()
    result = weekly_review.period(
        turn.db,
        turn.uid,
        turn.snapshot,
        start,
        end,
        int(turn.now.timestamp() * 1000),
        course_names={c.strip() for c in names} if names and not ids else None,
        task_ids=ids,
        rounds=rounds,
    )
    totals = result["totals"]
    headline = w["label"] + (" · " + target + "，" if target else "")
    if totals["focusSeconds"]:
        headline += f"专注了 {duration(totals['focusSeconds'])}，共 {len(rounds)} 轮"
    else:
        headline += "没有专注记录"
    headline += f"，完成了 {totals['completed']} 项。"
    distribution = sorted(
        result["courses"], key=lambda c: (-c["focusSeconds"], -c["completed"], c["course"] or "")
    )
    if re.search("哪(?:一)?门课|最多|最长", query):
        ranked = [b for b in distribution if b["course"] and b["focusSeconds"]]
        if ranked:
            best = ranked[0]["focusSeconds"]
            headline = (
                "、".join(b["course"] for b in ranked if b["focusSeconds"] == best)
                + "的专注时间最长。"
                + headline
            )
        else:
            headline += "没有可比较的课程计时。"
    details = []
    if re.search("按天|按日期", query):
        if (end - start).days > 31:
            return reply("按天展开时，一次最多看 31 天。请选一个月或更短的时间。", "ask")
        details.extend(daily(turn, start, end, ids, names, result["completed"]))
    if totals["actualCount"]:
        details.append(
            f"另有 {totals['actualCount']} 项补记用时，共 {totals['actualMinutes']:g} 分钟，与计时分开统计。"
        )
    if totals["stillOverdue"]:
        details.append(f"这一时段到期的任务里，仍有 {totals['stillOverdue']} 项逾期未完成。")
    if not ids and (not names or len(distribution) > 1) and not re.search("按天|按日期", query):
        for row in distribution[:12]:
            details.append(
                f"{row['course'] or '未分课程'} · {duration(row['focusSeconds'])} · 完成 {row['completed']} 项"
            )
        if result["unlinkedFocusSeconds"]:
            details.append("未关联任务 · " + duration(result["unlinkedFocusSeconds"]))
    if result["focusCoverage"] == "partial" and not names and not ids:
        details.append("计时记录从 " + result["focusHistoryStart"][:10] + " 开始，只统计已记录的时间。")
    turn.show_list("review", dict(subject=filters, window=w))
    link_day = start if w["label"] != "全部记录" else turn.now.date()
    return reply(
        headline,
        details=details,
        links=[
            dict(
                target="review",
                label="查看当周学习回顾" if (end - start).days <= 7 else "查看对应周回顾",
                date=link_day.isoformat(),
            )
        ],
    )
