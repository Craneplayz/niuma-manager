"""Deterministic priority and time-block scheduling for planning proposals."""

import math
from bisect import bisect_left
from collections import defaultdict, deque
from datetime import datetime, time, timedelta
from graphlib import CycleError, TopologicalSorter


MAX_HORIZON_DAYS = 366
MAX_BLOCK_MINUTES = 90


def due_at(task, tz):
    due = task.get("due")
    if not isinstance(due, dict) or not due.get("date"):
        return None
    clock = due.get("time") or "23:59:59"
    value = datetime.fromisoformat(f"{due['date']}T{clock}")
    return value.replace(tzinfo=tz)


def _locked_minutes(task, requested):
    """Group unelapsed locked minutes by step. Overlaps count once, retired steps never count."""
    deadline = due_at(task, requested.tzinfo)
    if not deadline:
        return {}
    unfinished = {s["id"]: s.get("estimatedMinutes") for s in task.get("subtasks", [])
                  if isinstance(s, dict) and isinstance(s.get("id"), str) and s.get("status") != "completed"}
    booked = []
    for plan in task.get("plans", []):
        step_id = plan.get("stepId")
        if step_id is not None and step_id not in unfinished:
            continue
        if not plan.get("isLocked") or not plan.get("endAt"):
            continue
        start = max(requested, datetime.fromisoformat(plan["startAt"].replace("Z", "+00:00")))
        end = min(deadline, datetime.fromisoformat(plan["endAt"].replace("Z", "+00:00")))
        if start < end:
            booked.append((start, end, step_id))
    credited = defaultdict(float)
    covered_until = requested
    for start, end, step_id in sorted(booked, key=lambda x: x[:2]):
        minutes = (end - max(start, covered_until)).total_seconds() / 60
        if minutes <= 0:
            continue
        limit = unfinished.get(step_id)
        if type(limit) is int and limit > 0:
            minutes = min(minutes, limit - credited[step_id])
        credited[step_id] += minutes
        covered_until = end
    return credited


def minutes_to_schedule(task, requested, estimate):
    return max(0, estimate - sum(_locked_minutes(task, requested).values()))


def _clock(value):
    return time.fromisoformat(value)


def _subtract(intervals, occupied):
    """Subtract unordered bookings from the scheduler's disjoint, chronological windows."""
    if not intervals:
        return []
    first, last = intervals[0][0], intervals[-1][1]
    busy = sorted((s, e) for s, e in occupied if first < e and s < last and s < e)
    index = 0
    free = []
    for cursor, end in intervals:
        while index < len(busy) and busy[index][0] < end:
            start, finish = busy[index]
            if cursor < start:
                free.append((cursor, start))
            cursor = max(cursor, finish)
            if cursor >= end:
                # This booking may also cover the start of the next study day.
                break
            index += 1
        if cursor < end:
            free.append((cursor, end))
    return free


def _free_windows(request, latest_due):
    requested = datetime.fromisoformat(request["requestedAt"])
    if requested.tzinfo is None:
        raise ValueError("requestedAt must include a timezone")
    availability = request["availability"]
    start_clock, end_clock = _clock(availability["startTime"]), _clock(availability["endTime"])
    weekdays = set(availability["weekdays"])
    final_date = min(latest_due.date(), requested.date() + timedelta(days=MAX_HORIZON_DAYS))
    # A proposal whose first block starts at the request timestamp is already
    # expired by the time the student can review it. Use the next five-minute
    # boundary with at least one minute for generating and confirming a preview.
    earliest = (requested + timedelta(minutes=1)).replace(second=0, microsecond=0)
    if earliest < requested + timedelta(minutes=1):
        earliest += timedelta(minutes=1)
    earliest += timedelta(minutes=(-earliest.minute) % 5)
    windows = []
    day = requested.date()
    while day <= final_date:
        if (day.weekday() + 1) % 7 in weekdays:
            start = datetime.combine(day, start_clock, requested.tzinfo)
            end = datetime.combine(day, end_clock, requested.tzinfo)
            start = max(start, earliest)
            if start < end:
                windows.append((start, end))
        day += timedelta(days=1)
    occupied = []
    for plan in request.get("existingPlans", []):
        start = datetime.fromisoformat(plan["startAt"])
        end = datetime.fromisoformat(plan["endAt"]) if plan.get("endAt") else start + timedelta(hours=1)
        occupied.append((start, end))
    return _subtract(windows, occupied)


