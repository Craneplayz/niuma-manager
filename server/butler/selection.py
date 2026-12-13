"""Resolve course aliases, named tasks and references against one account only."""

from collections import Counter
from datetime import datetime
import re

import submission_runtime as submissions
import weekly_review
from . import dates, task_queries
from .dates import norm, number, NUMBER
from .store import digest, item, reply, TZ

PAGE = 8
QUOTED = r'[《「“"【](.+?)[》」”"】]'
ORDINAL = rf"第\s*({NUMBER})(?:个|项|条|份|件|本|张|(?=$|[，。!?！？]))"
GROUP = r"它们|这些|这几[件个条项份]|这批|这[两三四五六七八九十\d]+[项个条份]|刚才(?:的)?(?:那几|列出)|上面(?:的)?|以上|那几[项件个条份]|前面那"
SINGLE = r"它|[这那](?:件事|[项份条]|个(?!月|星期|礼拜|周))|刚才的|上一[项个条份]"
REFINE = r"^(?:那|请|帮我|我想)?(?:只看|只要|只列|只留|只显示|只查|其中|这里面|在这些|缩小到)"
ALL = r"全部|所有|统统|每一|都|全[部给改删做勾选]|批量"
ACTIONS = {
    "complete": "标为完成",
    "reopen": "重新打开",
    "trash": "移入回收站",
    "restore": "恢复",
    "deadline": "改期",
    "watch_task": "设置提醒",
    "nudge": "再提醒",
    "edit": "修改",
    "focus": "开始专注",
    "decompose": "拆解",
    "plan": "安排学习",
    "detail": "查看详情",
    "submission": "查提交状态",
    "step": "更新步骤",
    "feedback": "登记用时",
    "notice": "处理通知",
    "link_focus": "关联专注",
    "block": "调整学习时段",
    "booking": "预约或调整学习时间",
}
FILLER = re.compile(
    r"还没写完|没写完|没做的|还有啥|有啥|忙点啥|数量|课业|着急|紧迫|得交|得做|搞完|瞧瞧|瞅瞅|查下|看下|交的|还有啥|还没做完|有啥|做啥|啥|多久|哪些是|没做完|未做完|没完成|尚未完成|还有哪些|快到期|快截止|以及|且|接下来|目前|近期|最近|未来|待处理|临近|即将|快要|过期|逾期|超期|到期|截止(?:日期|时间|日)?|过去|"
    r"还没开始|还没搞定|没搞定|还没完成|还有哪几件|哪几|几门课|几项|几件|日程|我的课|门课|优先做什么|应该|没有做完|没提交|没删除|不是|没有完成|"
    r"只有日期|还有|日期|时间|期限|具体|没(?:有)?(?:写|填|设)?|补上|无|尚未|还没|已经|要交|手头|"
    r"已完成|未完成|已读|未读|已做完|正在做|进行中|没开始|未开始|高优先级|低优先级|重要|紧急|"
    r"所有|全部|全都|统统|批量|一起|一并|在站内|站内|回收站|垃圾箱|通知|事项|待办|清单|列表|"
    r"这门课|那门课|课程|科目|这一门|那个|一下子|请问|你能|能不能|麻烦|帮我|帮忙|给我|请|"
    r"我想|我要|打开|显示|看看|查查|查询|找出|列出|看看|哪些|多少|有几个|什么时候|什么|几点|哪天|"
    r"总结|统计|汇总|按课程|按科目|安排|计划|详情|详细|状况|情况|内容|原文|来源|证据|依据|从哪来|根据什么|状态|进度|"
    r"包含|包括|含|还需要做|快|完成|标为|标记|勾选|一下|顺便|只看|只留|只显示|只要|只查|其中|放到|选中|那个|刚才|"
    r"任务|作业|ddl|通知|条目|以及|还有|里面|(?:第)?[个项条件份]|是|这|那|的|里|给|把|将|我|"
    r"都|全|也|只|先|在|了|吧|呀|吗|呢|啊|下|看|查|请|有|还|要|交|需|从|到|着|和|与|或|及|[\W_]+"
)
SOURCE_LABELS = {
    "教学网": r"教学网|teaching|blackboard",
    "邮箱": r"邮[箱件]|mail",
    "邮件": r"邮[箱件]|mail",
    "公开活动": r"讲座|学院|公开活动",
    "微信": r"微信|wechat",
    "手动": r"手动|管家|文本导入|一句话|manual",
}


