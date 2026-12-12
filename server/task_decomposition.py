"""Account-scoped AI task decomposition preview and apply flow."""
import json
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError

if __package__:
    from . import task_operations, task_steps
    from .runtime_environment import model_env_path, stub_model
else:
    import task_operations
    import task_steps
    from runtime_environment import model_env_path, stub_model

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.model_queue import ACTIVE as _ACTIVE, WAIT_ERROR
from server import operations
from ddl_text.adapters import AgentError
from ddl_text.codex_client import live_options
from server import model_experiment
from task_planning.decomposition import generate_decomposition, validate_model_draft

TZ = timezone(timedelta(hours=8))


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS decomposition_proposals(
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL, task_id TEXT NOT NULL,
        version INTEGER NOT NULL, result TEXT NOT NULL, applied INTEGER NOT NULL DEFAULT 0
    )''')


def _conversation(value, ApiError):
    if not isinstance(value, list) or len(value) > 20:
        raise ApiError(400, '拆解对话格式不正确')
    result = []
    for message in value:
        if (not isinstance(message, dict) or message.get('role') not in ['user', 'assistant']
                or not isinstance(message.get('content'), str)
                or not message['content'].strip() or len(message['content']) > 4000):
            raise ApiError(400, '拆解对话格式不正确')
        result.append(dict(role=message['role'], content=message['content'].strip()))
    return result


def _deadline(task):
    due = task.get('due')
    if not isinstance(due, dict) or not due.get('date'):
        return None
    clock = due.get('time') if due.get('precision') == 'datetime' else None
    return f"{due['date']}T{clock or '23:59:59'}+08:00"


def _request(task, conversation):
    progress = []
    for step in task.get('subtasks', []):
        if isinstance(step, dict) and isinstance(step.get('title'), str):
            state = '已完成' if step.get('status') == 'completed' else '未完成'
            outcome = step.get('outcome')
            progress.append(f"{state} {step['title']}" + (f"（交付物 {outcome}）" if outcome else ''))
    sources = []
    remaining_source_chars = 100_000
    for index, text in enumerate(task.get('sourceRequirements', [])):
        if isinstance(text, str) and text.strip() and remaining_source_chars:
            excerpt = text[:min(20000, remaining_source_chars)]
            sources.append(dict(id=f'requirement-{index + 1}', name='通知中的原始要求', text=excerpt))
            remaining_source_chars -= len(excerpt)
    return {
        'schema_version': '0.1-internal',
        'now': datetime.now(TZ).isoformat(),
        'timezone': 'Asia/Shanghai',
        'task': {
            'id': task['id'],
            'title': task['title'],
            'description': task.get('description') or None,
            'deadline': _deadline(task),
            'current_progress': '\n'.join(progress) or None,
            'user_scope': task.get('owner') or None,
            'source_materials': sources,
        },
        'conversation': conversation,
        'preferences': {
            'scope': '只拆解剩余工作，不安排具体日历时段；排程由独立的智能规划功能完成。'
        },
        'availability': {},
    }


def generate(task, conversation, ApiError):
    if not _ACTIVE.acquire():
        raise ApiError(503, WAIT_ERROR)
    try:
        try:
            local = stub_model()
            options = local.options if local else model_experiment.options(live_options(model_env_path(ROOT)))
            if not local and not options['key'].strip():
                raise ValueError('missing credential')
        except (OSError, ValueError, TypeError, KeyError):
            raise ApiError(503, 'AI 拆解配置不可用，请检查模型配置与密钥') from None
        try:
            client = local or model_experiment.direct_client(options)
            request = _request(task, conversation)
            if client is not None:
                return generate_decomposition(request, options, client=client)
            with operations.span('model_call', 'decomposition.harness'):
                return generate_decomposition(request, options)
        except AgentError as error:
            if error.diagnostic == 'model_configuration':
                raise ApiError(503, 'AI 拆解配置不可用，请检查模型配置与密钥') from None
            message = 'AI 拆解请求超时，请稍后重试' if error.code == 'agent_timeout' else 'AI 拆解模型暂时不可用，请稍后重试'
            raise ApiError(502, message) from None
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            raise ApiError(502, '模型返回的拆解结果不符合要求，请重试') from None
    finally:
        _ACTIVE.release()


def _validators():
    validators = {}
    for version in ('0.1', '0.2'):
        source = ROOT / 'contracts' / 'task-decomposition' / f'schema-v{version}.json'
        schema = json.loads(source.read_text(encoding='utf-8'))
        for name in schema['$defs']:
            validators[version, name] = Draft202012Validator({**schema, '$ref': '#/$defs/' + name})
    return validators


_VALIDATORS = _validators()


def _preview(db, uid, body, version, ApiError):
    task_id = body['taskId']
    conversation = _conversation(body.get('conversation', []), ApiError)
    db.execute('BEGIN')
    snapshot = task_operations.workspace(db, uid)
    guard = dict(owner=uid, generation=task_operations.generation(db, uid), version=snapshot['version'])
    if version == '0.2':
        task_operations.check_snapshot(db, uid, body, snapshot['version'], ApiError)
    task = task_steps.actionable(snapshot['value'], task_id, ApiError)
    steps = task_steps.index_steps(task, ApiError)
    db.commit()  # Never hold a transaction while waiting for the queue or model.
    result, exposure = model_experiment.run(db, uid, 'decomposition', generate, task, conversation, ApiError)
    status = result['status']
    pending = [s for s in steps.values() if s['status'] != 'completed']
    confirmable = status == 'ready_to_plan' or (status == 'no_split' and version == '0.2' and bool(pending))
    if confirmable and pending and version == '0.1':
        raise ApiError(409, '替换已有步骤需要新版预览，请刷新后重新拆解')
    response = {key: result[key] for key in ('status', 'assessment', 'questions', 'plan')}
    response.update(contract_version=version, taskId=task_id)
    if version == '0.2':
        matches = task_steps.completed_matches(task, result['plan']['subtasks']) if status == 'ready_to_plan' else {}
        response.update(guard, replacedSteps=pending if confirmable else [], completedMatches=matches)
    if confirmable:
        response['requestId'] = secrets.token_hex(16)
    try:
        _VALIDATORS[version, 'proposalResponse'].validate(response)
    except ValidationError:
        raise ApiError(502, '模型返回的拆解结果不符合要求，请重试') from None
    db.execute('BEGIN IMMEDIATE')
    row = db.execute("SELECT version FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()
    task_operations.check_snapshot(db, uid, guard, row['version'] if row else 0, ApiError)
    if confirmable:
        db.execute('INSERT INTO decomposition_proposals VALUES(?,?,?,?,?,0)',
                   (response['requestId'], uid, task_id, guard['version'],
                    json.dumps(dict(result, contract_version=version))))
    model_experiment.accept(db, exposure, status)
    return response


def _apply(db, uid, body, version, snapshot, ApiError):
    task_id = body['taskId']
    result = task_operations.claim_proposal(db, uid, body['requestId'], snapshot['version'],
                                            ApiError, task_id=task_id)
    if result.get('contract_version', '0.1') != version:
        raise ApiError(409, '拆解协议不匹配，请重新预览')
    task = task_steps.actionable(snapshot['value'], task_id, ApiError)
    steps = task_steps.index_steps(task, ApiError)
    pending = [key for key, step in steps.items() if step['status'] != 'completed']
    if pending != body.get('replaceStepIds', []):
        raise ApiError(409, '将被替换的步骤不一致，请重新预览并确认')
    try:
        validate_model_draft(result)
    except (ValueError, TypeError, KeyError):
        raise ApiError(409, '拆解方案已失效，请重新预览') from None
    if result['status'] == 'needs_clarification' or (result['status'] == 'no_split' and not pending):
        raise ApiError(409, '此建议不能替换步骤，请重新预览')
    items = result['plan']['subtasks']
    # A confirmed no_split always represents one remaining action, even for a repeated deliverable.
    matches = task_steps.completed_matches(task, items) if result['status'] == 'ready_to_plan' else {}
    task_steps.apply_remaining(task, items, matches)


_ROUTES = {'/api/decomposition/proposals': 'proposalRequest',
           '/api/decomposition/apply': 'applyRequest',
           '/api/decomposition/steps/status': 'stepStatusRequest'}


def route(handler, db, user_id, path, body, ApiError):
    kind = _ROUTES.get(path)
    if not kind or handler.command != 'POST':
        return False
    version = '0.2' if kind == 'stepStatusRequest' else body.get('contract_version', '0.1')
    if version not in ('0.1', '0.2') or not _VALIDATORS[version, kind].is_valid(body):
        raise ApiError(400, '拆解请求格式不正确，请检查任务、版本和步骤')
    if kind == 'proposalRequest':
        response = _preview(db, user_id, body, version, ApiError)
    else:
        expected = body if version == '0.2' else None
        with task_operations.task_write(handler, db, user_id, ApiError, expected=expected) as response:
            if kind == 'stepStatusRequest':
                task = task_steps.actionable(response['value'], body['taskId'], ApiError)
                task_steps.set_status(task, body['stepId'], body['status'], ApiError)
            else:
                _apply(db, user_id, body, version, response, ApiError)
    handler.reply(200, response)
    return True