def _minutes_before(windows, prefix, due):
    # All but the last window starting before the deadline fit in full.
    count = bisect_left(windows, (due,))
    if not count:
        return 0
    start, end = windows[count - 1]
    return prefix[count - 1] + (min(end, due) - start).total_seconds() / 60


def _level(slack, estimate):
    if slack < 0:
        return 0
    if slack < max(60, estimate * 0.5):
        return 1
    if slack < estimate * 2:
        return 2
    return 3


def rank_tasks(request, estimates):
    """Return schedulable tasks in risk order with explainable priority data."""
    requested = datetime.fromisoformat(request["requestedAt"])
    tasks = request.get("tasks", [])
    due_values = [due_at(task, requested.tzinfo) for task in tasks]
    latest_due = max((due for due in due_values if due), default=requested)
    windows = _free_windows(request, latest_due)
    prefix = [0]
    for start, end in windows:
        prefix.append(prefix[-1] + (end - start).total_seconds() / 60)
    user_priority = {"high": 0, "medium": 1, "low": 2}
    ranked = []
    for index, task in enumerate(tasks):
        task_id = task.get("id")
        estimate = estimates.get(task_id)
        if type(estimate) not in (int, float) or not math.isfinite(estimate) or estimate <= 0:
            raise ValueError("every task requires a positive estimate")
        due = due_values[index]
        if due is None:
            continue
        estimate = minutes_to_schedule(task, requested, estimate)
        capacity = _minutes_before(windows, prefix, due)
        slack = capacity - estimate
        ranked.append({"task": task, "estimate": float(estimate), "due": due,
                       "capacity": capacity, "slack": slack,
                       "level": _level(slack, estimate), "index": index,
                       "user_priority": user_priority.get(task.get("priority"), 1)})
    ranked.sort(key=lambda item: (item["level"], item["due"], item["user_priority"], item["index"]))
    return ranked, windows


def _preferred_start(item, requested):
    task = item["task"]
    if item["estimate"] <= 90 and len(task.get("subtasks", [])) <= 1:
        lead = timedelta(hours=24)
    elif item["estimate"] <= 240 and len(task.get("subtasks", [])) <= 2:
        lead = timedelta(hours=72)
    else:
        lead = timedelta(hours=96)
    return max(requested, item["due"] - lead)


def _take(free, index, minutes):
    start, end = free[index]
    finish = min(end, start + timedelta(minutes=minutes))
    if finish == end:
        free.pop(index)
    else:
        free[index] = (finish, end)
    return start, finish


def _allocate(ranked, windows, requested, *, prefer_study_days):
    free = windows.copy()
    blocks, shortfalls = [], {}
    for item in ranked:
        task = item["task"]
        remaining = item["estimate"]
        preferred = _preferred_start(item, requested) if prefer_study_days else requested
        while remaining > 0.01:
            # Choose the first window in the preferred period, otherwise the
            # latest available study day before it. Occupied time was removed.
            index = bisect_left(free, (preferred,))
            if index == len(free) or free[index][0] >= item["due"]:
                index = bisect_left(free, (item["due"],)) - 1
            if index < 0:
                shortfalls[task["id"]] = remaining
                break
            start, end = free[index]
            available = (min(end, item["due"]) - start).total_seconds() / 60
            target = remaining / 2 if MAX_BLOCK_MINUTES < remaining <= 120 else min(MAX_BLOCK_MINUTES, remaining)
            duration = min(target, available)
            start, end = _take(free, index, duration)
            blocks.append({"taskId": task["id"], "title": task.get("title") or task["id"],
                           "startAt": start.isoformat(), "endAt": end.isoformat()})
            remaining -= duration
    return blocks, shortfalls


