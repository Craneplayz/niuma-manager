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
INVALID_FILE = '无法读取这份备份，请选择牛马管理器导出的原始文件。'
INVALID_REQUEST = '无法完成这次备份操作，请刷新页面后重试。'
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
INSTANT = validator('time')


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


def _completion(value):
    """Mirror weekly review: a calendar date or an instant with a known offset."""
    if not isinstance(value, str):
        raise ValueError
    if value == '' or len(value) == 10 and date.fromisoformat(value).isoformat() == value:
        return value, None
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.utcoffset() is None:
        raise ValueError
    local = stamp.astimezone(planning_api.TZ)
    return local.date().isoformat(), value if INSTANT.is_valid(value) else local.isoformat()


def _task_label(index, task):
    title = ''.join(c if c.isprintable() else ' ' for c in task['title'])
    title = ' '.join(title.split()) or '未命名'
    if len(title) > 60:
        title = title[:60] + '…'
    return f'第 {index} 项任务「{title}」'


def portable_tasks(tasks, *, export_error=None):
    # Fresh workspace IDs never resurrect old submission, focus or reminder bindings.
    # Keep the portable ID stable across edits and subsequent exports.
    ids = {row['id']: row.get('backupId', row['id']) for row in tasks}
    result = []
    for index, row in enumerate(tasks, 1):
        task = _fields(row, 'task')
        task['id'] = ids[row['id']]
        task.setdefault('status', 'not_started')
        # Only derive this file-only field from an actual workspace completion.
        task.pop('completionInstant', None)
        if 'completedAt' in task:
            try:
                task['completedAt'], instant = _completion(task['completedAt'])
                if instant is not None:
                    task['completionInstant'] = instant
            except (ValueError, OverflowError):
                # During comparison keep the invalid value as a mismatch. It must
                # neither block unrelated additions nor match a valid backup.
                if export_error:
                    raise export_error(409, f'{_task_label(index, task)}的完成时间无法识别，请核对后再导出。') from None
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
        steps = task_steps.index_steps(task, lambda *_: ValueError(f'第 {index} 项任务的步骤编号、状态或先后顺序有误'))
        if any(step.get('completedAt') and step['status'] != 'completed' for step in steps.values()):
            raise ValueError(f'第 {index} 项任务的步骤完成状态与时间不符')
        if task.get('completedAt') and task['status'] in ('not_started', 'in_progress'):
            raise ValueError(f'第 {index} 项任务的完成状态与日期不符')
        if 'completionInstant' in task:
            try:
                day, _ = _completion(task['completionInstant'])
            except (ValueError, OverflowError):
                raise ValueError(f'第 {index} 项任务的完成时间有误') from None
            if day != task.get('completedAt'):
                raise ValueError(f'第 {index} 项任务的完成时间与完成日期不符')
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
        raise ValueError('备份中的任务互为前置任务，无法确定先后顺序') from None


def _check_tables(tables):
    if len({t['id'] for t in tables}) != len(tables):
        raise ValueError('课表编号重复')
    for index, table in enumerate(tables, 1):
        first, last = date.fromisoformat(table['firstMonday']), date.fromisoformat(table['lastDate'])
        meetings = table['meetings']
        if (first.weekday() != 0 or not 0 <= (last - first).days <= 279 or last.year == 9999
                or len({m['id'] for m in meetings}) != len(meetings)
                or any(not m['title'].strip() or m['startTime'] >= m['endTime']
                       or m['startPeriod'] > m['endPeriod'] or m['exam'] and m['exam']['date'] == '9999-12-31'
                       or any(len(m[key]) > 3000 for key in ('title', 'notes', 'location', 'examNote'))
                       for m in meetings)):
            raise ValueError(f'第 {index} 份课表的学期、课程编号或上课时间有误')
        if not any(event['kind'] == 'class' for event in timetable.occurrences([table])):
            raise ValueError(f'第 {index} 份课表的日期范围内没有课程')
        if table['id'] != timetable.table_id(table):
            raise ValueError(f'第 {index} 份课表的内容与原备份不符，请使用原始文件')


def _file_problem(path):
    # Only fixed labels and one-based positions can reach the restore dialog.
    records = {'tasks': '项任务', 'subtasks': '个步骤', 'plans': '个学习安排',
               'timetables': '份课表', 'meetings': '门课程'}
    fields = {'title': '标题', 'due': '截止时间', 'eventAt': '活动时间', 'completedAt': '完成时间',
              'startAt': '开始时间', 'endAt': '结束时间', 'estimatedMinutes': '预计用时',
              'status': '状态', 'dependsOn': '前置关系', 'completionInstant': '完成时间'}
    parts = []
    while len(path) >= 2 and path[0] in records and isinstance(path[1], int):
        parts.append(f'第 {path[1] + 1} {records[path[0]]}')
        path = path[2:]
    if not parts:
        return INVALID_FILE
    parts.append(fields.get(path[0], '信息') if path else '信息')
    return '的'.join(parts) + '有误，请使用原始备份文件。'


def validate(data):
    if not isinstance(data, dict) or data.get('contract_version') != VERSION:
        raise ValueError('这不是牛马管理器导出的备份文件，或来自更新的版本，请更新后再试。')
    try:
        BACKUP.validate(data)
    except ValidationError as error:
        raise ValueError(_file_problem(list(error.absolute_path))) from None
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
        portable = portable_tasks(tasks, export_error=Error)
        if exceeds_capacity(portable, tables):
            raise Error(413, '无法完整导出。每份备份最多包含 5000 项任务，大小不能超过 2 MB。')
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


def parse_json(raw, Error, message=INVALID_REQUEST):
    try:
        if isinstance(raw, bytes):
            raw = raw.decode('utf-8')
        data = json.loads(raw, object_pairs_hook=_unique_object)
        # Reject lone escaped surrogates before a response or SQLite write.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        raise Error(400, message) from None
    if not isinstance(data, dict):
        raise Error(400, message)
    return data


def parse_file(text, Error):
    data = parse_json(text, Error, INVALID_FILE)
    try:
        order = validate(data)
    except ValueError as error:
        raise Error(400, str(error)) from None
    # Some 0.1 files stored the whole timestamp in completedAt. Compare a
    # normalized copy while binding preview and confirmation to the raw text.
    for index, task in enumerate(data['tasks'], 1):
        if len(task.get('completedAt', '')) > 10:
            try:
                task['completedAt'], task['completionInstant'] = _completion(task['completedAt'])
            except (ValueError, OverflowError):
                raise Error(400, f'第 {index} 项任务的完成时间有误') from None
    return data, order
