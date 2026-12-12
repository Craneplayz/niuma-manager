"""Portable data only. Project workspace rows onto the public schema before serialization."""
import json
import re
from datetime import date, datetime, timezone
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from urllib.parse import urljoin

from jsonschema import Draft202012Validator, FormatChecker, ValidationError, validators
from referencing import Registry, Resource

import planning_api
import task_steps
import timetable

CONTRACTS = Path(__file__).resolve().parents[1] / 'contracts'
SCHEMA = json.loads((CONTRACTS / 'task-backup/schema-v0.1.json').read_text(encoding='utf-8'))
DEFS = SCHEMA['$defs']
VERSION = DEFS['backup']['properties']['contract_version']['const']
MAX_BYTES = DEFS['fileRequest']['properties']['file']['maxLength']
MAX_TASKS = DEFS['backup']['properties']['tasks']['maxItems']
# JSON Schema normally accepts 30.0 as an integer. The scheduler requires int
# minutes, so enforce the same rule on stored data, incoming files and responses.
StrictValidator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine('integer', lambda _, value: type(value) is int),
)
# Resolve the existing timetable contract locally, including its internal references.
REGISTRY = Registry().with_resource(urljoin(SCHEMA['$id'], '../timetable/schema.json'),
    Resource.from_contents(json.loads((CONTRACTS / 'timetable/schema.json').read_text(encoding='utf-8'))))


def _task_schema(schema, trail=()):
    """Resolve repeated task fields once. Leave other resources and complex refs to jsonschema."""
    if not isinstance(schema, dict) or '$id' in schema:
        return schema
    ref = schema.get('$ref')
    if schema.keys() == {'$ref'} and ref not in trail and ref.startswith('#/$defs/'):
        name = ref.removeprefix('#/$defs/')
        if name in DEFS:
            return _task_schema(DEFS[name], (*trail, ref))
    result = schema.copy()
    if 'properties' in schema:
        result['properties'] = {k: _task_schema(v, trail) for k, v in schema['properties'].items()}
    if 'items' in schema:
        result['items'] = _task_schema(schema['items'], trail)
    if 'anyOf' in schema:
        result['anyOf'] = [_task_schema(v, trail) for v in schema['anyOf']]
    return result


def validator(name):
    schema = {**SCHEMA, '$ref': '#/$defs/' + name}
    if name == 'backup':
        schema['$defs'] = {**DEFS, 'task': _task_schema(DEFS['task'])}
    return StrictValidator(schema, registry=REGISTRY, format_checker=FormatChecker())


BACKUP = validator('backup')


def _fields(record, kind):
    if not isinstance(record, dict):
        raise ValueError('记录格式异常')
    return {key: record[key] for key in DEFS[kind]['properties'] if key in record}


def _portable_due(value):
    if not isinstance(value, str):
        return _fields(value, 'due')
    # Older workspaces stored ISO strings. Do not round a deadline to fit the file.
    if len(value) == 10 and date.fromisoformat(value).isoformat() == value:
        return dict(date=value, precision='date')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::00(?:\.0+)?)?(?:Z|[+-]\d{2}:[0-5]\d)', value):
        raise ValueError('无法保留截止时刻的精度或时区')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(planning_api.TZ)
    return dict(date=stamp.date().isoformat(), precision='datetime', time=stamp.strftime('%H:%M'))


def portable_tasks(tasks):
    # Fresh workspace IDs never resurrect old submission, focus or reminder bindings.
    # Keep the portable ID stable across edits and subsequent exports.
    ids = {row['id']: row.get('backupId', row['id']) for row in tasks}
    result = []
    for row in tasks:
        task = _fields(row, 'task')
        task['id'] = ids[row['id']]
        task.setdefault('status', 'not_started')
        if task.get('dependsOn'):
            task['dependsOn'] = ids[task['dependsOn']]
        for key in ('due', 'eventAt'):
            if task.get(key) is not None:
                task[key] = _portable_due(task[key])
        if task.get('recycleBin') is not None:
            task['recycleBin'] = _fields(task['recycleBin'], 'recycleBin')
        steps = task['subtasks'] = [_fields(step, 'step') for step in row['subtasks']]
        step_ids = {step['id'] for step in steps}
        task['plans'] = []
        for entry in row['plans']:
            plan = _fields(entry, 'plan')
            plan.pop('retiredStepId', None)
            # Replanning can retain a locked booking for a step removed by re-decomposition.
            # An unassigned slot would incorrectly count towards the remaining workload.
            if plan.get('stepId') is not None and plan['stepId'] not in step_ids:
                plan['retiredStepId'] = plan.pop('stepId')
            task['plans'].append(plan)
        result.append(task)
    return result