def title_key(text):
    # “第六次” denotes the assignment itself, not a position in the results.
    return re.sub(
        rf"第({NUMBER})(?=次|章|节|讲|轮|周|版|组|题|课|单元|部分)",
        lambda m: "第" + str(number(m[1])),
        norm(text),
    )


def aliases(course):
    label = norm(course)
    # Keep all matching sections for "数算", but require an explicit "数算 A" to
    # narrow further. A lone class letter must not match every English title.
    base = re.sub(r"\([^()]*\)", "", label)
    section = re.fullmatch(r"(.{2,}?)(?:\s+[a-zA-Z]|\s*[a-zA-Z一二三四五六七八九\d]+班)", str(course).strip())
    variants = {label, base, *(term for term in re.findall(r"\(([^()]+)\)", label) if len(term) > 1)}
    if section:
        variants.add(norm(section[1]))
    return {v for v in variants if v}


def course_aliases(tasks):
    return {t["course"]: aliases(t["course"]) for t in tasks if t.get("course")}


def mentioned(text, labels):
    rest = text
    found = []
    for k in sorted(set(labels), key=lambda p: (-len(p), p)):
        if k and k in rest:
            found.append(k)
            rest = rest.replace(k, " ")
    return found, rest


def study_subject(turn, query):
    """Remove only understood query words. Never turn an unknown name into a global sum."""
    courses = course_aliases(turn.tasks)
    quoted = re.findall(QUOTED, query)
    if len(quoted) > 1:
        return None, query
    masked = re.sub(QUOTED, "", query)
    names = {
        title_key(t["title"])
        for t in turn.tasks
        if not t.get("recycleBin") and t.get("content_type") != "notice"
    }
    title = title_key(quoted[0]) if quoted else ""
    if not quoted:
        named, masked = mentioned(
            title_key(masked),
            [
                n
                for n in names
                if len(n) >= 2
                and n
                not in (
                    "专注",
                    "任务",
                    "作业",
                    "学习",
                    "回顾",
                    "复习",
                    "总结",
                    "计时",
                    "学习安排",
                    "学习计划",
                    "学习时间",
                    "学习时段",
                    "复习安排",
                    "复习计划",
                )
            ],
        )
        if len(named) > 1:
            return None, query
        title = named[0] if named else ""
    labels, masked = mentioned(masked, [v for names in courses.values() for v in names])
    if title and title not in names:
        return None, query
    choices = sorted(c for c, keys in courses.items() if keys.intersection(labels))
    return dict(courses=choices, title=title), masked


def choose_refs(turn, raw, ids=None):
    refs = turn.context.get("refs", []) if ids is None else ids
    table = {t["id"]: t for t in turn.tasks}
    selected = [table.get(key) for key in refs]
    if not selected or any(
        t is None
        or digest([t["title"][:250], (t.get("course") or "")[:80]])
        != turn.context.get("labels", {}).get(t["id"])
        for t in selected
    ):
        return []
    ordinal = re.findall(ORDINAL, raw)
    if ordinal:
        pos = [number(n) - 1 for n in ordinal]
        if any(i < 0 or i >= len(selected) for i in pos):
            return []
        return [selected[i] for i in dict.fromkeys(pos)]
    if "最后一" in raw:
        return selected[-1:]
    return selected


def sorted_rows(rows):
    return sorted(
        rows,
        key=lambda t: (
            dates.moment(t, end=True) or datetime.max.replace(tzinfo=TZ),
            norm(t.get("course")),
            norm(t["title"]),
            t["id"],
        ),
    )


def _without_actions(raw):
    return re.sub(
        r"要交了吗|提交(?:过|了|成功|状态|记录)?|交(?:了|过|没|上去|上了)|交上|在教学网|真的|成功|是否|"
        r"openjudge|oj平台|学习通|雨课堂|外站|gradescope|慕课|github|超星|评测|查一下",
        "",
        raw,
    )


