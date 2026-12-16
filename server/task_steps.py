"""Preserve completed work and its identity when accepting a new decomposition."""
import secrets
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from graphlib import CycleError, TopologicalSorter

TZ = timezone(timedelta(hours=8))


def actionable(tasks, task_id, ApiError):
    task = next((t for t in tasks if t['id'] == task_id and not t.get('recycleBin')), None)
    if not task:
        raise ApiError(404, '任务不存在')
    if task.get('content_type') == 'notice':
        raise ApiError(400, '通知无需拆解，请选择任务')
    if task.get('status') in ('completed', 'done', 'cancelled'):
        raise ApiError(400, '请先重新打开任务再操作步骤')
    return task


def index_steps(task, ApiError):
    """Reject ambiguous legacy records instead of silently discarding user data."""
    steps = {}
    for step in task['subtasks']:
        if (not isinstance(step, dict) or not isinstance(step.get('id'), str) or not step['id']
                or step['id'] in steps or not isinstance(step.get('title'), str)
                or step.get('status') not in ('pending', 'not_started', 'in_progress', 'completed')):
            raise ApiError(409, '原步骤标识或状态异常，未修改任务')
        steps[step['id']] = step
    graph = {}
    for key, step in steps.items():
        deps = step.get('dependsOn', [])
        if (not isinstance(deps, list) or any(not isinstance(dep, str) or dep not in steps for dep in deps)
                or step['status'] == 'completed' and any(steps[d]['status'] != 'completed' for d in deps)):
            raise ApiError(409, '原步骤的依赖不完整，未修改任务')
        graph[key] = deps
    try:
        TopologicalSorter(graph).prepare()
    except CycleError:
        raise ApiError(409, '原步骤存在循环依赖，未修改任务') from None
    return steps


def _remaining_minutes(task):
    pending = [s.get('estimatedMinutes') for s in task['subtasks'] if s['status'] != 'completed']
    if all(type(minutes) is int and minutes > 0 for minutes in pending):
        task['estimatedMinutes'] = sum(pending)
    else:
        task.pop('estimatedMinutes', None)


def set_status(task, step_id, status, ApiError):
    steps = index_steps(task, ApiError)
    step = steps.get(step_id)
    if not step:
        raise ApiError(404, '步骤不存在，请重新读取任务')
    if step['status'] == status:
        return
    if status == 'completed':
        if any(steps[dep]['status'] != 'completed' for dep in step.get('dependsOn', [])):
            raise ApiError(409, '请先完成前置步骤')
        step['completedAt'] = datetime.now(TZ).isoformat()
    else:
        if any(s['status'] == 'completed' and step_id in s.get('dependsOn', []) for s in steps.values()):
            raise ApiError(409, '请先重新打开依赖此步骤的后续步骤')
        step.pop('completedAt', None)
    step['status'] = status
    _remaining_minutes(task)


def completed_matches(task, items):
    """Use each explicit deliverable at most once, never just its title."""
    def key(step):
        outcome = step.get('outcome')
        if isinstance(outcome, str) and outcome.strip():
            return (' '.join(step['title'].split()).casefold(), outcome.strip())

    prior = defaultdict(deque)
    for step in task['subtasks']:
        if step['status'] == 'completed' and key(step):
            prior[key(step)].append(step['id'])
    matches = {}
    for item in items:
        # If a new prerequisite is still pending, the new action must remain pending too.
        candidates = prior.get(key(item))
        if candidates and all(dep in matches for dep in item['depends_on']):
            matches[item['id']] = candidates.popleft()
    return matches


def apply_remaining(task, items, matches):
    completed = [s for s in task['subtasks'] if s['status'] == 'completed']
    pending = [s for s in items if s['id'] not in matches]
    identifiers = {**matches, **{s['id']: secrets.token_hex(16) for s in pending}}
    task['subtasks'] = completed + [{
        'id': identifiers[s['id']], 'title': s['title'], 'status': 'pending',
        'outcome': s['outcome'], 'estimatedMinutes': s['duration_minutes'],
        'dependsOn': [identifiers[dep] for dep in s['depends_on']],
        'sourceBasis': s['source_basis'], 'assumption': s['assumption'],
    } for s in pending]
    _remaining_minutes(task)