def build_proposal(request, estimates):
    """Build a contract-compatible proposal without writing tasks or calendars."""
    requested = datetime.fromisoformat(request["requestedAt"])
    ranked, free = rank_tasks(request, estimates)
    warnings = []
    due_ids = {item["task"]["id"] for item in ranked}
    for task in request.get("tasks", []):
        if task.get("id") not in due_ids:
            warnings.append(f"{task.get('title', task.get('id', '任务'))}：没有 DDL，未自动排程")

    blocks, shortfalls = _allocate(ranked, free, requested, prefer_study_days=True)
    if shortfalls and len(ranked) > 1:
        # Filling a later assignment first can strand an earlier one even when
        # there is enough time for both. Earliest-deadline order recovers that
        # capacity without moving any class, exam, or previously booked block.
        by_deadline = sorted(ranked, key=lambda item: item["due"])
        alternative, missing = _allocate(by_deadline, free, requested, prefer_study_days=False)
        if sum(missing.values()) < sum(shortfalls.values()):
            blocks, shortfalls = alternative, missing
    for item in ranked:
        task = item["task"]
        if item["estimate"] == 0:
            warnings.append(f"{task.get('title', task['id'])}：现有学习安排已覆盖预计工时")
        elif task["id"] in shortfalls:
            warnings.append(f"{task.get('title', task['id'])}：P{item['level']}，DDL 前尚缺 {math.ceil(shortfalls[task['id']])} 分钟")

    blocks.sort(key=lambda block: block["startAt"])
    parts = {}
    for block in blocks:
        task_id = block["taskId"]
        if estimates[task_id] > MAX_BLOCK_MINUTES:
            parts[task_id] = parts.get(task_id, 0) + 1
            block["title"] = f"{block['title']}（第 {parts[task_id]} 段）"
    return {"estimates": dict(estimates), "blocks": blocks, "warnings": warnings}


def _step_order(steps):
    """Leave blocks at task level if the pending steps cannot be ordered."""
    graph = {}
    for key, step in steps.items():
        deps = step.get("dependsOn", [])
        if not isinstance(deps, list) or any(not isinstance(dep, str) for dep in deps):
            return []
        graph[key] = [dep for dep in deps if dep in steps]
    try:
        return list(TopologicalSorter(graph).static_order())
    except CycleError:
        return []


def link_steps(request, blocks):
    """Slice chronological task blocks at confirmed step boundaries, never guess a step."""
    requested = datetime.fromisoformat(request["requestedAt"])
    ordered = sorted(blocks, key=lambda b: datetime.fromisoformat(b["startAt"]))
    first = {}
    for block in ordered:
        first.setdefault(block["taskId"], datetime.fromisoformat(block["startAt"]))
    queues = {}
    for task in request["tasks"]:
        if task["id"] not in first:
            continue
        pending = [s for s in task.get("subtasks", []) if isinstance(s, dict) and s.get("status") != "completed"]
        steps = {s["id"]: s for s in pending if isinstance(s.get("id"), str) and s["id"]}
        if not steps or len(steps) != len(pending):
            continue
        order = _step_order(steps)
        if not order:
            continue
        if len(order) == 1:
            queues[task["id"]] = deque([[order[0], math.inf]])
            continue
        credits = _locked_minutes(task, requested)
        # Do not infer dependencies across a future lock, or attribute a task-wide lock to a step.
        if None in credits or any(p.get("isLocked") and p.get("stepId") in credits and p.get("endAt")
                                  and datetime.fromisoformat(p["endAt"].replace("Z", "+00:00")) > first[task["id"]]
                                  for p in task.get("plans", [])):
            continue
        if not all(type(s.get("estimatedMinutes")) is int and 0 < s["estimatedMinutes"] <= 100000
                   for s in pending):
            continue
        remaining = ((key, steps[key]["estimatedMinutes"] - credits.get(key, 0)) for key in order)
        queues[task["id"]] = deque([key, round(minutes * 60, 6)] for key, minutes in remaining if minutes > 1e-6)

    linked = []
    for block in ordered:
        queue = queues.get(block["taskId"])
        start, end = (datetime.fromisoformat(block[k]) for k in ("startAt", "endAt"))
        while start < end:
            step_id = None
            finish = end
            if queue:
                step_id, seconds = queue[0]
                duration = min((end - start).total_seconds(), seconds)
                finish = start + timedelta(seconds=duration)
                queue[0][1] -= duration
                if queue[0][1] <= 1e-6:
                    queue.popleft()
            linked.append(dict(taskId=block["taskId"], title=block["title"], stepId=step_id,
                               startAt=start.isoformat(), endAt=finish.isoformat()))
            start = finish
    return linked