def named_group(turn, plan, text, titles, rows):
    """Apply a course qualifier to its noun, e.g. 物理实验报告和英语作文.

    The caller has already masked quoted titles. Never give a partial batch
    permission to run merely because the other selector failed to resolve.
    """
    if plan["op"] not in ("complete", "trash", "restore", "reopen", "deadline"):
        return None
    parts = re.split(r"[,、]|以及|和|与", text)
    if len(parts) < 2 or len(parts) > 20 or re.search("除|跳过|保留|别动|不含", text):
        return None
    known = {
        title_key(t["title"])
        for t in rows
        if len(norm(t["title"])) >= 2 and norm(t["title"]) not in ("作业", "任务", "通知", "待办", "测试")
    }

    def named(piece):
        return re.search(QUOTED, piece) or any(title in title_key(piece) for title in known)

    if sum(bool(named(p)) for p in parts) < 2:
        return None
    problem = ([], {}, "有几项的名称或条件没对上。请分别写明课程和任务名，我会一起核对。")
    result = {}
    for part in parts:
        if not named(part):
            return problem
        branch = re.sub(QUOTED, lambda m: "《" + titles[int(m[1]) - 1] + "》", part)
        current, meta, issue = select(
            turn, dict(plan, scope=branch), subset=[t["id"] for t in rows], group=False
        )
        if issue or len(current) != 1 or not meta.get("exact"):
            return problem
        result[current[0]["id"]] = current[0]
    if len(result) != len(parts):
        return problem
    return list(result.values()), dict(exact=True, restricted=True, broad=True), ""


def time_reference(task, when):
    if not when:
        return task
    day, instant = weekly_review._completion(task.get(when))
    if not day:
        return {"due": None}
    due = dict(date=day.isoformat(), precision="datetime" if instant else "date")
    if instant:
        due["time"] = instant.strftime("%H:%M")
    return dict(due=due)


def follow_up(turn, text):
    """Only a bare filter/proper name inherits the last list. A new question stands alone."""
    refine = turn.context.get("filter")
    if not refine:
        return None
    bare = re.sub(
        r"^(?:那|就|其中|我要)|(?:的那一份|的那个|的那份|的那项|那份|那个|那项|的呢|的|呢)$", "", text
    )
    if not bare:
        return None
    courses = course_aliases(turn.tasks)
    if (
        any(bare in keys for keys in courses.values())
        or re.fullmatch(r"未开始|进行中|没开始|过期|逾期|高优先级|低优先级", bare)
        or text.endswith(("的", "的呢"))
        and re.fullmatch(dates.DAY, bare)
    ):
        return "只看" + bare
    return None


def reading_scope(text):
    """Interpret conversational qualifiers after the title has been removed."""
    text = re.sub(
        "救命[,，]?|^等下,|手里|单独(?:拎|拿|找)出来|按时间(?:先后)?顺序|捋[下一]下?|从最早往后列|按截止时间排序|列下|往后列",
        "",
        text,
    )
    text = re.sub("欠着没补|还没补上|欠的(?:任务|作业)|(?:已经|已)?超期", "过期", text)
    text = re.sub("进行到一半|做到一半|做到半截|做了一半", "进行中", text)
    text = re.sub(
        "(?:我)?(?:是)?哪几门(?:课)?都?(?=没交)|需要提交|要提交|没交|提交的|又(?=没)|就到期|到点", "", text
    )
    text = re.sub(
        "最先(?:动|做)(?:哪一?项|哪个)好?|最先做什么|逾期最久|过期最久",
        lambda m: "过期最早" if "期" in m[0] else "最早",
        text,
    )
    text = re.sub("还没动过", "未开始", text)
    text = re.sub(r"((?:下下|上上|本|这|下|上)个?(?:月|周|星期|礼拜))内", r"\1", text)
    text = re.sub("延期公告|更新公告|取消公告", lambda m: m[0][:2] + "通知", text)
    return text


