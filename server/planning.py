"""Backend planning transport; both modes use the existing planning 2.0 model."""
import json
import os
if __package__:
    from .runtime_environment import model_env_path, stub_model
else:
    from runtime_environment import model_env_path, stub_model
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.model_queue import ACTIVE as _ACTIVE, WAIT_ERROR
from server import operations
from ddl_text.adapters import AgentError
from ddl_text.codex_client import live_options
from server import model_experiment
from task_planning import planning_harness
from task_planning.scheduling import build_proposal, rank_tasks

MAX_BYTES = 2_000_000
ESTIMATION_UNAVAILABLE = '自动估时暂不可用，请填写预计用时或稍后重试'


def validate_availability(value, ApiError):
    try:
        start = datetime.strptime(value['startTime'], '%H:%M')
        end = datetime.strptime(value['endTime'], '%H:%M')
        days = value['weekdays']
        if (start >= end or not isinstance(days, list) or not days
                or any(type(day) is not int or day not in range(7) for day in days)
                or len(set(days)) != len(days)):
            raise ValueError()
        return dict(startTime=start.strftime('%H:%M'), endTime=end.strftime('%H:%M'), weekdays=days)
    except (TypeError, ValueError, KeyError):
        raise ApiError(400, '可用时间格式不正确') from None


def priority_explanations(request, estimates):
    """Expose the existing scheduler's ranking factors without changing its decisions."""
    ranked, _ = rank_tasks(request, estimates)
    labels = ('截止前可用时间不足', '截止前余量极小', '截止前余量偏紧', '截止前余量较充足')
    return [dict(taskId=item['task']['id'], rank=index, level=item['level'],
                 availableMinutes=round(item['capacity']), estimatedMinutes=round(item['estimate']),
                 slackMinutes=round(item['slack']),
                 reason=(f"{labels[item['level']]}：截止前剩余可用约 {round(item['capacity'])} 分钟，"
                         f"还需安排 {round(item['estimate'])} 分钟。同等风险时先看截止时间，再看任务优先级。"))
            for index, item in enumerate(ranked, 1)]


def plan(request, ApiError):
    """Shared model admission, with no implicit paid retries."""
    confirmed = planning_harness.confirmed_estimates(request['tasks'])
    if len(confirmed) == len(request['tasks']):
        request['requestedAt'] = datetime.now(timezone(timedelta(hours=8))).isoformat()
        return planning_harness.build_proposal(request, confirmed)
    if not _ACTIVE.acquire():
        raise ApiError(503, WAIT_ERROR)
    try:
        request['requestedAt'] = datetime.now(timezone(timedelta(hours=8))).isoformat()
        local = stub_model()
        if local:
            return planning_harness.generate(request, local.options, client=local)
        endpoint = os.environ.get('HARNESS_URL')
        if endpoint:
            headers = {'Content-Type': 'application/json'}
            if os.environ.get('HARNESS_TOKEN'):
                headers['Authorization'] = 'Bearer ' + os.environ['HARNESS_TOKEN']
            # The bridge needs no calendar data. Always place blocks here, even when
            # every task was unknown and a bridge happens to return its own blocks.
            unknown = [t for t in request['tasks'] if t['id'] not in confirmed]
            try:
                remote = dict(planning_harness.estimation_request(request, unknown),
                              schemaVersion='2.0', estimatesOnly=True)
                req = Request(endpoint, json.dumps(remote).encode(), headers)
                with operations.span('model_call', 'planning.harness'), urlopen(req, timeout=25) as response:
                    raw = response.read(MAX_BYTES + 1)
                    if len(raw) > MAX_BYTES:
                        raise ValueError('oversized response')
                    result = json.loads(raw)
                    predicted = planning_harness.validate_estimates(result, unknown)
                    return build_proposal(request, {**confirmed, **predicted})
            except HTTPError as error:
                error.close()
                # Older bridges report provider outages (including timeouts) as 502.
                if error.code in (401, 402, 403, 408, 429) or 500 <= error.code < 600:
                    raise ApiError(503, ESTIMATION_UNAVAILABLE) from None
                raise ApiError(502, '规划服务拒绝了请求，任务未修改') from None
            except (OSError, HTTPException):
                raise ApiError(503, ESTIMATION_UNAVAILABLE) from None
            except Exception:
                raise ApiError(502, '规划服务返回无效结果，任务未修改') from None
        try:
            options = model_experiment.options(live_options(model_env_path(ROOT)))
            # Keep the same provider requirement as the standalone planning service.
            if options['provider'] != 'qiniu' or not options['key'].strip():
                raise ValueError('Qiniu credential required')
        except (OSError, ValueError, TypeError, KeyError):
            raise ApiError(503, '自动估时尚未配置，请先填写预计用时或联系管理员') from None
        try:
            client = model_experiment.direct_client(options)
            if client is not None:
                return planning_harness.generate(request, options, client=client)
            with operations.span('model_call','planning.harness'):
                return planning_harness.generate(request, options)
        except (OSError, HTTPException):
            raise ApiError(503, ESTIMATION_UNAVAILABLE) from None
        except AgentError as error:
            if error.code in ('agent_unavailable', 'agent_timeout'):
                raise ApiError(503, ESTIMATION_UNAVAILABLE) from None
            raise ApiError(502, '规划模型返回无效结果，任务未修改') from None
        except Exception:
            raise ApiError(502, '规划模型处理失败，任务未修改') from None
    finally:
        _ACTIVE.release()
