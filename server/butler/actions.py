"""Execute typed task operations. No raw model output is ever written to the workspace."""

from copy import deepcopy
from datetime import date, timedelta
import json
import re

import recognition
import submission_runtime
import task_bulk
import task_decomposition
import task_operations
import task_steps
from server import event_api, event_store

from . import dates, selection
from .store import digest, item, reply, token, version

STATUS = {"not_started": "未开始", "in_progress": "进行中", "completed": "已完成", "cancelled": "已取消"}
VALUES = {**STATUS, "low": "低", "medium": "中", "high": "高", "task": "任务", "notice": "通知"}
FIELDS = {
    "title": "标题",
    "description": "备注",
    "course": "课程",
    "priority": "优先级",
    "estimatedMinutes": "预计分钟",
    "content_type": "类型",
    "status": "进度",
    "due": "截止时间",
    "eventAt": "活动时间",
}
ONE = {
    "edit",
    "decompose",
    "step",
    "focus",
    "link_focus",
    "watch_task",
    "nudge",
    "detail",
    "submission",
    "feedback",
    "notice",
    "block",
    "booking",
}


def stamp(due):
    return " ".join(x for x in ((due or {}).get("date"), (due or {}).get("time")) if x) or "未设日期"


def receipt_date(due, year):
    """On the same year's receipt keep the before and after on one mobile line."""
    day = (due or {}).get("date")
    if day and day.startswith(f"{year}-"):
        parsed = date.fromisoformat(day)
        return stamp(dict(date=f"{parsed.month}月{parsed.day}日", time=due.get("time")))
    return stamp(due)


def label(plan):
    from .preferences import brief

    extras = []
    if "actual" in plan:
        extras.append("记录实际用时 " + brief(plan["actual"]))
    if "lead" in plan and plan["op"] in ("deadline", "edit"):
        extras.append("提前 " + brief(plan["lead"]) + "提醒")
    if "priority" in plan.get("patch", {}):
        extras.append(VALUES[plan["patch"]["priority"]] + "优先级")
    if "estimatedMinutes" in plan.get("patch", {}):
        extras.append(f"预计 {plan['patch']['estimatedMinutes']} 分钟")
    return "，".join([base_label(plan), *extras])


def base_label(plan):
    action = selection.ACTIONS.get(plan["op"], "处理")
    if plan["op"] == "deadline":
        if plan.get("shiftMinutes"):
            from .preferences import brief

            return ("推迟 " if plan["shiftMinutes"] > 0 else "提前 ") + brief(abs(plan["shiftMinutes"]))
        if plan.get("shift"):
            return ("推迟 " if plan["shift"] > 0 else "提前 ") + str(abs(plan["shift"])) + " 天"
        if plan.get("clear"):
            return "清空日期和时间"
        return "改到 " + (" ".join(filter(None, [plan.get("date"), plan.get("time")])) or "未设日期")
    if plan["op"] == "edit":
        key, value = plan["field"], plan["value"]
        return f"把{FIELDS[key]}改为“{VALUES.get(value, value) or '空'}”"
    if plan.get("isNotice") and plan["op"] in ("complete", "reopen"):
        return "标为已读" if plan["op"] == "complete" else "标为未读"
    if plan["op"] == "step":
        return f"把第 {plan['index']} 步标为" + ("完成" if plan["status"] == "completed" else "未完成")
    return action


def snapshot_inverse(before, after):
    old = {t["id"]: t for t in before}
    changes = []
    for task in after:
        prior = old.get(task["id"])
        if prior == task:
            continue
        if prior is None:
            changes.append(dict(id=task["id"], created=digest(task)))
        else:
            changed = {
                k
                for k in prior.keys() | task.keys()
                if prior.get(k) != task.get(k) or (k in prior) != (k in task)
            }
            changes.append(
                dict(
                    id=task["id"],
                    previous={k: prior[k] for k in changed if k in prior},
                    fields=sorted(changed),
                    expected=digest(task),
                )
            )
    return dict(kind="tasks", changes=changes) if changes else None