def select(turn, plan, *, subset=None, group=True):
    """An unrecognized qualifier must never silently turn into 'all tasks'."""
    op = plan["op"]
    raw = norm(plan.get("scope", "")).replace("下周周", "下周").replace("本周周", "本周")
    text = raw
    rows = list(turn.tasks)
    if subset is not None:
        by_id = {t["id"]: t for t in rows}
        rows = [by_id[key] for key in subset if key in by_id]
    courses = course_aliases(rows)
    # Keep title text opaque until exclusion phrases have been resolved.
    titles = []

    def mask(m):
        titles.append(m[1])
        return f"《{len(titles)}》"

    text = re.sub(QUOTED, mask, text)
    if group:
        result = named_group(turn, plan, text, titles, rows)
        if result is not None:
            return result
    text = re.sub("除了?已(?:经)?(?:完成|做完)的?(?:任务|作业)?(?:以外|之外|外)?", "未完成", text)
    exclusions = []
    exclude_ids = set()
    for pattern in (
        r"(?<![删移排解清])除(?!外)(?:去|了)?(.{1,80}?)(?:以外|之外|外|[,，]|都|全|(?=把|将)|$)",
        r"([^,，。 ]{1,40}?)(?:除外|以外|之外)",
        r"(?:跳过|排除|不含|别动|不包括|留下|保留)([^,，。 ]{1,25})",
    ):
        match = re.search(pattern, text)
        if match:
            name = match[1].removesuffix("这门课").removesuffix("的")
            for term in re.split("、|和|以及", name):
                exact = re.fullmatch(QUOTED, term)
                excluded = [c for c, keys in courses.items() if term in keys] if not exact else []
                ids = {
                    t["id"]
                    for t in rows
                    if title_key(t["title"]) == title_key(titles[int(exact[1]) - 1] if exact else term)
                }
                if not excluded and not ids:
                    return [], {}, "我没找到要排除的课程或任务，请用完整名称。"
                exclusions.extend(excluded)
                exclude_ids.update(ids)
            text = text.replace(match[0], " ")
            break
    quoted = [titles[int(i) - 1] for i in re.findall(QUOTED, text)]
    text = re.sub(QUOTED, " ", text)
    if op == "submission":
        text = _without_actions(text)
    # Mask task titles before date / list position parsing. “第六次作业” is not item six.
    text = title_key(text)
    named, rest = mentioned(
        text,
        [
            title_key(t["title"])
            for t in rows
            if len(norm(t["title"])) >= 2
            and norm(t["title"]) not in ("作业", "待办", "任务", "通知", "复习", "完成", "测试")
        ],
    )
    if quoted:
        terms = [title_key(t) for t in quoted]
    else:
        terms = named
        text = rest
    if terms:
        text = re.sub("这份|那份|这一份|那一份|这个|那个", "", text)
    options = {}
    if op in ("list", "list_all"):
        text, options = task_queries.modifiers(text, previous=not terms and turn.context.get("filter"))
        if options.get("invalid"):
            return (
                [],
                {},
                "请核对筛选条件。我可以按截止时间、优先级或预计用时排序，也能按日期、课程、状态和来源统计。",
            )
    if op in ("list", "list_all", "detail", "submission"):
        text = reading_scope(text)
    elif re.search(
        r"(?:逾期|过期|超期)的?(?:和|或|、|以及)(?:未开始|进行中|未完成|已完成)|(?:未开始|进行中|未完成|已完成)的?(?:和|或|、|以及)(?:逾期|过期)",
        text,
    ):
        return [], {}, "是同时符合两个条件的任务，还是符合任意一个就算？请分开告诉我，我先不改。"
    requested = None
    if op in ("complete", "trash", "restore", "reopen", "deadline"):
        text = re.sub("欠的(?:任务|作业)", "过期任务", text)
        qty = re.search(rf"({NUMBER})(?:样|件|项|个|份)(?=都|全部|全都)", text)
        if qty:
            requested = number(qty[1])
            text = text[: qty.start()] + text[qty.end() :]
    text = re.sub("还没做完|没做完|没写完|还没有做完|没有完成", "未完成", text)
    text = re.sub("没按时完成|未按时完成", "过期", text)
    text = re.sub("还没填日期|没填日期", "无日期", text)
    text = re.sub("已经开始做了|已经开始做的|在做的", "进行中", text)
    text = re.sub("没有开始|没开始", "未开始", text)
    text = re.sub(
        "已经做完的|(?<!没)(?<!未)(?<!有)(?:都)?做完的|(?<!未)(?<!没)(?<!已)(?<!有)完成的", "已完成的", text
    )
    text = re.sub("已经过期|已过期|已逾期|过了(?:ddl|截止)|超时|迟交", "过期", text)
    text = re.sub("没读", "未读", text)
    if op in ("list", "list_all", "detail", "submission"):
        text = re.sub(
            r"^(?:用(?=.+举例))|举例|瞅一眼|瞧一眼|看一眼|查一查|哪个|几号|从哪(?:儿|里)?(?:导入|来)?的?|(?:找|查|列)出来|找一找|找找|看一看|(?:帮我)?拉个清单|拿给我|从哪来的|从何而来|都有哪些|还有哪些|各有|交些|还没交|没交的|没写完的|做完了什么",
            "",
            text,
        )
        text = re.sub(r"最(?=重要|紧急)|哪些是|需要做些", "", text)
    sources = [s for s in SOURCE_LABELS if s in text]
    for s in sources:
        text = re.sub(re.escape(s) + "(?:里|上)?(?:导入|同步|传|收|发)?来的?", " ", text).replace(s, " ")
    course_mentions, text = mentioned(text, [v for variants in courses.values() for v in variants])
    if course_mentions:
        text = re.sub(r"(?<= )课(?=还|的|有|要|$)", "", text)
    if plan.get("course"):
        course_mentions.append(norm(plan["course"]))
    include = [c for c, keys in courses.items() if set(course_mentions) & keys]
    if course_mentions and not include:
        return [], {}, "没在这个账号找到那门课。请核对课程名。"
    if len(set(course_mentions)) > 1 and not re.search("和|或|、|及|与", raw):
        return [], {}, "我看到了多个课程名，想处理哪门课？"
    if not terms and turn.context.get("refs"):
        text = re.sub("([这那])一(?=个|项|份|条)", r"\1", text)
    ref = bool(
        re.search(ORDINAL + "|" + GROUP + "|" + SINGLE + "|最后一[项个条份]", text)
        or re.search(REFINE, text)
        and turn.context.get("refs")
        and subset is None
    )
    if ref:
        refined = (
            turn.context.get("filter")
            if re.search(REFINE, text) and subset is None and not re.search(ORDINAL, text)
            else None
        )
        if refined:
            if refined["version"] != turn.snapshot["version"]:
                return [], {}, "上次查询的清单已有变化，请重新查询。"
            by_id = {t["id"]: t for t in rows}
            rows = [by_id[key] for key in refined["ids"] if key in by_id]
        else:
            rows = choose_refs(turn, text, subset)
        if not rows:
            return [], {}, "刚才的清单没有这一项，或名称已变化。请说一下任务名。"
    elif subset is None:
        rows = sorted_rows(rows)
    if terms:
        # Prefer a full title when a second title happens to contain it.
        # A partial match is still available when nothing equals the term.
        labels = {title_key(t["title"]) for t in rows}
        rows = [
            t
            for t in rows
            if any(
                term == title_key(t["title"]) or (term not in labels and term in title_key(t["title"]))
                for term in terms
            )
        ]
        if not all(any(term in title_key(t["title"]) for t in rows) for term in terms):
            return [], {}, "有任务名没有匹配上，能再说一下完整名称吗？"
    text = dates.expand_ranges(text)
    when = plan.get("when")
    text, clock = dates.time_filter(text, turn.now, history=bool(when))
    include_late = bool(re.search(r"(?:包括|包含|含|算上|加上)(?:已(?:经)?)?(?:过期|逾期)(?:的)?", text))
    if include_late:
        text = re.sub(r"(?:包括|包含|含|算上|加上)(?:已(?:经)?)?(?:过期|逾期)(?:的)?", "", text)
    win = dates.window(text, turn.now)
    if include_late and win.get("start") and win["label"].startswith("今天至"):
        win.update(start="0001-01-01", label=win["label"][3:] + "之前，含过期任务，")
    if win.get("kind") in ("date_only", "overdue"):
        other = dates.window(
            re.sub(
                "只(?:有|写了?)日期|没(?:有)?(?:写|填|设)?(?:具体时间|几点)|逾期|过期|超期|超时|迟交|过了截止|已经截止|已截止|overdue",
                "",
                text,
            ),
            turn.now,
        )
        if other:
            rows = [t for t in rows if dates.in_window(t, other, turn.now)]
            win["label"] = other.get("label", "") + win["label"]
    if clock:
        win["label"] = win.get("label", "") + clock["label"]
    notice = bool(re.search(r"通知|已读|未读", text)) or op == "notice" or plan.get("noticeOnly", False)
    in_trash = op == "restore" or bool(re.search("回收站|垃圾箱", text))
    if op in ("list", "list_all"):
        text = re.sub(
            r"未完成的?(?:和|或|、|以及)?已完成|已完成的?(?:和|或|、|以及)?未完成", "含已完成", text
        )
    completed = bool(re.search(r"(?<!未)(?:已完成|已做完|已读|做完了的|完成了的)", text)) or op == "reopen"
    active_only = not completed and op not in (
        "submission",
        "detail",
        "restore",
        "trash",
        "edit",
        "deadline",
        "feedback",
        "list_all",
    )
    if ref or terms:
        active_only = (
            op in ("complete", "focus", "plan", "decompose", "step") or op == "list" and not completed
        )
    if in_trash:
        rows = [t for t in rows if t.get("recycleBin")]
    else:
        rows = [t for t in rows if not t.get("recycleBin") and t.get("status") != "cancelled"]
    if notice:
        rows = [t for t in rows if t.get("content_type") == "notice"]
        for word, kind in [("延期", "postpone"), ("取消", "cancel"), ("更新", "update")]:
            if word in text:
                text = text.replace(word, "")
                rows = [
                    t
                    for t in rows
                    if word in t["title"]
                    or any(
                        h.get("noticeType") == kind
                        for h in t.get("recognitionHistory") or []
                        if isinstance(h, dict)
                    )
                ]
    elif (
        not ref
        and not terms
        and op not in ("list_all", "restore", "detail")
        or op in ("plan", "focus", "decompose", "step", "submission")
    ):
        rows = [t for t in rows if t.get("content_type") != "notice"]
    if completed and not re.search("含已完成|包括已完成", text):
        rows = [t for t in rows if t.get("status") == "completed"]
    elif active_only or re.search("未完成|没做完|未读|待办", text):
        rows = [t for t in rows if t.get("status") != "completed"]
    status_filter = re.findall(r"未开始|没开始|还没动|没动过|进行中|正在做", text)
    if status_filter:
        allowed = {"in_progress" if s in ("进行中", "正在做") else "not_started" for s in status_filter}
        rows = [t for t in rows if t.get("status") in allowed]
    if win.keys() - {"label"}:
        rows = [t for t in rows if dates.in_window(time_reference(t, when), win, turn.now)]
    if when:
        win["label"] = win.get("label", "") + ("完成" if when == "completedAt" else "添加")
    if sources:
        rows = [t for t in rows if any(re.search(SOURCE_LABELS[s], norm(t.get("source"))) for s in sources)]
    if include:
        rows = [t for t in rows if t.get("course") in include]
    rows = [t for t in rows if t.get("course") not in exclusions and t["id"] not in exclude_ids]
    priority = re.search(r"(?:高|低|中等?)优先级|优先级(?:为|是|比较|较)?(?:高|低|中等?)|重要|紧急", text)
    if priority:
        level = "low" if "低" in priority[0] else "medium" if "中" in priority[0] else "high"
        rows = [t for t in rows if (t.get("priority") or "medium") == level]
        text = text.replace(priority[0], "")
    missing_time = False
    if clock and when and "after" in clock:
        # Keep the stored seconds for trailing windows. A day without a
        # timestamp cannot establish whether the task finished in that window.
        matches = []
        for task in rows:
            day, instant = weekly_review._completion(task.get(when))
            if instant and clock["after"] < instant <= clock["before"]:
                matches.append(task)
            elif day and not instant and clock["after"].date() <= day <= clock["before"].date():
                missing_time = True
        rows = matches
    elif clock:
        rows = [t for t in rows if dates.within_clock(time_reference(t, when), clock)]
    part = re.search(r"早上|上午|中午|下午|晚上|明晚|今晚", text)
    if part:
        lo, hi = {"早上": (5, 12), "上午": (0, 12), "中午": (11, 14), "下午": (12, 18)}.get(part[0], (18, 24))
        rows = [
            t
            for t in rows
            if (moment := dates.moment(time_reference(t, when)))
            and dates.deadline(time_reference(t, when)).get("time")
            and lo <= moment.hour < hi
        ]
    amount = re.search(rf"(?:最早的?|前|最后)({NUMBER})[项件个条份]", text)
    if re.search("优先做|按优先级|先做什么|最值得先做", text):
        priorities = {"high": 0, "medium": 1, "low": 2}
        rows.sort(
            key=lambda t: (
                priorities.get(t.get("priority"), 1),
                dates.moment(t, end=True) or datetime.max.replace(tzinfo=TZ),
            )
        )
        text = re.sub("优先做什么|优先做|按优先级(?:排序)?|先做什么|最值得先做", "", text)
    if amount:
        n = number(amount[1])
        if op not in ("list", "list_all"):
            rows = (rows[-n:] if "最后" in amount[0] else rows[:n]) if n else []
        text = text.replace(amount[0], "")
    elif "最晚" in text:
        moments = [dates.moment(t, end=True) for t in rows]
        latest = max((m for m in moments if m), default=None)
        rows = [t for t, m in zip(rows, moments) if m and m == latest]
        text = text.replace("最晚", "")
    elif re.search("最早|最先|最近的一个|最着急|最急", text):
        rows = rows[:1]
        text = re.sub("最早|最先|最近的一个|最着急|最急", "", text)
    text = re.sub(ORDINAL + "|" + GROUP + "|" + SINGLE + "|最后一[项个条份]|" + dates.DAY, " ", text)
    text = re.sub(
        r"(?:未来|过去|最近|近|接下来)"
        + NUMBER
        + r"(?:天|周|个?星期|个?礼拜)|(?:(?:上上|下下|上|下|本|这)个?)?(?:周|星期|礼拜)末?|上个?月|下个?月|本月|这个?月|无日期|未设置|早上|上午|中午|下午|晚上|还没动|没动过|已截止|之前|以前|之后|以后|前(?=得交|要交|得做|要做|有|还有|截止|需|的|$)|截至|需要|有没有|还有什么|干什么|做什么|准备|都得|该做|该交|得做|还要做",
        "",
        text,
    )
    if op in ("list", "list_all", "detail"):
        text = re.sub(
            "帮我列一下|列一下|列一列|列给我|列出来|给我列|一共|还差|还剩|没做完|还没做|没做|东西|要处理的|要处理|新加|添加的|哪几件|需要我做|我做作业|没搞定|做哪些|需要做|要做的|还没完成|还有几个|还有几|有几门课|我该做|做的|要忙|还没完成|有没有完成|要做什么|做什么|要做|要干|我的课|日程|要做完|啥时候|何时",
            "",
            text,
        )
    residue = FILLER.sub("", text)
    if residue:
        # Free keywords restrict (rather than enlarge) the result set.
        matched = [
            t
            for t in rows
            if residue in norm(t["title"])
            or residue in norm(t.get("course"))
            or op in ("list", "detail")
            and residue in norm(t.get("description"))
        ]
        if not matched and op not in ("list", "detail", "list_all"):
            return [], {}, f"没找到符合“{residue[:36]}”的任务。可以用《》写出任务名。"
        rows = matched
    if options:
        rows = task_queries.filter_rows(rows, options)
    if amount and op in ("list", "list_all"):
        rows = (rows[-n:] if "最后" in amount[0] else rows[:n]) if n else []
    if (
        len(terms) > 1
        and op not in ("list", "list_all", "detail")
        and any(not any(term in title_key(t["title"]) for t in rows) for term in terms)
    ):
        return [], {}, "有些任务不符合条件。请再核对一下名称、课程和进度。"
    if requested is not None and len(rows) != requested:
        return [], {}, f"你提到 {requested} 项，我找到 {len(rows)} 项。请先核对范围。"
    broad = bool(re.search(ALL + "|" + GROUP, raw) or len(terms) > 1 or amount)
    exact = bool(ref or quoted or named or residue and any(norm(t["title"]) == residue for t in rows))
    restrictive = bool(
        exact
        or include
        or exclusions
        or exclude_ids
        or win
        or priority
        or status_filter
        or notice
        or sources
        or in_trash
        or completed
        or broad
        or residue
        or subset is not None
    )
    return (
        rows,
        dict(
            broad=broad,
            exact=exact,
            restricted=restrictive,
            label=win.get("label", ""),
            notice=notice,
            completed=completed,
            sources=sources,
            course="、".join(include),
            filters=options,
            keyword=residue[:36],
            when=when,
            missingTime=missing_time,
        ),
        "",
    )