def _check_tasks(tasks):
    ids = {task['id'] for task in tasks}
    if len(ids) != len(tasks):
        raise ValueError('任务编号重复')
    graph = {}
    for index, task in enumerate(tasks, 1):
        dep = task.get('dependsOn')
        if dep and dep not in ids:
            raise ValueError(f'第 {index} 项任务的前置任务不在文件中')
        graph[task['id']] = [dep] if dep else []
        steps = task_steps.index_steps(task, lambda _, message: ValueError(f'第 {index} 项任务的{message}'))
        if any(step.get('completedAt') and step['status'] != 'completed' for step in steps.values()):
            raise ValueError(f'第 {index} 项任务的步骤完成状态与时间不符')
        if task.get('completedAt') and task['status'] in ('not_started', 'in_progress'):
            raise ValueError(f'第 {index} 项任务的完成状态与日期不符')
        if task.get('recycleBin'):
            expected = 'completed' if task['recycleBin']['status'] == 'completed' else 'cancelled'
            if task['status'] != expected:
                raise ValueError(f'第 {index} 项任务的回收站状态不符')
        plans = set()
        for plan in task['plans']:
            if (plan['id'] in plans or plan.get('stepId') is not None and plan['stepId'] not in steps
                    or plan.get('retiredStepId') in steps):
                raise ValueError(f'第 {index} 项任务的安排编号重复或步骤关联无效')
            plans.add(plan['id'])
            try:
                planning_api.plan_interval(plan)
            except (ValueError, OverflowError):
                raise ValueError(f'第 {index} 项任务的学习时段无效') from None
    try:
        return tuple(TopologicalSorter(graph).static_order())
    except CycleError:
        raise ValueError('任务之间存在循环依赖') from None


def _check_tables(tables):
    if len({t['id'] for t in tables}) != len(tables):
        raise ValueError('课表编号重复')
    for table in tables:
        first, last = date.fromisoformat(table['firstMonday']), date.fromisoformat(table['lastDate'])
        meetings = table['meetings']
        if (first.weekday() != 0 or not 0 <= (last - first).days <= 279 or last.year == 9999
                or len({m['id'] for m in meetings}) != len(meetings)
                or any(not m['title'].strip() or m['startTime'] >= m['endTime']
                       or m['startPeriod'] > m['endPeriod'] or m['exam'] and m['exam']['date'] == '9999-12-31'
                       or any(len(m[key]) > 3000 for key in ('title', 'notes', 'location', 'examNote'))
                       for m in meetings)):
            raise ValueError('课表学期、课程编号、节次或时刻无效')
        if not any(event['kind'] == 'class' for event in timetable.occurrences([table])):
            raise ValueError('课表日期范围内没有课程')
        if table['id'] != timetable.table_id(table):
            raise ValueError('课表内容与编号不符')


def validate(data):
    if not isinstance(data, dict) or data.get('contract_version') != VERSION:
        raise ValueError('无法识别备份版本，需要 ' + VERSION)
    try:
        BACKUP.validate(data)
    except ValidationError as error:
        # Do not echo file contents or an attacker-controlled field name.
        location = '.'.join(str(p) for p in error.absolute_path) or '根对象'
        raise ValueError('备份字段无效或存在额外字段（' + location + '）') from None
    _check_tables(data['timetables'])
    return _check_tasks(data['tasks'])


def _document(portable, tables):
    return dict(contract_version=VERSION, exportedAt=datetime.now(timezone.utc).isoformat(timespec='microseconds'),
                tasks=portable, timetables=tables, warnings=['source_evidence_excluded'])


def exceeds_capacity(portable, tables):
    return (len(portable) > MAX_TASKS or
            len(json.dumps(_document(portable, tables), ensure_ascii=False, allow_nan=False).encode()) > MAX_BYTES)


def export(tasks, tables, Error):
    try:
        portable = portable_tasks(tasks)
        if exceeds_capacity(portable, tables):
            raise Error(413, '备份超过 2 MB 或 5000 条任务，未导出不完整的文件')
        data = _document(portable, tables)
        validate(data)
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        raise Error(409, '现有任务或课表数据异常，无法完整导出，请先核对。原数据未修改') from None
    return data


def _unique_object(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError('重复字段')
    return record


def parse_json(raw, Error):
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object)
        # Reject lone escaped surrogates before a response or SQLite write.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        raise Error(400, '请提供有效的 UTF-8 JSON，避免重复字段、无效数字或嵌套过深') from None
    if not isinstance(data, dict):
        raise Error(400, '请提供 JSON 对象')
    return data


def parse_file(text, Error):
    data = parse_json(text, Error)
    try:
        order = validate(data)
    except ValueError as error:
        raise Error(400, str(error)) from None
    return data, order