def undo(turn, inverse):
    turn.begin()
    if inverse.get("booking"):
        from . import study

        study.check_undo(turn, inverse)
    with task_operations.task_write(turn.db, turn.uid, turn.error, expected=turn.expected) as (
        saved,
        previous,
    ):
        rows = {t["id"]: t for t in saved["value"]}
        touched = []
        for change in inverse["changes"]:
            task = rows.get(change["id"])
            if not task or digest(task) != (change.get("created") or change.get("expected")):
                raise turn.error(409, "这次涉及的任务后来有改动，我保留了新内容，整批都没有撤回。")
            if "created" in change:
                task.update(task_bulk.trash_fields(task, turn.now.isoformat()))
            else:
                for key in change["fields"]:
                    task.pop(key, None)
                task.update(change["previous"])
            touched.append(task)
        submission_runtime.manual_task_write(turn.db, turn.uid, saved["value"], previous=previous)
        event_store.manual_write(turn.db, turn.uid, previous, saved["value"], turn.error)
    turn.remember(touched)
    text = (
        f"已撤回对《{touched[0]['title']}》的改动。"
        if len(touched) == 1
        else f"已撤回对 {len(touched)} 项内容的改动。"
    )
    if any("created" in change for change in inverse["changes"]):
        text = "已把刚新增的任务移到回收站，仍可恢复。"
    changed = ["tasks"] if touched else []
    if not touched:
        text = ""
    if "feedback" in inverse:
        from . import preferences

        preferences.restore_minutes(turn, inverse["feedback"])
        text += "用时记录已还原。"
        changed.append("feedback")
    keys = [inverse["rule"]] if inverse.get("rule") else inverse.get("rules", [])
    for key in keys:
        turn.db.execute("DELETE FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, key))
        turn.db.execute("DELETE FROM butler_outbox WHERE user_id=? AND purpose=?", (turn.uid, "rule:" + key))
    if keys:
        text += "关联提醒已取消。"
        changed.append("rules")
    return reply(text, "done", items=list(map(item, touched)), changed=changed)


def ask_clock(turn, plan, rows=()):
    target = (
        f"《{plan['title']}》"
        if plan["op"] == "create"
        else (f"《{rows[0]['title']}》" if len(rows) == 1 else f"这 {len(rows)} 项")
    )
    period = plan.get("period", "")
    when = " ".join(filter(None, (plan.get("date"), period)))
    hints = []
    if period:
        hints = (
            ["08:00", "10:00"]
            if period in ("早", "早上", "早晨", "上午")
            else (
                ["14:00", "17:00"]
                if period == "下午"
                else ["01:00", "05:00"]
                if period == "凌晨"
                else ["19:00", "21:00"]
            )
        )
        if not plan.get("lead", 0) % 1440 and plan.get("date"):
            hints.append("只留日期")
    return turn.ask(
        f"{target}在 {when} 几点截止？" + ("我会按这个时刻提前提醒。" if plan.get("lead") else ""),
        dict(op="supply_time", action=plan, version=turn.snapshot["version"]),
        items=[item(t) for t in rows],
        suggestions=hints + ["取消"],
    )


def create(turn, plan, confirmed=False):
    title = plan["title"].strip()
    if not title or len(title) > 240:
        return reply("任务叫什么？可以说“新建任务，明天交数算报告”。", "ask")
    due = task_bulk.due(plan.get("date"), plan.get("time"))
    if (plan.get("time") or "lead" in plan or plan.get("period")) and not plan.get("date"):
        return turn.ask(
            f"《{title}》是几号 {plan['time']}？"
            if plan.get("time")
            else f"《{title}》定在哪天{plan['period']}？"
            if plan.get("period")
            else f"《{title}》什么时候截止？这样才能提前提醒你。",
            dict(op="supply_date", action=plan, version=turn.snapshot["version"]),
            suggestions=("今天", "明天", "取消"),
        )
    if plan.get("period") or plan.get("lead", 0) % 1440 and not plan.get("time"):
        return ask_clock(turn, plan)
    same = [
        t
        for t in turn.tasks
        if task_bulk.active(t)
        and t.get("status") != "completed"
        and dates.norm(t["title"]) == dates.norm(title)
        and (dates.deadline(t) or None) == due
    ]
    if not confirmed and (same or plan.get("tentative") or due and due["date"] < turn.now.date().isoformat()):
        message = (
            "清单已经有同名同日期的任务，还要再添一条吗？"
            if same
            else f"要新增《{title}》（{stamp(due)}）吗？"
        )
        if "lead" in plan:
            from .preferences import brief

            message += "同时为新任务设截止前 " + brief(plan["lead"]) + "的提醒。"
        return turn.ask(
            message, dict(plan, version=turn.snapshot["version"]), items=[item(t) for t in same[:4]]
        )
    return save_new(turn, [plan])


def create_batch(turn, plan, confirmed=False):
    from .preferences import brief

    entries = plan["entries"]
    # Preview fields from frozen plans, never use temporary task IDs as targets.
    records = []
    seen = set()
    duplicates = set()
    for task in turn.tasks:
        if task_bulk.active(task) and task.get("status") != "completed":
            due = dates.deadline(task)
            duplicates.add((dates.norm(task["title"]), due.get("date"), due.get("time")))
    for index, entry in enumerate(entries, 1):
        title = entry["title"].strip()
        if not 1 <= len(title) <= 240:
            return reply(f"第 {index} 项的标题需要 1 到 240 个字。整批还没添加。", "ask")
        key = (dates.norm(title), entry.get("date"), entry.get("time"))
        if key in seen:
            return reply(
                f"《{title}》在清单里写了两次，日期也相同。请去掉重复项或写明不同时间，整批还没添加。", "ask"
            )
        seen.add(key)
        fields = [f"{index}. 《{title}》", stamp(task_bulk.due(*key[1:]))]
        if entry.get("course"):
            fields.append(entry["course"])
        if entry.get("estimatedMinutes"):
            fields.append(f"预计 {entry['estimatedMinutes']} 分钟")
        if entry["priority"] != "medium":
            fields.append(VALUES[entry["priority"]] + "优先级")
        if "lead" in entry:
            fields.append("提前 " + brief(entry["lead"]) + "提醒")
        if key in duplicates:
            fields.append("已有同名同时间任务")
        if key[1] and key[1] < turn.now.date().isoformat():
            fields.append("日期已过")
        records.append(" · ".join(fields))
    if not confirmed:
        return turn.ask(
            f"要一起添加这 {len(entries)} 项任务吗？",
            dict(plan, version=turn.snapshot["version"]),
            details=records,
        )
    return save_new(turn, entries)


def new_task(turn, plan):
    return dict(
        id=token(),
        title=plan["title"].strip(),
        due=task_bulk.due(plan.get("date"), plan.get("time")),
        description=plan.get("notes", ""),
        course=plan.get("course") or None,
        priority=plan.get("priority", "medium"),
        **({"estimatedMinutes": plan["estimatedMinutes"]} if "estimatedMinutes" in plan else {}),
        status="not_started",
        content_type="task",
        source="牛马管家",
        subtasks=[],
        plans=[],
        createdAt=turn.now.isoformat(),
    )


def save_new(turn, entries):
    from .events import bind_deadline

    tasks = [new_task(turn, entry) for entry in entries]
    turn.begin()
    with task_operations.task_write(turn.db, turn.uid, turn.error, expected=turn.expected) as (
        saved,
        previous,
    ):
        saved["value"].extend(tasks)
        submission_runtime.manual_task_write(turn.db, turn.uid, saved["value"], previous=previous)
        event_store.manual_write(turn.db, turn.uid, previous, saved["value"], turn.error)
    turn.inverse = snapshot_inverse([], tasks)
    note = ""
    changed = ["tasks"]
    keys = []
    for task, entry in zip(tasks, entries):
        if "lead" in entry:
            key, note = bind_deadline(turn, task, entry["lead"])
            if key:
                keys.append(key)
    if keys:
        turn.inverse["rules"] = keys
        changed.append("rules")
    turn.remember(tasks)
    if len(tasks) > 1:
        text = f"已记下 {len(tasks)} 项任务。"
        if keys:
            text += (
                f"已保存 {len(keys)} 条关联提醒。"
                if turn.prefs["custom"]
                else f"已保存 {len(keys)} 条关联提醒，自定义提醒仍处于暂停状态。"
            )
        return reply(text, "done", items=list(map(item, tasks)), changed=changed)
    task = tasks[0]
    return reply(
        f"已记下《{task['title']}》，{stamp(task['due'])}。" + note,
        details=([VALUES[task["priority"]] + "优先级"] if task["priority"] != "medium" else [])
        + ([f"预计 {task['estimatedMinutes']} 分钟"] if task.get("estimatedMinutes") else []),
        kind="done",
        items=[item(task)],
        changed=changed,
        suggestions=["拆解这项任务", "开始专注这项任务"],
    )


def details(turn, task):
    info = [STATUS.get(task.get("status"), "待办") + " · " + (task.get("source") or "手动添加")]
    due = dates.moment(task)
    if due and dates.deadline(task).get("time"):
        minutes = int((due - turn.now).total_seconds() // 60)
        if minutes > 0:
            info.append(f"距离截止 {minutes // 1440} 天 {minutes % 1440 // 60} 小时 {minutes % 60} 分钟")
    if re.search("来源|原文|证据|依据|根据什么|从哪|来自哪里", turn.text):
        evidence = recognition.task_evidence(turn.db, turn.uid, task)
        if not evidence:
            info.append("没有可核对的来源原文。")
        for source in evidence[-3:]:
            quotes = [e["quote"] for e in source.get("quotes", []) if isinstance(e, dict) and e.get("quote")]
            if source.get("original") and ("原文" in turn.text or not quotes):
                original = source["original"]
                info.append("原文　" + original[:500] + ("…" if len(original) > 500 else ""))
            if quotes:
                info.append("证据摘录　" + "／".join(quotes[:3])[:400])
        return reply(
            f"《{task['title']}》的来源记录如下。",
            items=[item(task)],
            details=info,
            links=[dict(target="tasks", taskId=task["id"], label="打开任务查看来源")],
        )
    if task.get("description"):
        info.append(task["description"][:600])
    for i, step in enumerate(task.get("subtasks") or [], 1):
        if isinstance(step, dict):
            info.append(
                f"{i}. " + ("✓ " if step.get("status") == "completed" else "") + str(step.get("title", ""))
            )
    for block in task.get("plans") or []:
        if isinstance(block, dict):
            info.append(
                f"{block.get('title', '学习')} {str(block.get('startAt', ''))[:16].replace('T', ' ')}–{str(block.get('endAt', ''))[11:16]}"
            )
    if task.get("estimatedMinutes"):
        info.append(f"预计 {task['estimatedMinutes']} 分钟")
    return reply(f"《{task['title']}》{stamp(dates.deadline(task))}。", items=[item(task)], details=info[:30])


def proposed_deadline(turn, plan, task):
    """Calculate the same deadline in a preview and in its eventual write."""
    prior = dates.deadline(task)
    day = plan.get("date") or prior.get("date")
    clock = plan.get("time") or prior.get("time")
    if plan.get("clear"):
        day = clock = None
    elif not day:
        raise turn.error(400, "有任务还没有日期，请同时告诉我改到哪天。")
    if plan.get("shift"):
        day = (date.fromisoformat(day) + timedelta(days=plan["shift"])).isoformat()
    if plan.get("shiftMinutes"):
        if not clock:
            raise turn.error(400, "有任务只写了日期。请先说清楚要改到几点。")
        when = dates.moment(task) + timedelta(minutes=plan["shiftMinutes"])
        day, clock = when.date().isoformat(), when.strftime("%H:%M")
    if plan.get("dateOnly"):
        clock = None
    return task_bulk.due(day, clock)


def direction_mismatch(turn, plan, rows):
    direction = plan.get("direction")
    if not direction:
        return False
    for task in rows:
        old = dates.deadline(task)
        new = proposed_deadline(turn, plan, task)
        if not old.get("date") or not new.get("date"):
            continue
        before, after = old["date"], new["date"]
        if old.get("time") and new.get("time"):
            before += old["time"]
            after += new["time"]
        if (direction > 0 and after < before) or (direction < 0 and after > before):
            return True
    return False


def date_change(before, after, year):
    old, new = receipt_date(before, year), receipt_date(after, year)
    return f"{old} → {new}" if old != new else f"{old}（不变）"


def preview_item(turn, plan, task):
    result = item(task)
    if plan["op"] == "deadline":
        proposed = proposed_deadline(turn, plan, task)
        result["dateChange"] = date_change(dates.deadline(task), proposed, turn.now.year)
    return result


def reminder_preview(turn, plan, rows):
    """Show how this exact proposal affects leads without moving fixed alarms."""
    from .events import task_advance

    selected = {task["id"]: task for task in rows}
    details = []
    for record in turn.db.execute(
        "SELECT spec FROM butler_rules WHERE user_id=? AND json_extract(spec,'$.event')='deadline' ORDER BY rowid",
        (turn.uid,),
    ):
        rule = json.loads(record["spec"])
        task = selected.get(rule.get("taskId"))
        if not task:
            continue
        new = dict(task)
        new[task_bulk.date_field(task)] = proposed_deadline(turn, plan, task)
        before = task_advance(rule, task)
        after = task_advance(rule, new)
        if not after:
            raise turn.error(400, "只留日期会让原来的提前提醒失效。请给出新的截止时刻，这次还没改。")
        old = before.strftime("%m-%d %H:%M") if before else "无对应时刻"
        stamp = after.strftime("%m-%d %H:%M")
        warning = "（新提醒时间已过）" if after <= turn.now else ""
        details.append(f"《{task['title']}》提醒　{old} → {stamp}{warning}")
    return details


def edit_info(turn, task, updates):
    """Apply validated, related fields inside the task transaction."""
    lines = []
    for field, value in updates.items():
        if field not in FIELDS or field in ("eventAt", "due"):
            raise turn.error(400, "暂不支持修改这一项。")
        if field == "title" and not str(value).strip():
            raise turn.error(400, "标题不能为空。")
        if field == "priority" and value not in ("high", "medium", "low"):
            raise turn.error(400, "优先级需要选高、中或低。")
        if field == "estimatedMinutes":
            if not 1 <= value <= 100000:
                raise turn.error(400, "预计用时需要在 1 到 100000 分钟之间。")
            if task.get("subtasks"):
                raise turn.error(400, "这项任务已拆解，预计用时由未完成步骤合计。本次没有修改。")
        old = task.get(field)
        task[field] = value
        if field == "status":
            task["completedAt"] = ""
        if field == "content_type":
            task["planningExcluded"] = value == "notice"
        lines.append(
            f"{FIELDS[field]}　{VALUES.get(old, old) or '未设置'} → {VALUES.get(value, value) or '空'}"
        )
    return lines


def edit(turn, plan, rows):
    turn.begin()
    op = plan["op"]
    ids = [t["id"] for t in rows]
    annotations, alarms, notes = [], [], []
    feedback = None
    with task_operations.task_write(turn.db, turn.uid, turn.error, expected=turn.expected) as (
        saved,
        previous,
    ):
        table = {t["id"]: t for t in saved["value"]}
        touched = [table[i] for i in ids]
        lines = []
        if op in ("complete", "reopen", "trash", "restore"):
            entries = [dict(id=t["id"], expected=task_bulk.snapshot(t)) for t in rows]
            task_bulk.apply_tasks(
                saved["value"],
                entries,
                dict(action=op, completedAt=turn.now.date().isoformat(), deletedAt=turn.now.isoformat()),
                turn.error,
            )
        elif op == "deadline":
            for task in touched:
                field = task_bulk.date_field(task)
                prior = dates.deadline(task)
                task[field] = proposed_deadline(turn, plan, task)
                lines.append(date_change(prior, task[field], turn.now.year))
        elif op == "edit":
            field = plan["field"]
            value = plan["value"]
            if plan.get("append"):
                value = "\n".join(filter(None, [touched[0].get(field), value]))
            lines.extend(edit_info(turn, touched[0], {field: value, **plan.get("patch", {})}))
        elif op == "step":
            task = task_steps.actionable(saved["value"], ids[0], turn.error)
            if not 1 <= plan["index"] <= len(task["subtasks"]):
                raise turn.error(400, "这项任务没有这一步。请先查看任务详情。")
            step = task["subtasks"][plan["index"] - 1]
            task_steps.set_status(task, step["id"], plan["status"], turn.error)
            lines.append(step["title"])
        else:
            raise turn.error(400, "不能执行这项操作。")
        if op == "deadline":
            for task in touched:
                updates = edit_info(turn, task, plan.get("patch", {}))
                if len(touched) == 1:
                    notes.extend(updates)
        if "lead" in plan and op in ("deadline", "edit"):
            from .events import bind_deadline

            for task in touched:
                key, note = bind_deadline(turn, task, plan["lead"])
                if key:
                    alarms.append(key)
                annotations.append(note)
        if op == "complete" and "actual" in plan:
            from .preferences import record_minutes

            feedback = record_minutes(turn, saved, ids[0], plan["actual"], plan["feedbackVersion"])
        submission_runtime.manual_task_write(turn.db, turn.uid, saved["value"], previous=previous)
        event_store.manual_write(turn.db, turn.uid, previous, saved["value"], turn.error)
    turn.inverse = snapshot_inverse(rows, touched)
    changed = ["tasks"] if turn.inverse else []
    if (alarms or feedback) and not turn.inverse:
        turn.inverse = dict(kind="tasks", changes=[])
    if alarms:
        turn.inverse["rules"] = alarms
        changed.append("rules")
    if feedback:
        turn.inverse["feedback"] = feedback
        changed.append("feedback")
    turn.remember(touched)
    if not turn.inverse:
        return reply("这些内容已经是你要的状态了。", items=[item(t) for t in touched])
    label_text = label(plan)
    subject = f"《{rows[0]['title']}》" if len(touched) == 1 else f"{len(touched)} 项"
    if op == "deadline" and len(touched) == 1:
        same = dates.deadline(touched[0]) == dates.deadline(rows[0])
        text = subject + ("截止时间不变。" if same else "已改期。") + "\n" + lines.pop()
    elif op == "edit":
        text = f"已修改{subject}。"
    elif op in ("complete", "trash", "reopen", "restore"):
        text = (
            f"已将{subject}{label_text}。"
            if op in ("complete", "trash") or plan.get("isNotice")
            else f"已{label_text}{subject}。"
        )
    else:
        text = f"已把 {subject}{label_text}。"
    if len(annotations) == 1:
        text = text.rstrip("。") + "。" + annotations[0]
    action = "write"
    if op == "deadline":
        action = "calendar"
    if (op == "complete" and not plan.get("isNotice")) or (op == "step" and plan["status"] == "completed"):
        action = "celebrate"
    items = [item(t) for t in touched]
    if op == "deadline" and lines:
        for entry, change in zip(items, lines, strict=True):
            entry["dateChange"] = change
        lines = []
    if len(annotations) > 1:
        for entry, note in zip(items, annotations, strict=True):
            entry["annotation"] = note
    return reply(text, "done", gesture=action, items=items, details=lines + notes, changed=changed)


def proposal(turn, plan, rows):
    split = plan["op"] == "decompose"
    ids = [t["id"] for t in rows]
    if split:
        conversation = plan.get("conversation", [])
        prompt = "按需要估时，不需要凑固定时长。"
        if turn.prefs["split"]:
            prompt = f"倾向每一步用时 {turn.prefs['stepMinutes']} 分钟。" + turn.prefs["split"]
        elif turn.prefs["stepMinutes"] != 25:
            prompt = f"倾向每一步用时 {turn.prefs['stepMinutes']} 分钟。"
        if not conversation:
            conversation = [dict(role="user", content=prompt + " " + turn.text)]
        data = dict(turn.expected, contract_version="0.2", taskId=ids[0], conversation=conversation)
        result = task_decomposition._preview(turn.db, turn.uid, data, "0.2", turn.error)
        if result["status"] == "needs_clarification":
            questions = [q["prompt"] for q in result["questions"]]
            conversation = conversation + [dict(role="assistant", content="\n".join(questions))]
            return turn.ask(
                "为了把步骤拆准一些，" + questions[0],
                dict(op="split_reply", ids=ids, version=data["version"], conversation=conversation),
                details=questions[1:],
                suggestions=result["questions"][0].get("answer_options", [])[:4] + ["取消"],
            )
        if not result.get("requestId"):
            return reply(result["assessment"]["summary"], items=[item(rows[0])])
        body = dict(
            turn.expected,
            taskId=ids[0],
            contract_version="0.2",
            requestId=result["requestId"],
            replaceStepIds=[s["id"] for s in result["replacedSteps"]],
        )
        lines = [
            f"{i}. {s['title']} · {s['duration_minutes']} 分钟"
            for i, s in enumerate(result["plan"]["subtasks"], 1)
        ]
        if body["replaceStepIds"]:
            lines.append(f"将替换 {len(body['replaceStepIds'])} 个未完成步骤，已完成的保留。")
        text = f"《{rows[0]['title']}》这样拆可以吗？"
    else:
        import planning_api

        data = dict(turn.expected, taskIds=ids, replan=bool(plan.get("replan")))
        result = planning_api._preview(turn.db, turn.uid, data, turn.error)
        body = dict(turn.expected, requestId=result["requestId"])
        lines = []
        names = {t["id"]: t["title"] for t in rows}
        for block in result["blocks"]:
            start, end = planning_api.plan_interval(block)
            name = names.get(block["taskId"], "")
            title = block["title"]
            if name and name not in title:
                title = name + " · " + title
            lines.append(f"{start:%m-%d %H:%M}–{end:%H:%M}　{title}")
        for gap in result.get("shortfalls", []):
            gap_time = gap.get("missingMinutes")
            why = f"还缺 {gap_time} 分钟" if gap_time else "需要补充截止时间或可用时段"
            lines.append(f"{names.get(gap['taskId'], '')}　{why}")
        if not result["blocks"]:
            return reply(
                "这次没能排出学习时间。请检查截止日期和可用时段。",
                details=lines[:20],
                links=[dict(target="availability", label="学习时间")],
            )
        text = f"按你的空闲时间排了 {len(result['blocks'])} 段，要写进日历吗？"
    return turn.ask(
        text,
        dict(op="apply_proposal", split=split, body=body, ids=ids, version=turn.snapshot["version"]),
        details=lines,
        items=[item(t) for t in rows],
    )


def apply_proposal(turn, plan):
    turn.begin()
    prior = turn.tasks
    if plan["split"]:
        with task_operations.task_write(turn.db, turn.uid, turn.error, expected=plan["body"]) as (saved, _):
            task_decomposition._apply(turn.db, turn.uid, plan["body"], "0.2", saved, turn.error)
        text, links = "步骤已保存，做完一步就可以勾掉。", []
    else:
        import planning_api

        saved = planning_api._apply(turn.db, turn.uid, plan["body"], turn.error)
        text, links = "学习安排已经写入日历。", [dict(target="calendar", label="查看日历")]
    turn.inverse = snapshot_inverse(prior, saved["value"])
    touched = [t for t in saved["value"] if t["id"] in plan["ids"]]
    turn.remember(touched)
    return reply(
        text,
        "done",
        gesture="write" if plan["split"] else "calendar",
        links=links,
        items=[item(t) for t in touched],
        changed=["tasks"],
    )


def choose(turn, plan, rows):
    shown = rows[: selection.PAGE]
    turn.remember(shown)
    candidates = [f"第{i}项" for i in range(1, min(4, len(shown)) + 1)]
    if len(rows) > selection.PAGE:
        return reply(f"找到 {len(rows)} 项，先按课程或日期缩小范围吧。", "ask", items=list(map(item, shown)))
    question = "你想给哪一项设提醒？" if plan["op"] == "watch_task" else f"你想{label(plan)}哪一项？"
    if (
        "actual" in plan
        or plan.get("patch")
        or plan["op"] == "deadline"
        or (plan["op"] == "edit" and "lead" in plan)
    ):
        question = (
            f"要对哪一项操作？我会{label(plan)}。" if plan["op"] == "edit" else f"要把哪一项{label(plan)}？"
        )
    return turn.ask(
        f"找到 {len(rows)} 项，{question}",
        dict(op="choose", action=plan, ids=[t["id"] for t in shown], version=turn.snapshot["version"]),
        items=list(map(item, shown)),
        suggestions=candidates + ["取消"],
    )


def run(turn, plan, *, confirmed=False):
    from . import preferences

    op = plan["op"]
    if op == "complete" and "actual" in plan:
        plan.setdefault("feedbackVersion", version(turn.db, turn.uid, "feedback"))
    if op == "create_batch":
        return create_batch(turn, plan, confirmed)
    if op == "create":
        return create(turn, plan, confirmed)
    if op == "apply_proposal":
        return apply_proposal(turn, plan)
    if op == "apply_notice":
        return apply_notice(turn, plan)
    if op == "duplicates":
        return duplicates(turn, plan, confirmed)
    if op == "more":
        page = turn.context.get("more")
        if not page or page["version"] != turn.snapshot["version"]:
            return reply("清单已变化或已经到最后一页了，请重新查询。")
        table = {t["id"]: t for t in turn.tasks}
        return selection.describe_list(
            turn, plan, [table[i] for i in page["ids"]], page["meta"], page["offset"]
        )
    if plan.get("ids"):
        table = {t["id"]: t for t in turn.tasks}
        if not all(t in table for t in plan["ids"]):
            return reply("原来的任务有变化，请重新选择。", "error")
        rows = [table[i] for i in plan["ids"]]
        meta = dict(exact=True, restricted=True, broad=True)
    else:
        within = plan.get("within")
        rows, meta, error = selection.select(turn, plan, subset=within, group=within is None)
        if error:
            return reply(error, "ask")
    if op in ("list", "list_all"):
        return selection.describe_list(turn, plan, rows, meta)
    if op in ("focus", "link_focus") and not plan.get("scope") and not plan.get("ids"):
        return preferences.focus(turn, plan, None)
    if not rows:
        return reply("没找到符合条件的内容，请核对名称、课程或日期。", "ask")
    if not meta["restricted"] and op not in ("plan", "notice"):
        return reply(f"要{label(plan)}哪项任务？可以告诉我任务名或先查清单。", "ask")
    if len(rows) > 1 and (op in ONE or "actual" in plan or not meta["broad"] and op != "plan"):
        return choose(turn, plan, rows)
    if len(rows) > 100 and op not in ("list", "list_all"):
        return reply("这次匹配超过 100 项，请先按课程或时间缩小范围。", "ask")
    turn.remember(rows)
    if op == "detail":
        if plan.get("navigate"):
            return reply(
                f"打开《{rows[0]['title']}》。",
                "guide",
                items=[item(rows[0])],
                links=[dict(target="tasks", taskId=rows[0]["id"], label="查看这项任务")],
            )
        return details(turn, rows[0])
    if op == "submission":
        return selection.submission(turn, rows[0])
    if op == "nudge":
        from . import nudges

        return nudges.save(turn, rows[0], plan, confirmed=confirmed, exact=meta["exact"])
    if op == "watch_task":
        from .events import bind_deadline

        task = rows[0]
        if not confirmed and (plan.get("tentative") or not meta["exact"]):
            replace = "已有的单项提前提醒会替换，账号设置不变。" if plan.get("replace") else ""
            return turn.ask(
                f"只给《{task['title']}》设截止前 {preferences.brief(plan['lead'])}的提醒吗？" + replace,
                dict(plan, ids=[task["id"]], version=turn.snapshot["version"]),
                items=[item(task)],
            )
        turn.begin()
        if task_operations.workspace(turn.db, turn.uid)["version"] != turn.snapshot["version"]:
            raise turn.error(409, "清单有变化，请先核对任务。")
        previous = None
        if plan.get("replace"):
            existing = turn.db.execute(
                "SELECT * FROM butler_rules WHERE user_id=? AND json_extract(spec,'$.taskId')=?",
                (turn.uid, task["id"]),
            ).fetchall()
            if len(existing) > 1:
                return reply(
                    "这项任务有多条提醒。请先查看提醒规则，取消不再需要的那条。",
                    "ask",
                    suggestions=["查看提醒规则"],
                )
            if existing and json.loads(existing[0]["spec"])["lead"] != plan["lead"]:
                previous = dict(existing[0])
                turn.db.execute(
                    "DELETE FROM butler_rules WHERE user_id=? AND id=?", (turn.uid, previous["id"])
                )
                turn.db.execute(
                    "DELETE FROM butler_outbox WHERE user_id=? AND purpose=?",
                    (turn.uid, "rule:" + previous["id"]),
                )
        key, note = bind_deadline(turn, task, plan["lead"])
        if key:
            turn.inverse = dict(kind="rule", remove=key)
            if previous:
                turn.inverse["restore"] = previous
                note = (
                    "原先提前 "
                    + preferences.brief(json.loads(previous["spec"])["lead"])
                    + " 的提醒已替换。"
                    + note
                )
        return reply(
            f"《{task['title']}》" + note,
            "done" if key else "answer",
            items=[item(task)],
            changed=["rules"] if key else [],
            suggestions=["查看提醒规则"],
        )
    if op in ("decompose", "plan"):
        return proposal(turn, plan, rows)
    if op == "notice":
        return notice_preview(turn, plan, rows[0])
    if op in ("focus", "link_focus"):
        return preferences.focus(turn, plan, rows[0])
    if op == "feedback":
        task = rows[0]
        if (
            task.get("content_type") == "notice"
            or task.get("recycleBin")
            or task.get("status") == "cancelled"
        ):
            return reply("只能给已完成的作业补记用时，这次没有修改。", "ask")
        if task.get("status") != "completed":
            return turn.ask(
                f"《{task['title']}》还没有标为完成。要同时勾掉它并记录 {plan['minutes']} 分钟吗？",
                dict(
                    op="complete",
                    ids=[task["id"]],
                    version=turn.snapshot["version"],
                    feedbackVersion=version(turn.db, turn.uid, "feedback"),
                    actual=plan["minutes"],
                ),
                items=[item(task)],
            )
        return preferences.feedback(turn, task, plan["minutes"])
    if op == "booking":
        from . import study

        return study.apply(turn, plan, rows[0], confirmed, meta["exact"])
    if op == "block":
        from . import agenda

        return agenda.set_lock(turn, plan, rows[0])
    if op == "complete" and "actual" in plan and any(t.get("content_type") == "notice" for t in rows):
        return reply("通知不能补记作业用时。这次没有做改动。", "ask")
    if op == "deadline" and (
        plan.get("period")
        or plan.get("lead", 0) % 1440
        and any(not (proposed_deadline(turn, plan, t) or {}).get("time") for t in rows)
    ):
        if plan.get("dateOnly"):
            return reply("只留日期的任务需要提前整天提醒。这次没有修改。", "ask")
        return ask_clock(turn, dict(plan, ids=[t["id"] for t in rows]), rows)
    if op == "complete" and all(t.get("content_type") == "notice" for t in rows):
        plan = dict(plan, isNotice=True)
    mismatch = op == "deadline" and direction_mismatch(turn, plan, rows)
    if not confirmed and (
        mismatch
        or plan.get("tentative")
        or len(rows) > 1
        or not meta["exact"]
        and op == "trash"
        or op == "deadline"
        and plan.get("date", "")
        and plan["date"] < turn.now.date().isoformat()
    ):
        ids = [t["id"] for t in rows]
        change = label(plan)
        gap = " " if change[-1].isascii() else ""
        target = f"《{rows[0]['title']}》" if len(rows) == 1 and op == "deadline" else f"这 {len(rows)} 项"
        question = f"要把{target}{change}{gap}吗？"
        if mismatch:
            word, actual = ("提前", "更晚") if plan["direction"] < 0 else ("推迟", "更早")
            question = f"你说要{word}，但新时间比原定时间{actual}。" + question
        if op in ("edit", "step"):
            question = f"《{rows[0]['title']}》要{change}{gap}吗？"
        elif op in ("reopen", "restore") and not plan.get("isNotice"):
            question = f"要{change}这 {len(rows)} 项吗？"
        reminder_changes = []
        if plan.get("keepReminders"):
            reminder_changes = reminder_preview(turn, plan, rows)
            question += "只改截止时间。按截止时间算的提醒会跟着走，独立定时和账号设置不变。"
        return turn.ask(
            question,
            dict(plan, ids=ids, version=turn.snapshot["version"]),
            items=[preview_item(turn, plan, t) for t in rows],
            details=reminder_changes,
        )
    return edit(turn, plan, rows)


def notice_preview(turn, plan, notice):
    action = next(
        (
            r.get("noticeType")
            for r in reversed(notice.get("recognitionHistory", []))
            if isinstance(r, dict) and r.get("noticeType")
        ),
        None,
    )
    if action not in ("postpone", "cancel", "update"):
        return reply(
            "这条通知没有明确的变更类型。你可以直接说要修改哪项任务、改成什么。", items=[item(notice)]
        )
    candidates = [
        t
        for t in turn.tasks
        if task_bulk.active(t) and t.get("content_type") != "notice" and t.get("status") != "completed"
    ]
    linked = notice.get("relatedTaskId")
    if plan.get("target"):
        candidates = [t for t in candidates if t["id"] == plan["target"]]
    else:
        exact = [t for t in candidates if t["id"] == linked]
        pool = [t for t in candidates if not notice.get("course") or t.get("course") == notice.get("course")]
        similar = [t for t in pool if dates.norm(t["title"]) in dates.norm(notice["title"])]
        candidates = exact or similar or pool
    if not candidates or len(candidates) > selection.PAGE:
        return reply("我没法唯一关联原任务。请在通知详情里核对要修改的任务。", "ask", items=[item(notice)])
    if len(candidates) > 1:
        turn.remember(candidates)
        return turn.ask(
            f"《{notice['title']}》对应哪一项？",
            dict(
                op="notice_target",
                notice=notice["id"],
                ids=[t["id"] for t in candidates],
                version=turn.snapshot["version"],
            ),
            items=list(map(item, candidates)),
            suggestions=["第1项", "第2项", "取消"],
        )
    target = candidates[0]
    due = dates.deadline(notice)
    if action == "postpone" and not due:
        return reply("延期通知没写清新日期。我保留了原截止时间。", "ask", items=[item(notice), item(target)])
    if action == "cancel":
        desc = "移到回收站"
    elif action == "postpone":
        desc = f"从 {stamp(dates.deadline(target))} 改到 {stamp(due)}"
    else:
        desc = "在备注后附上更新内容" + (f"，日期改到 {stamp(due)}" if due else "")
    return turn.ask(
        f"按《{notice['title']}》，把《{target['title']}》{desc}，并将通知标为已读吗？",
        dict(
            op="apply_notice",
            action=action,
            notice=notice["id"],
            target=target["id"],
            version=turn.snapshot["version"],
        ),
        items=[item(notice), item(target)],
        details=[(notice.get("description") or notice["title"])[:500]],
    )


def apply_notice(turn, plan):
    turn.begin()
    with task_operations.task_write(turn.db, turn.uid, turn.error, expected=turn.expected) as (
        saved,
        previous,
    ):
        table = {t["id"]: t for t in saved["value"]}
        notice, target = table[plan["notice"]], table[plan["target"]]
        if plan["action"] == "cancel":
            target.update(task_bulk.trash_fields(target, turn.now.isoformat()))
        else:
            due = dates.deadline(notice)
            if due:
                target[task_bulk.date_field(target)] = deepcopy(due)
            if plan["action"] == "update":
                target["description"] = (
                    (target.get("description") or "")
                    + "\n更新通知　"
                    + (notice.get("description") or notice["title"])
                ).strip()
        notice.update(status="completed", completedAt=turn.now.date().isoformat(), relatedTaskId=target["id"])
        submission_runtime.manual_task_write(turn.db, turn.uid, saved["value"], previous=previous)
        event_store.manual_write(turn.db, turn.uid, previous, saved["value"], turn.error)
    turn.inverse = snapshot_inverse(previous, saved["value"])
    turn.remember([target])
    return reply(
        f"已按通知处理《{target['title']}》，原通知保留为已读。",
        "done",
        items=[item(target), item(notice)],
        changed=["tasks"],
        gesture="calendar" if plan["action"] == "postpone" else "write",
    )


def duplicates(turn, plan, confirmed):
    if "keeper" not in plan:
        registry = event_store.Registry(turn.db, turn.uid, turn.tasks)
        pair = None
        for tid, task in registry.tasks.items():
            if not registry.available(tid):
                continue
            if plan.get("term") and dates.norm(plan["term"]) not in dates.norm(task["title"]):
                continue
            other = next(
                (m for m in registry.matches(tid, registry.facts[tid]) if m["relation"] != "change"), None
            )
            if other:
                pair = [task, registry.tasks[other["task_id"]]]
                break
        if not pair:
            return reply("暂时没发现需要核对的重复任务。")
        turn.remember(pair)
        return turn.ask(
            "这两项可能是同一件事。合并后想保留哪一项？也可以让它们分开。",
            dict(op="duplicate_choice", ids=[t["id"] for t in pair], version=turn.snapshot["version"]),
            items=list(map(item, pair)),
            details=[t.get("source") or "手动添加" for t in pair],
            suggestions=["保留第一项", "保留第二项", "不是重复", "取消"],
        )
    turn.begin()
    action = plan["action"]
    body = {"decision_id": plan["decision"]} if action == "undo" else {"other_id": plan["other"]}
    with task_operations.task_write(
        turn.db, turn.uid, turn.error, expected=turn.expected, advance_on_noop=True, record_usage=False
    ) as (saved, previous):
        did = event_api.decide(turn.db, turn.uid, plan["keeper"], action, body, saved["value"], turn.error)
    submission_runtime.manual_task_write(turn.db, turn.uid, saved["value"], previous=previous)
    if action != "undo":
        turn.inverse = dict(kind="duplicates", action="undo", decision=did, keeper=plan["keeper"])
    return reply(
        {
            "merge": "已合并，两条来源都保留了。",
            "different": "已把它们分开。",
            "undo": "已撤回这次重复项处理。",
        }[action],
        "done",
        changed=["tasks"],
    )