def describe_list(turn, plan, rows, meta, offset=0):
    count = len(rows)
    page = rows[offset : offset + PAGE]
    turn.remember(page)
    options = meta.get("filters", {})
    summary, extra = task_queries.describe(rows, options)
    if meta.get("missingTime"):
        extra.append("有些记录只有日期，无法确认是否在这段时间内，已排除。可以按天查询。")
    if count:
        turn.context["filter"] = dict(ids=[t["id"] for t in rows], version=turn.snapshot["version"])
    if count > offset + len(page):
        turn.context["more"] = dict(
            ids=[t["id"] for t in rows],
            version=turn.snapshot["version"],
            offset=offset + PAGE,
            total=count,
            meta=meta,
        )
    else:
        turn.context.pop("more", None)
    name = "通知" if meta.get("notice") else "任务"
    label = meta.get("course", "") + meta.get("label", "")
    if not count:
        if meta.get("keyword"):
            keyword = meta["keyword"]
            simple = re.fullmatch(
                r"(?:查(?:查|看|询)?|找找|找出|看看|搜(?:索)?|列出)?(?:有没?有)?"
                + re.escape(keyword)
                + r"(?:课|的)?(?:作业|任务|事项|待办|通知)(?:吗|呢)?",
                dates.norm(plan.get("scope", "")),
            )
            return reply(
                f"没查到与“{keyword}”相关的{name}。"
                if simple
                else f"我把“{keyword}”当成关键词，没找到匹配项。是要查某项任务，还是换个条件？",
                "answer" if simple else "ask",
                suggestions=["查看全部任务", "今天要做什么"],
            )
        if summary:
            return reply(summary, details=extra)
        if meta.get("when"):
            return reply(
                f"没有查到{label}的{name}。",
                details=extra,
                links=[dict(target="tasks", label="查看全部任务")],
            )
        return reply(
            f"{label}没有符合条件的{name}。",
            links=[dict(target="tasks", label="查看全部任务")],
            details=extra,
        )
    text = f"{label}了 {count} 项{name}。" if meta.get("when") else f"{label}共 {count} 条{name}。"
    agenda = meta.get("agenda", {})
    if agenda:
        text = agenda["lead"]
    elif summary:
        text = summary
    if count > len(page):
        text += f"这里是第 {offset // PAGE + 1} 页，共 {(count + PAGE - 1) // PAGE} 页。"
    details = extra
    if not options.get("group") and (
        re.search("按课|汇总|统计|总结|分布|各科|几门", turn.text) or count > PAGE
    ):
        counts = Counter(t.get("course") or "未分课程" for t in rows)
        details.append("、".join(f"{c} {n} 项" for c, n in counts.most_common(8)))
    if re.search("没交|未交|没有提交|未提交", turn.text):
        details.append("按站内未完成状态筛选，外站是否已交需单独查看。")
    suggestions = ["下一页"] if "more" in turn.context else []
    if any(dates.overdue(t, turn.now) and t.get("status") != "completed" for t in page):
        suggestions.append("看看哪些已经过期")
    cards = []
    for task in page:
        card = item(task)
        note = agenda.get("notes", {}).get(task["id"]) or task_queries.annotation(task, options)
        if note:
            card["annotation"] = note
        cards.append(card)
    return reply(text, items=cards, details=details, suggestions=suggestions, links=agenda.get("links"))


def submission(turn, task):
    local = "已勾选" if task.get("status") == "completed" else "还未勾选"
    lead = f"《{task['title']}》在站内{local}。"
    if re.search(
        "雨课堂|慕课|学习通|超星|钉钉|飞书|学堂在线|评测|openjudge|gradescope|autolab|github|canvas|moodle|外站|第三方|外部平台",
        norm(turn.text),
    ):
        return reply(lead + "我查不到这个外站的提交记录。", items=[item(task)])
    observations = {}
    for history in task.get("recognitionHistory") or []:
        if not isinstance(history, dict) or not history.get("storageId"):
            continue
        stored = turn.db.execute(
            "SELECT request_id FROM recognition_candidates WHERE id=? AND user_id=?",
            (history["storageId"], turn.uid),
        ).fetchone()
        control = stored and submissions.control_for_request(turn.db, turn.uid, stored[0])
        if not control:
            continue
        snap = control["snapshot"]
        row = submissions.find(turn.db, turn.uid, snap["source_account_id"], snap["input_id"])
        if not row:
            continue
        try:
            detail, _ = submissions.refresh(turn.db, row)
        except submissions.ActionLimitError:
            continue
        obs = detail["observation"]
        if any(
            a["action_id"] == submissions.identity("task", task["id"])
            and a["relation"] == "assignment_submission"
            and a["decision"] != "deleted"
            for a in obs["actions"]
        ):
            observations[row["record_id"]] = obs
    if len(observations) != 1:
        return reply(lead + "没有能唯一对应的教学网提交记录。", items=[item(task)])
    obs = next(iter(observations.values()))
    snap = obs["snapshot"]
    if obs["review_pending"]:
        answer = "教学网状态有变化，仍待核对。"
    elif snap["state"] == "submitted" and snap["basis"] == "review_submission_history_title":
        answer = "采集时教学网作业页显示已提交。"
    else:
        answer = "采集时无法确认是否已提交。"
    return reply(lead + answer, items=[item(task)], details=["教学网最近采集于 " + snap["observed_at"]])
