"""Authenticated recognition transport and transactional candidate resolution."""
from contextlib import nullcontext
import hashlib
import json
import os
if __package__:
    from . import task_operations, usage
    from .runtime_environment import model_env_path
    from .text_contract import validate_request, validate_result
else:
    import task_operations
    import usage
    from runtime_environment import model_env_path
    from text_contract import validate_request, validate_result
import secrets
import re
from datetime import datetime, timezone, timedelta, date
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# dev:api launches server/app.py from frontend/, not from the repository root.
# The same absolute import path is inherited by Windows spawn workers.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.model_queue import ACTIVE as _ACTIVE, WAIT_ERROR, cancel_if
from server import operations, event_store
from server import recognition_diagnostics as diagnostics
from server import mail_history
from ddl_text.codex_client import live_options
from server import model_experiment
from contracts.mail_import import is_import as is_mail_import
from contracts.public_import import SOURCES as PUBLIC_SOURCES
from ddl_text.config import Settings
from ddl_text.extraction import ExtractionAdapter
from ddl_text.pipeline import process_request
from ddl_text.provider import make_client
from ddl_text.policy_version import text_policy_manifest, COMPONENTS, ROOT as POLICY_ROOT

_EXECUTION = threading.local()
_POLICY_COMPONENTS = {name:hashlib.sha256((POLICY_ROOT/name).read_text(encoding='utf-8-sig').replace('\r\n','\n').replace('\r','\n').encode()).hexdigest()
                      for name in COMPONENTS}


def recognize(request, ApiError, *, on_admitted=None, deadline=None):
    """Queue model admission across accounts, features and transports."""
    _EXECUTION.policy = None
    with cancel_if(lambda: time.monotonic() >= deadline) if deadline is not None else nullcontext():
        acquired = _ACTIVE.acquire(durable=on_admitted is not None)
    if not acquired:
        error=ApiError(503, WAIT_ERROR)
        error.code, error.diagnostic='agent_unavailable','model_busy'
        raise error
    try:
        if on_admitted is not None: on_admitted()
        mail = any(is_mail_import(r) for r in request['records'])
        endpoint = None if mail else os.environ.get('TEXT_HARNESS_URL')
        if endpoint:
            headers = {'Content-Type': 'application/json'}
            if os.environ.get('TEXT_HARNESS_TOKEN'):
                headers['Authorization'] = 'Bearer ' + os.environ['TEXT_HARNESS_TOKEN']
            try:
                with operations.span('model_call','recognition.harness'),urlopen(Request(endpoint, json.dumps(request).encode(), headers), timeout=95) as response:
                    return json.loads(response.read(2000000))
            except HTTPError as error:
                busy = error.code == 503
                diagnostics.event('harness',http_status=error.code,status='failed')
                error.close()
                failure=ApiError(503 if busy else 502,'文本识别服务调用失败')
                failure.code, failure.diagnostic='agent_unavailable','model_busy' if busy else 'model_unavailable'
                raise failure from None
            except Exception as cause:
                from ddl_text import diagnostics as trace
                from urllib.error import URLError
                reason = ('model_timeout' if isinstance(cause,TimeoutError) or isinstance(cause,URLError) and isinstance(cause.reason,TimeoutError)
                    else 'provider_response' if isinstance(cause,(ValueError,UnicodeError))
                    else 'model_unavailable' if isinstance(cause,(OSError,URLError)) else 'internal_error')
                trace.failure(cause,stage='harness',reason=reason)
                failure=ApiError(502,'文本识别服务调用失败')
                failure.code='invalid_agent_output' if reason=='provider_response' else 'agent_timeout' if reason=='model_timeout' else 'agent_unavailable'
                failure.diagnostic=reason
                raise failure from None
        try:
            options = live_options(model_env_path(ROOT))
            if mail and options['provider'] != 'qiniu':
                raise ValueError('mail requires qiniu')
            if not mail:
                options = model_experiment.options(options)
            if not options['key'].strip():
                raise ValueError('missing credential')
            adapter = ExtractionAdapter(operations.observe_chat(make_client(options)))
            settings = Settings(mode='real', model=options['model'], endpoint=options['endpoint'],
                                timeout_seconds=90, max_retries=0,
                                thinking_mode='disabled' if options['model'].startswith('deepseek/') else None)
        except (OSError, ValueError, TypeError, KeyError):
            error = ApiError(503, '文本识别配置不可用，请检查当前环境的模型配置文件或环境变量中的模型配置与密钥')
            error.code = 'model_configuration'
            raise error from None
        try:
            policy = text_policy_manifest(settings,provider='qiniu' if options['provider']=='qiniu' else 'codex')
            if policy['components'] != _POLICY_COMPONENTS:
                raise ValueError('policy_changed_after_startup')
        except (OSError,ValueError,KeyError,TypeError):
            error=ApiError(503,'识别规则与当前进程不一致，请重启后端后重试')
            error.code, error.diagnostic='agent_unavailable','recognition_rules'
            raise error from None
        _EXECUTION.policy = policy
        diagnostics.event('configuration',model=settings.model,provider=options['provider'],
                          timeout_seconds=settings.timeout_seconds,policy_version=policy['version'])
        try:
            budget = 90 if deadline is None else max(0, deadline - time.monotonic())
            return process_request(request, adapter, settings, budget_seconds=budget, diagnostic_event=diagnostics.event)
        except Exception as cause:
            from ddl_text import diagnostics as trace
            trace.failure(cause, stage='text_server')
            error = ApiError(502, '识别程序发生内部异常，请反馈诊断编号')
            error.code, error.diagnostic = 'agent_unavailable', 'internal_error'
            raise error from None
    finally:
        _ACTIVE.release()


def initialize(db):
    usage.initialize(db)
    event_store.initialize(db)
    db.executescript('''
    CREATE TABLE IF NOT EXISTS recognition_batches(user_id TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, request TEXT NOT NULL, result TEXT NOT NULL, demo INTEGER NOT NULL, attempt_id TEXT, PRIMARY KEY(user_id,request_id));
    CREATE TABLE IF NOT EXISTS recognition_candidates(id TEXT PRIMARY KEY,user_id TEXT NOT NULL,request_id TEXT NOT NULL,candidate TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',version INTEGER NOT NULL DEFAULT 1,resolution TEXT);
    CREATE INDEX IF NOT EXISTS recognition_candidates_request_owner ON recognition_candidates(request_id,user_id);
    CREATE TABLE IF NOT EXISTS recognition_import_records(user_id TEXT NOT NULL,request_id TEXT NOT NULL,import_id TEXT NOT NULL,created_at TEXT NOT NULL,source TEXT NOT NULL,archived INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(user_id,request_id));
    CREATE TABLE IF NOT EXISTS recognition_record_policies(user_id TEXT NOT NULL,request_id TEXT NOT NULL,input_id TEXT NOT NULL,policy TEXT,PRIMARY KEY(user_id,request_id,input_id));
    ''')
    if not db.execute("SELECT 1 FROM pragma_table_info('recognition_candidates') WHERE name='feedback_receipt'").fetchone():
        db.execute('ALTER TABLE recognition_candidates ADD COLUMN feedback_receipt TEXT')
    db.execute('CREATE INDEX IF NOT EXISTS recognition_feedback_receipt ON recognition_candidates(user_id,feedback_receipt) WHERE feedback_receipt IS NOT NULL')
    if not db.execute("SELECT 1 FROM pragma_table_info('recognition_batches') WHERE name='attempt_id'").fetchone():
        db.execute('ALTER TABLE recognition_batches ADD COLUMN attempt_id TEXT')
    mail_history.initialize(db)

def was_automatically_withdrawn(candidate):
    """A first system withdrawal or history-only migration is replaceable on reprocessing."""
    if candidate['state']!='ignored' or candidate['version']!=2: return False
    try:
        resolution=json.loads(candidate['resolution'] or '{}')
        return isinstance(resolution,dict) and resolution.get('action') in ('submission_policy_completed', 'legacy_history_only')
    except (ValueError,TypeError): return False


def was_auto_applied(resolution):
    try:
        value=json.loads(resolution or '{}')
        return isinstance(value,dict) and value.get('auto_apply') is True
    except ValueError:
        return False


def batches(db,uid):
    result=[]
    # Ownership comes from complete receipts, before history deduplication and
    # pagination. A hidden/recovered sync failure is still managed by that sync.
    sync_requests=set()
    if db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='source_sync_runs'").fetchone():
        for row in db.execute('SELECT snapshot FROM source_sync_runs WHERE user_id=?',(uid,)):
            sync_requests.update(item['request_id'] for item in json.loads(row['snapshot'])['records'])
        sync_requests.update(row['request_id'] for row in db.execute('''SELECT i.request_id FROM recognition_import_records i
            JOIN source_sync_runs r ON r.user_id=i.user_id AND r.run_id=i.import_id WHERE i.user_id=?''',(uid,)))
    # A raw mail batch may still be needed for evidence or a retry even when
    # its trial was never confirmed or its check had nothing to report.
    visible = """FROM recognition_batches b
        LEFT JOIN recognition_import_records m USING(user_id,request_id)
        LEFT JOIN mail_import_members h USING(user_id,request_id)
        LEFT JOIN mail_import_runs r ON r.user_id=h.user_id AND r.import_id=h.import_id"""
    owner = """WHERE b.user_id=? AND coalesce(m.archived,0)=0
        AND (h.request_id IS NULL OR r.archived=0)"""
    # Keep candidate order within each batch without a query for every receipt.
    by_request = {}
    for candidate in db.execute(f"""SELECT c.request_id,c.id,c.candidate,c.state,c.version,c.resolution
            {visible} JOIN recognition_candidates c ON c.user_id=b.user_id AND c.request_id=b.request_id
            {owner} ORDER BY c.rowid""", (uid,)):
        by_request.setdefault(candidate['request_id'], []).append(dict(
            id=candidate['id'], candidate=json.loads(candidate['candidate']), state=candidate['state'],
            version=candidate['version'], autoApplied=was_auto_applied(candidate['resolution'])))
    for row in db.execute(f'''SELECT b.request_id,b.request,b.result,b.demo,b.attempt_id,
            m.import_id AS original_import_id,m.created_at,m.source AS import_source,
            r.import_id,r.imported_at,r.run,r.account_id,r.address,r.unbound
        {visible} {owner} ORDER BY b.rowid DESC''',(uid,)):
        items = by_request.pop(row['request_id'], [])
        request, output = json.loads(row['request']), json.loads(row['result'])
        omitted={}
        if request.get('contract_version')=='0.4':
            import teaching
            model_classified = output.get('classification_mode') in teaching.CLASSIFICATION_MODES
            output = teaching.submission.project_result(db,uid,row['request_id'],teaching.result_view(request,output))
            output['errors'] = [teaching.diagnostics.bind(db,uid,row['request_id'],e,attempt_id=row['attempt_id']) for e in output['errors']]
            cards = {c['candidate_id']: c for c in output['tasks']}
            # History-filtered pending proposals leave the active review view;
            # saved model runs and already applied/ignored user decisions remain.
            items=[item for item in items if item['state']!='pending' or item['candidate']['candidate_id'] in cards]
            for item in items:
                # Refresh the read-only presentation of existing results while
                # preserving storage IDs, review state and user resolutions.
                # Stored cards also carry user-decision guards from reprocessing.
                card=dict(cards.get(item['candidate']['candidate_id'],item['candidate']))
                if model_classified:
                    for field in ('notice_type','needs_review','review_reasons'):
                        card[field]=item['candidate'][field]
                item['candidate'] = teaching.submission.decorate(db,uid,row['request_id'],card)
            request = teaching.request_view(request)
            omitted=omitted_teaching_attachments(db,uid,request)
        elif request.get('contract_version') == '0.2':
            request.pop('mail_source', None)
            output['errors'] = [diagnostics.bind(db,uid,row['request_id'],e,attempt_id=row['attempt_id']) for e in output['errors']]
        sync_managed = row['request_id'] in sync_requests
        if row['run']:
            history = mail_history.fields(row)
        else:
            teaching_source = (sync_managed or row['import_source'] == '教学网'
                               or any(r.get('platform') == 'teaching_web' for r in request.get('records', [])))
            kind = 'teaching' if teaching_source else 'text'
            if row['import_source'] == '公开活动' or row['import_source'] in PUBLIC_SOURCES.values():
                kind = 'public'
            history = dict(importId=row['original_import_id'] or row['request_id'], importedAt=row['created_at'],
                           importSource=row['import_source'], importKind=kind)
        result.append(dict(request=request, result=output, demo=bool(row['demo']), items=items,
                           sourceSyncManaged=sync_managed, **history))
        if omitted: result[-1]['omittedAttachments']=omitted
    result.extend(mail_history.extra_batches(db, uid))
    return result

def due(value):
    if value is None: return None
    if not isinstance(value,dict) or value.get('precision') not in ['date','datetime']: raise ValueError()
    if not isinstance(value.get('date'),str) or not re.fullmatch(r'\d{4}-\d\d-\d\d',value['date']): raise ValueError()
    date.fromisoformat(value['date'])
    if value['precision']=='datetime':
        if not isinstance(value.get('time'),str) or not re.fullmatch(r'\d\d:\d\d',value['time']): raise ValueError()
        datetime.strptime(value['time'],'%H:%M')
        return dict(date=value['date'],precision='datetime',time=value['time'])
    return dict(date=value['date'],precision='date')

def can_auto_apply(candidate, request, demo=False):
    teaching_source=request.get('contract_version')=='0.4'
    if request.get('contract_version')=='0.4':
        import teaching
        request=teaching.request_view(request)
    source=next((r for r in request['records'] if r['input_id']==candidate['input_id']),None)
    d=candidate['deadline']
    valid_due=(d['kind']=='deadline' and (d['status']=='explicit' or teaching_source and d['status']=='inferred')
               and d['precision'] in ('date','datetime') and bool(d['value'])) or (d['status']=='not_provided' and d['value'] is None)
    if valid_due and d['precision']=='datetime':
        stamp=datetime.fromisoformat(d['value'].replace('Z','+00:00'))
        valid_due=stamp.second==0 and stamp.microsecond==0
    return bool(not demo and source and source['platform'] in ('teaching_web','wechat')
                and candidate['notice_type']=='create' and not candidate['needs_review']
                and not candidate['review_reasons'] and valid_due)

def require_unarchived_import(db, uid, request_id, ApiError):
    if db.execute('SELECT 1 FROM recognition_import_records WHERE user_id=? AND request_id=? AND archived=1',
                  (uid,request_id)).fetchone():
        raise ApiError(409,'该导入已归档')


def process_batch(db, uid, request, ApiError, *, retry=False, demo=False, before_save=None, on_admitted=None,
                  mail_publish=None, mail_original=None, mail_source=None, mail_wait=None, mail_recognize=None):
    """Share validation, idempotency and candidate persistence with durable text jobs."""
    previous=None
    if demo:
        fixture=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-contract-v0.2.json').read_text(encoding='utf-8'))
        request=fixture['request'];request['request_id']='demo:text-contract:0.2'
        result=fixture['expected'];result['request_id']=request['request_id']
    try: validate_request(request)
    except (ValueError,TypeError,KeyError): raise ApiError(400,'识别请求不符合 v0.2 契约')
    if mail_publish is None and any(is_mail_import(r) for r in request['records']):
        raise ApiError(409,'邮箱识别由邮箱导入流程管理')
    def unmanaged_guard():
        if retry: require_unarchived_import(db,uid,request['request_id'],ApiError)
        if before_save is None and db.execute("SELECT name FROM sqlite_master WHERE name='text_import_jobs'").fetchone():
            if db.execute('SELECT 1 FROM text_import_jobs WHERE user_id=? AND request_id=?',(uid,request['request_id'])).fetchone():
                raise ApiError(409,'此文本导入由后台处理，请通过导入记录查看或重试')
    unmanaged_guard()
    fingerprint=hashlib.sha256(json.dumps(request,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    row=db.execute('SELECT * FROM recognition_batches WHERE user_id=? AND request_id=?',(uid,request['request_id'])).fetchone()
    if row:
        if row['fingerprint']!=fingerprint: raise ApiError(409,'同一 request_id 不能用于不同输入')
        previous=json.loads(row['result'])
        if not retry or row['demo'] or previous['status'] in ('success','no_tasks'):
            return previous
    extraction_request=request
    if previous:
        completed={r['input_id'] for r in previous['record_results'] if r['status']!='failed'}
        extraction_request=dict(request,records=[r for r in request['records'] if r['input_id'] not in completed])
    capture = diagnostics.capture(db,uid,request['request_id']) if not demo and extraction_request['records'] else nullcontext(None)
    exposure = None
    with capture as attempt:
        if not demo:
            if not request['records']:
                result=dict(contract_version='0.2',request_id=request['request_id'],status='no_tasks',record_results=[],tasks=[],errors=[])
            else:
                _EXECUTION.policy = None
                if mail_publish is not None:
                    result = (mail_recognize or recognize)(extraction_request, ApiError, on_admitted=on_admitted)
                else:
                    result, exposure = model_experiment.run(db,uid,'text',recognize,extraction_request,ApiError,**(dict(on_admitted=on_admitted) if on_admitted is not None else {}))
                result=diagnostics.stamp(result)
        policy = getattr(_EXECUTION,'policy',None) if not demo and extraction_request['records'] else None
        try:
            result=validate_result(extraction_request,result)
            new_tasks=list(result['tasks'])
            if previous:
                # Keep successful candidates and their confirmation state; only replace failures.
                retried={r['input_id'] for r in extraction_request['records']}
                if not result['record_results']:
                    raise ValueError('retry envelope failed')
                outcomes={r['input_id']:r for r in previous['record_results'] if r['input_id'] not in retried}
                outcomes.update({r['input_id']:r for r in result['record_results']})
                result['record_results']=[outcomes[r['input_id']] for r in request['records']]
                result['tasks']=previous['tasks']+new_tasks
                failures=sum(r['status']=='failed' for r in result['record_results'])
                result['status']=('failed' if failures==len(request['records']) else 'partial_success') if failures else ('success' if result['tasks'] else 'no_tasks')
                result=validate_result(request,result)
        except (ValueError,TypeError,KeyError):
            error = ApiError(502,'文本识别结果不符合 v0.2 契约，未保存候选')
            error.code = 'invalid_agent_output'
            raise error from None
        attempt_id = attempt['attempt_id'] if attempt else None
        if mail_wait is not None: mail_wait()
        db.execute('BEGIN IMMEDIATE')
        unmanaged_guard()
        if before_save is not None: before_save(db)
        row=db.execute('SELECT fingerprint,result FROM recognition_batches WHERE user_id=? AND request_id=?',(uid,request['request_id'])).fetchone()
        if row:
            if row['fingerprint']!=fingerprint: raise ApiError(409,'请求内容冲突')
            # Another request may have finished during the model call. Never overwrite it.
            if previous is not None and json.loads(row['result'])==previous:
                model_experiment.accept(db,exposure,result['status'])
                db.execute('UPDATE recognition_batches SET result=?,attempt_id=? WHERE user_id=? AND request_id=?',(json.dumps(result),attempt_id,uid,request['request_id']))
                for c in new_tasks: db.execute('INSERT INTO recognition_candidates(id,user_id,request_id,candidate,feedback_receipt) VALUES(?,?,?,?,?)',(secrets.token_hex(16),uid,request['request_id'],json.dumps(c),exposure))
                for record in extraction_request['records']:
                    db.execute('INSERT INTO recognition_record_policies VALUES(?,?,?,?) ON CONFLICT(user_id,request_id,input_id) DO UPDATE SET policy=excluded.policy',
                        (uid,request['request_id'],record['input_id'],json.dumps(policy) if policy is not None else None))
        else:
            model_experiment.accept(db,exposure,result['status'])
            db.execute('INSERT OR IGNORE INTO recognition_import_records VALUES(?,?,?,?,?,0)',(uid,request['request_id'],request['request_id'],datetime.now(timezone.utc).isoformat(),''))
            saved = dict(request, mail_original=mail_original) if mail_original is not None else request
            if mail_source is not None and result['tasks']:
                saved = dict(saved, mail_source=mail_source)
            db.execute('INSERT INTO recognition_batches VALUES(?,?,?,?,?,?,?)',(uid,request['request_id'],fingerprint,json.dumps(saved),json.dumps(result),int(demo),attempt_id))
            for c in result['tasks']: db.execute('INSERT INTO recognition_candidates(id,user_id,request_id,candidate,feedback_receipt) VALUES(?,?,?,?,?)',(secrets.token_hex(16),uid,request['request_id'],json.dumps(c),exposure))
            for record in request['records']:
                db.execute('INSERT INTO recognition_record_policies VALUES(?,?,?,?)',
                    (uid,request['request_id'],record['input_id'],json.dumps(policy) if policy is not None else None))
        if mail_publish is not None:
            mail_publish(db, request, result)
        elif not demo:
            publish_results(db, uid, request, ApiError)
    return result


def omitted_teaching_attachments(db, uid, view):
    """Show captured attachments omitted from the saved model input."""
    source=db.execute('SELECT request FROM teaching_sources WHERE user_id=? AND request_id=?',
                      (uid,view['request_id'])).fetchone()
    if not source:
        return {}
    original={entry['record']['input_id']:entry['record']['references']
              for entry in json.loads(source['request'])['records']}
    result={}
    for record in view['records']:
        references=record['upstream_hints']['references']
        included={ref['ref_id'] for ref in references}
        omitted=[dict(ref_id=ref['ref_id'],kind=ref['kind'],label=ref['label'],excluded=True)
                 for ref in original.get(record['input_id'],[])
                 if ref['kind'] in ('attachment','content_image') and ref['ref_id'] not in included]
        if omitted: result[record['input_id']]=omitted
    return result


def route(handler,db,uid,path,body,ApiError):
    if not path.startswith('/api/recognition/'): return False
    if path=='/api/recognition/course-context' and handler.command=='POST':
        if set(body)!={'request_id'} or not isinstance(body['request_id'],str) or not 1<=len(body['request_id'])<=256:
            raise ApiError(400,'请提供教学网识别的 request_id')
        row=db.execute('SELECT request FROM recognition_batches WHERE user_id=? AND request_id=?',
                       (uid,body['request_id'])).fetchone()
        if not row: raise ApiError(404,'识别记录不存在')
        request=json.loads(row['request'])
        if request.get('contract_version')!='0.4': raise ApiError(400,'该导入不是教学网识别')
        records=[]
        for entry in request['records']:
            r=entry['record']; context=r.get('course_context')
            refs={ref['ref_id']:ref for ref in r['references']}
            records.append(dict(input_id=r['input_id'],context=context,
                passages=[dict(doc,text=refs[doc['ref_id']]['text'],read_state=refs[doc['ref_id']]['read_state'])
                          for doc in (context or {}).get('documents',[])]))
        handler.reply(200,dict(contract_version='course-context/0.1',request_id=body['request_id'],records=records));return True
    if path=='/api/recognition/diagnostics' and handler.command=='POST':
        if not diagnostics.detailed(): raise ApiError(404,'接口不存在')
        if set(body)=={'diagnostic_id'} and isinstance(body['diagnostic_id'],str) and re.fullmatch(r'[0-9a-f]{24}',body['diagnostic_id']):
            handler.reply(200,dict(attempts=diagnostics.lookup(db,uid,body['diagnostic_id'])));return True
        if set(body)!={'request_id'} or not isinstance(body['request_id'],str) or len(body['request_id'])>256:
            raise ApiError(400,'请提供本次导入的 request_id')
        handler.reply(200,dict(attempts=diagnostics.attempts(db,uid,body['request_id'])));return True
    if path=='/api/recognition/task-evidence' and handler.command=='POST':
        workspace=db.execute('SELECT value FROM workspace WHERE user_id=? AND name="tasks"',(uid,)).fetchone()
        task=next((t for t in json.loads(workspace['value'] if workspace else '[]') if t.get('id')==body.get('task_id')),None)
        if task is None: raise ApiError(404,'任务不存在')
        evidence=[]
        for history in task.get('recognitionHistory',[]):
            candidate=db.execute('SELECT candidate,request_id FROM recognition_candidates WHERE id=? AND user_id=?',(history.get('storageId'),uid)).fetchone()
            if not candidate: continue
            batch=db.execute('SELECT request FROM recognition_batches WHERE user_id=? AND request_id=?',(uid,candidate['request_id'])).fetchone()
            if not batch: continue
            item=json.loads(candidate['candidate'])
            request=json.loads(batch['request'])
            attachments=[]
            native=request.get('contract_version')=='0.4'
            if native:
                import teaching
                entry=next((e for e in request['records'] if e['record']['input_id']==item.get('input_id')),None)
                if entry is not None:
                    if 'page_attachments' not in entry or any(link['url'] is None for link in entry['page_attachments']):
                        # A pre-upgrade result can share its snapshot with the refreshed link index.
                        current=db.execute('SELECT request FROM teaching_sources WHERE user_id=? AND request_id=? AND input_id=?',
                            (uid,candidate['request_id'],item['input_id'])).fetchone()
                        if current: entry=json.loads(current['request'])['records'][0]
                    attachments=entry.get('page_attachments', [dict(label=r['label'],url=None)
                        for r in entry['record']['references'] if r['kind'] in teaching.teaching_platform.FILE_KINDS])
                request=teaching.request_view(request)
            record=next((r for r in request.get('records',[]) if r.get('input_id')==item.get('input_id')),{})
            original = request.get('mail_original', record.get('text','')) if is_mail_import(record) else record.get('text','')
            entry=dict(action=history.get('action'),attachments=attachments,quotes=item.get('evidence',[]),basis=item.get('deadline',{}).get('basis'),sources=item.get('sources',[]),original=original,sourceUrl=record.get('source_url'),sourceLabel=record.get('source_label'),platform=record.get('platform'))
            if native and record.get('upstream_hints'):
                hints=record['upstream_hints']
                entry['sourceEvidence']=dict(course_context=hints.get('course_context'),references=[
                    dict(ref) if ref['kind']=='course_context' else {key:ref[key] for key in ('ref_id','kind','label','read_state')}
                    for ref in hints['references']
                ]+omitted_teaching_attachments(db,uid,request).get(record['input_id'],[]))
            evidence.append(entry)
        handler.reply(200,dict(evidence=evidence));return True
    if path=='/api/recognition/imports' and handler.command=='POST':
        ids=body.get('request_ids')
        if not isinstance(ids,list) or not 1<=len(ids)<=1000 or any(not isinstance(r,str) or not 1<=len(r)<=500 for r in ids): raise ApiError(400,'导入批次格式不正确')
        import_id=body.get('import_id');source=body.get('source');created=body.get('created_at')
        if not isinstance(import_id,str) or not 1<=len(import_id)<=200 or not isinstance(source,str) or not 1<=len(source)<=100: raise ApiError(400,'导入信息格式不正确')
        try:
            if not isinstance(created,str) or len(created)>50 or datetime.fromisoformat(created.replace('Z','+00:00')).tzinfo is None: raise ValueError()
        except (ValueError,TypeError): raise ApiError(400,'导入时间格式不正确')
        for request_id in ids:
            db.execute('INSERT INTO recognition_import_records VALUES(?,?,?,?,?,0) ON CONFLICT(user_id,request_id) DO UPDATE SET import_id=excluded.import_id,created_at=excluded.created_at,source=excluded.source,archived=0',(uid,request_id,import_id,created,source))
        handler.reply(200,dict(saved=True));return True
    if path=='/api/recognition/imports/archive' and handler.command=='POST':
        ids=body.get('request_ids')
        if not isinstance(ids,list) or not ids or any(not isinstance(r,str) or not 1<=len(r)<=500 for r in ids): raise ApiError(400,'导入批次格式不正确')
        db.execute('BEGIN IMMEDIATE')
        archived_mail = mail_history.archive(db, uid, ids)
        if len(ids)>1000 and set(ids) != archived_mail:
            raise ApiError(400,'导入批次格式不正确')
        for request_id in ids:
            if request_id in archived_mail:
                continue
            job = db.execute('SELECT state,created_at FROM text_import_jobs WHERE user_id=? AND request_id=?',
                             (uid,request_id)).fetchone()
            if job and job['state'] in ('queued','recognizing'):
                raise ApiError(409,'请等识别完成或停止后再归档')
            if not job and not db.execute('SELECT 1 FROM recognition_batches WHERE user_id=? AND request_id=?',
                                         (uid,request_id)).fetchone():
                raise ApiError(404,'导入记录不存在')
            # Keep deduplication and created tasks intact; hide the archived batch.
            db.execute('INSERT INTO recognition_import_records VALUES(?,?,?,?,?,1) ON CONFLICT(user_id,request_id) DO UPDATE SET archived=1',(uid,request_id,request_id,job['created_at'] if job else datetime.now(timezone.utc).isoformat(),''))
            db.execute('UPDATE recognition_candidates SET state="ignored",version=version+1 WHERE user_id=? AND request_id=? AND state="pending"',(uid,request_id))
        handler.reply(200,batches(db,uid));return True
    if path=='/api/recognition/batches' and handler.command=='GET':
        if not db.in_transaction: db.execute('BEGIN')
        handler.reply(200,batches(db,uid));return True
    if path in ['/api/recognition/batches','/api/recognition/retry'] and handler.command=='POST' and body.get('contract_version')=='teaching-run/0.1':
        import teaching
        retry = path.endswith('/retry')
        def guard(conn): require_unarchived_import(conn,uid,body['request_id'],ApiError)
        teaching.run(db,uid,body,retry,ApiError,guard=guard if retry else None)
        handler.reply(200,batches(db,uid));return True
    if path in ['/api/recognition/batches','/api/recognition/retry','/api/recognition/demo'] and handler.command=='POST':
        demo=path.endswith('/demo')
        retry=path.endswith('/retry')
        process_batch(db,uid,body,ApiError,retry=retry,demo=demo)
        handler.reply(200,batches(db,uid));return True
    if path.startswith('/api/recognition/candidates/') and path.endswith('/resolve') and handler.command=='POST':
        from urllib.parse import unquote
        cid=unquote(path.split('/')[-2])
        db.execute('BEGIN IMMEDIATE')
        operation=body.get('operation')
        if operation is not None:
            intent=task_operations.review_request(operation,uid,cid,body,ApiError)
            replayed=task_operations.acknowledged(db,uid,operation,ApiError)
            if not replayed:
                resolve_candidate(db,uid,cid,{key:value for key,value in body.items() if key!='operation'},ApiError,intent=intent)
                task_operations.record(db,uid,operation,task_operations.workspace(db,uid)['version'],ApiError)
            handler.reply(200,dict(operationId=operation['id'],replayed=replayed,**task_operations.snapshot(db,uid,[operation])));return True
        resolve_candidate(db,uid,cid,body,ApiError)
        handler.reply(200,dict(batches=batches(db,uid)));return True
    raise ApiError(404,'识别接口不存在')


def candidate_draft(candidate, record, source=None):
    deadline = candidate['deadline']
    attendance = bool(re.search(r'参加|出席|观看|考试|考核|讲座|讲坛|沙龙', candidate['title']))
    schedule_change = candidate['notice_type'] in ('postpone', 'update')
    event = deadline['kind'] == 'reference' and (schedule_change or attendance and not re.search(
        r'报名|提交|申请|截止', candidate['title'] + (deadline.get('raw') or '')))
    if 'role' in deadline:
        event = deadline['role'] == 'event_start'
    if deadline.get('range_end'):
        event = True
    when = None
    if (deadline['status'] in ('explicit', 'inferred') and deadline['value']
            and (deadline['kind'] == 'deadline' or event and deadline['kind'] == 'reference')):
        if deadline['precision'] == 'date':
            when = dict(date=deadline['value'], precision='date')
        elif deadline['precision'] == 'datetime':
            stamp = datetime.fromisoformat(deadline['value'].replace('Z', '+00:00')).astimezone(ZoneInfo(record.get('timezone') or deadline.get('timezone') or 'Asia/Shanghai'))
            when = dict(date=stamp.date().isoformat(), time=stamp.strftime('%H:%M'), precision='datetime')
    description = candidate['description'] or ''
    source_range = None
    if event and when and deadline.get('range_end'):
        zone = record.get('timezone') or deadline.get('timezone') or 'Asia/Shanghai'
        start, end = deadline['value'], deadline['range_end']
        source_range = dict(start=start, end=end, precision=deadline['precision'], timezone=zone)
        if deadline['precision'] == 'datetime':
            first, last = (datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(ZoneInfo(zone))
                           for value in (start, end))
            start = first.strftime('%Y-%m-%d %H:%M')
            end = last.strftime('%H:%M' if first.date() == last.date() else '%Y-%m-%d %H:%M')
        description = (description + '\n时段：' + start + '–' + end).strip()
    if record.get('source_url') and (source == '一句话添加' or record.get('platform') == 'manual'):
        description = (description + '\n链接：' + record['source_url']).strip()
    settings = record.get('quick_settings', {}) if record.get('platform') == 'manual' else {}
    if 'when' in settings:
        when = settings['when']
    elif when is None and deadline['status'] == 'not_provided' and settings.get('default_date'):
        when = dict(date=settings['default_date'], precision='date')
    course = settings.get('course', candidate['course_or_project'] or settings.get('default_course'))
    draft = dict(title=candidate['title'], description=description, course=course, due=when,
                 content_type=candidate.get('content_type', 'task') if candidate['notice_type'] == 'create' else 'notice')
    return draft, source_range


def publish_results(db, uid, request, ApiError, *, source=None, candidate_id=None, mail_plan=None):
    """Materialize new items in the recognition transaction, preserving prior decisions."""
    assignment = None
    request_version = request.get('contract_version')
    if request_version == '0.4':
        import teaching
        state = teaching.submission.for_request(db, uid, request['request_id'])
        # An explicit user reopen is a user decision. Background writes and startup
        # migrations must respect the live submission latch in this transaction.
        if candidate_id is None and state and (state['review_pending'] or state['state'] == 'submitted'):
            return set()
        if candidate_id is None and teaching.teaching_identity.ambiguous_legacy_assignment(db, uid, request['request_id'], state):
            return set()
        if not db.execute('SELECT 1 FROM teaching_submission_requests WHERE user_id=? AND account=? AND request_id=?',
                          (uid, teaching.submission.controls.current_account(db, uid), request['request_id'])).fetchone():
            return set()
        if len(request['records']) == 1:
            entry = request['records'][0]
            if entry.get('platform_item', {}).get('kind') in teaching.teaching_identity.ASSIGNMENT_KINDS:
                assignment = request
        request = teaching.request_view(request)
    records = {r['input_id']: r for r in request['records']}
    rows = db.execute("""SELECT id,version,candidate,request_id FROM recognition_candidates
        WHERE user_id=? AND request_id=? AND state='pending' AND (? IS NULL OR id=?)""",
        (uid, request['request_id'], candidate_id, candidate_id)).fetchall()
    added = set()
    publication_cache = event_store.PublicationCache() if len(rows) > 1 else None
    for row in rows:
        candidate = json.loads(row['candidate'])
        record = records[candidate['input_id']]
        draft, source_range = candidate_draft(candidate, record, source)
        operation = dict(action='create', draft=draft)
        if assignment:
            # Legacy split results retain their evidence, never pick one by position.
            if candidate['candidate_id'] not in ('platform-assignment', candidate['input_id'] + ':assignment'):
                continue
            draft['content_type'] = 'task'
            operation = teaching.teaching_identity.assignment_publication(db, uid, assignment, row['id'], draft)
            if operation is None:
                continue
        mail_fields = None
        if mail_plan is not None:
            mail_fields = mail_plan(candidate, draft)
            if mail_fields is None:
                resolve_candidate(db, uid, row['id'], dict(action='ignore', version=row['version']), ApiError)
                continue
        created = resolve_candidate(
            db, uid, row['id'], dict(operation, version=row['version'], auto_apply=True),
            ApiError, direct_add=True, source_range=source_range, source=source,
            source_zone=record.get('timezone') or candidate['deadline'].get('timezone'),
            request_version=request_version, record=record if request_version == '0.3.1' else None,
            mail_fields=mail_fields, mail_plan=mail_plan, publication_cache=publication_cache)
        if created:
            added.add(row['id'])
    return added


def current_legacy_task(candidate, record, now):
    deadline = candidate['deadline']
    if (candidate['notice_type'] != 'create' or candidate.get('content_type', 'task') != 'task'
            or candidate.get('needs_review') or deadline['kind'] != 'deadline'
            or deadline['status'] != 'explicit' or not deadline.get('value')):
        return False
    try:
        if deadline['precision'] == 'date':
            zone = ZoneInfo(record.get('timezone') or deadline.get('timezone') or 'Asia/Shanghai')
            return date.fromisoformat(deadline['value']) >= now.astimezone(zone).date()
        if deadline['precision'] == 'datetime':
            when = datetime.fromisoformat(deadline['value'].replace('Z', '+00:00'))
            return when.tzinfo is not None and when >= now
    except (ValueError, ZoneInfoNotFoundError):
        pass
    return False


def publish_legacy_pending(db, ApiError):
    if not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    batches = db.execute("""SELECT b.user_id,b.request,b.result FROM recognition_batches b
        WHERE b.demo=0 AND EXISTS (SELECT 1 FROM recognition_candidates c
            WHERE c.user_id=b.user_id AND c.request_id=b.request_id AND c.state='pending')
        AND NOT EXISTS (SELECT 1 FROM recognition_import_records r
            WHERE r.user_id=b.user_id AND r.request_id=b.request_id AND r.archived=1)""").fetchall()
    now = datetime.now(timezone.utc)
    for batch in batches:
        # Some older workspaces already contain a linked task (including recycled
        # tasks) even though its candidate was left pending. Keep the user's copy.
        request = json.loads(batch['request'])
        request_id = request['request_id']
        workspace = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (batch['user_id'],)).fetchone()
        for task in json.loads(workspace['value']) if workspace else []:
            for entry in task.get('recognitionHistory', []):
                if entry.get('storageId') and entry.get('requestId') in (None, request_id):
                    db.execute("""UPDATE recognition_candidates SET state='applied',version=version+1,resolution=?
                        WHERE user_id=? AND request_id=? AND id=? AND state='pending'""",
                        (json.dumps(dict(action=entry.get('action', 'create'))), batch['user_id'], request_id, entry['storageId']))
        records = request['records']
        visible = None
        if request.get('contract_version') == '0.4':
            import teaching
            records = teaching.request_view(request)['records']
            visible = {c['candidate_id'] for c in teaching.result_view(request, json.loads(batch['result']))['tasks']}
            # A retired snapshot or disconnected account cannot establish that an
            # old assignment is still actionable under today's submission state.
            cred = db.execute('SELECT username FROM source_credentials WHERE user_id=?',(batch['user_id'],)).fetchone()
            if not cred or not db.execute("""SELECT 1 FROM teaching_sources
                    WHERE user_id=? AND account=? AND request_id=?""",
                    (batch['user_id'], teaching.account(cred[0]), request_id)).fetchone():
                visible = set()
            else:
                state = teaching.submission.for_request(db, batch['user_id'], request_id)
                if teaching.submission.skip_model(state) or teaching.submission.review_reason(state):
                    visible = set()
        by_id = {r['input_id']: r for r in records}
        for row in db.execute("""SELECT id,candidate FROM recognition_candidates
                WHERE user_id=? AND request_id=? AND state='pending'""", (batch['user_id'], request_id)).fetchall():
            card = json.loads(row['candidate'])
            if ((visible is not None and card['candidate_id'] not in visible)
                    or not current_legacy_task(card, by_id[card['input_id']], now)):
                db.execute("UPDATE recognition_candidates SET state='ignored',version=version+1,resolution=? WHERE id=?",
                           (json.dumps(dict(action='legacy_history_only')), row['id']))
        publish_results(db, batch['user_id'], request, ApiError)


def resolve_candidate(db, uid, cid, body, ApiError, *, intent=None, direct_add=False, source_range=None, record_usage=True,
                      source=None, source_zone=None, request_version=None, record=None, mail_fields=None,
                      mail_plan=None, publication_cache=None):
    """Resolve in the caller transaction for HTTP, background sync and reprocessing."""
    import submission_runtime
    row=db.execute('SELECT * FROM recognition_candidates WHERE id=? AND user_id=?',(cid,uid)).fetchone()
    if not row: raise ApiError(404,'候选不存在')
    if intent is not None and (row['version']!=intent['expectedCandidateVersion'] or
            row['state']!=('ignored' if intent['action']=='reopen' else 'pending')):
        raise ApiError(409,'候选已变化，请重新核对；本地操作仍保留')
    canonical=json.dumps(body,sort_keys=True)
    action=body.get('action')
    if 'complete' in body and (type(body['complete']) is not bool or action!='create' or body.get('auto_apply') is True or body.get('reviewed') is not True):
        raise ApiError(400,'完成操作需要用户主动确认新增任务')
    if action=='reopen':
        if body.get('version')!=row['version']: raise ApiError(409,'候选已变化，请刷新')
        if row['state']!='ignored': raise ApiError(409,'只有不加入任务的候选可以撤回')
        batch = db.execute('SELECT request,demo FROM recognition_batches WHERE user_id=? AND request_id=?',
                           (uid, row['request_id'])).fetchone()
        request = json.loads(batch['request'])
        db.execute('UPDATE recognition_candidates SET state="pending",version=version+1,resolution=NULL WHERE id=?',(cid,))
        if any(is_mail_import(r) for r in request.get('records', [])):
            import mail_reuse
            mail_reuse.reopen(db, uid, request, cid, ApiError)
            return
        # Persist the manual pause before the candidate can become a task. Its
        # version also lets older reopened rows recover the pause after restart.
        submission_runtime.refresh_request(db,uid,row['request_id'],reopened_candidate_id=cid)
        if not batch['demo']:
            publish_results(db, uid, request, ApiError, candidate_id=cid)
        return
    if row['state']!='pending':
        # Old clients can acknowledge a task already saved by this recognition transaction.
        if (row['state'] == 'applied' and row['resolution'] and
                body == dict(action='create', auto_apply=True, version=row['version'] - 1)
                and json.loads(row['resolution']).get('auto_apply') is True):
            return
        if row['resolution']!=canonical: raise ApiError(409,'候选已处理，不能用不同操作重复确认')
        return
    if body.get('version')!=row['version']: raise ApiError(409,'候选已变化，请刷新')
    c=json.loads(row['candidate'])
    if action not in ['create','update','postpone','cancel','ignore']: raise ApiError(400,'请选择明确操作')
    auto=not direct_add and body.get('auto_apply') is True
    if auto:
        d=c['deadline']
        batch=db.execute('SELECT demo,request FROM recognition_batches WHERE user_id=? AND request_id=?',(uid,row['request_id'])).fetchone()
        request = json.loads(batch['request'])
        request_version = request.get('contract_version')
        if request_version == '0.4':
            import teaching
            teaching.submission.guard_auto_apply(db,uid,row['request_id'],ApiError)
            teaching.resolve_snapshot(db,uid,row['request_id'],ApiError)
            teaching.teaching_identity.protect_source_changes(db,uid,row['request_id'],[c])
        if action!='create' or not can_auto_apply(c,request,batch['demo']):
            raise ApiError(400,'此候选需要人工处理，不能自动加入日程')
    if action=='ignore':
        db.execute("UPDATE recognition_candidates SET state='ignored',version=version+1,resolution=? WHERE id=?", (canonical, cid))
        return False
    if not auto and not direct_add and body.get('reviewed') is not True: raise ApiError(400,'请先核对证据与变更')
    if not direct_add and c['notice_type']!='uncertain' and action!=c['notice_type']: raise ApiError(400,'操作与通知类型不符')
    created = False
    with task_operations.task_write(db, uid, ApiError, record_usage=record_usage) as (snapshot, previous):
        if not auto and not direct_add and body.get('tasks_version') != snapshot['version']:
            raise ApiError(409,'任务已变化，请刷新后重新核对')
        tasks = snapshot['value']
        target=next((t for t in tasks if t['id']==body.get('target_id')),None)
        if action!='create' and not target: raise ApiError(400,'请选择当前账号的目标任务')
        if action=='create' and body.get('target_id'): raise ApiError(400,'新增任务不能带目标 ID')
        if intent is not None and action!='create':
            if target.get('recycleBin') or target.get('status')=='cancelled' or task_operations.target_snapshot(target)!=intent['expectedTarget']:
                raise ApiError(409,'目标任务已变化，请重新核对；本地操作仍保留')
        if intent is not None and action=='create' and (
                any(task['id']==intent['newTaskId'] for task in tasks) or
                db.execute("SELECT 1 FROM event_decisions WHERE user_id=? AND other=? AND action IN ('merge','auto')",
                           (uid, intent['newTaskId'])).fetchone()):
            raise ApiError(409,'新增任务编号已存在，请重新核对')
        draft=body.get('draft',{})
        if auto:
            automatic_due=None
            # can_auto_apply above has already checked source type, routing,
            # review guards and date precision, including course-derived dates.
            if d['status'] in ('explicit','inferred'):
                value=d['value']
                if d['precision']=='datetime':
                    local=datetime.fromisoformat(value.replace('Z','+00:00')).astimezone(timezone(timedelta(hours=8)))
                    automatic_due=dict(date=local.date().isoformat(),precision='datetime',time=local.strftime('%H:%M'))
                else: automatic_due=dict(date=value,precision='date')
            draft=dict(title=c['title'],description=c['description'],course=c['course_or_project'],due=automatic_due)
        if action!='cancel':
            if not isinstance(draft.get('title'),str) or not draft['title'].strip() or not isinstance(draft.get('description'),str): raise ApiError(400,'请填写有效任务内容')
            course=draft.get('course',c['course_or_project'])
            if course is not None and not isinstance(course,str): raise ApiError(400,'课程或项目格式不正确')
            course=course.strip() or None if isinstance(course,str) else None
            try: confirmed_due=due(draft.get('due'))
            except (ValueError,KeyError,TypeError): raise ApiError(400,'截止日期格式不正确')
            if action=='postpone' and confirmed_due is None: raise ApiError(400,'延期必须明确新的截止日期')
            content_type=draft.get('content_type', c.get('content_type', 'task'))
            if content_type not in ('task','notice'): raise ApiError(400,'内容类型必须是任务或通知')
            if action=='create':
                platform=c['sources'][0]['platform']
                source=source or {'teaching_web':'教学网','wechat':'微信','manual':'一句话添加'}.get(platform,c['sources'][0]['label'] or '文本识别')
                target=dict(id=intent['newTaskId'] if intent is not None else secrets.token_hex(16),title=draft['title'].strip(),description=draft['description'],due=confirmed_due,category='个人事务',course=c['course_or_project'],priority='medium',status='not_started',source=source,subtasks=[],plans=[],createdAt=intent.get('createdAt',datetime.now(timezone.utc).isoformat()) if intent is not None else datetime.now(timezone.utc).isoformat())
                if source_zone:
                    target['timeZone'] = source_zone
                if source_range:
                    target['sourceTimeRange'] = source_range
                target['course']=course
                target['category']='课程作业' if course else '个人事务'
                target['content_type']=content_type
                if content_type=='notice': target['planningExcluded']=True
            elif action=='postpone': target['due']=confirmed_due
            else:
                target.update(title=draft['title'].strip(),description=draft['description'],due=confirmed_due)
                target['content_type']=content_type
                if 'course' in draft: target['course']=course
            if action=='create' or (action=='update' and c['prerequisites']):
                target['sourceRequirements']=c['prerequisites']
        else: target['status']='cancelled'
        if body.get('complete') is True:
            target['status']='completed'
            target['completedAt']=intent['completedAt'] if intent is not None else datetime.now(usage.TZ).date().isoformat()
        if mail_fields:
            target.update(mail_fields)
        entry = dict(storageId=cid, requestId=row['request_id'], candidateId=c['candidate_id'], action=action)
        from teaching_identity import CHANGED_SOURCE_REVIEW, GRADEBOOK_REVIEW
        source_change = c['notice_type'] == 'uncertain' and any(
            reason in (CHANGED_SOURCE_REVIEW, GRADEBOOK_REVIEW) for reason in c.get('review_reasons', []))
        if direct_add and action == 'create' and (c['notice_type'] in ('update', 'postpone', 'cancel') or source_change):
            entry['noticeType'] = c['notice_type']
        target.setdefault('recognitionHistory', []).append(entry)
        same_assignment = direct_add and action == 'update' and 'source_draft' in body
        if same_assignment:
            event_store.remember_assignment_revision(db, uid, target['id'], body['source_draft'], c, entry)
        if action == 'create':
            incoming = target
            fact = event_store.recognized(db, uid, incoming, c, entry, record, request_version=request_version)
            if mail_plan is not None:
                mail_plan.mark_replay(fact)
            # A trial increments the candidate version before the student's first
            # selection. Only an explicit recovery from history must stay separate.
            first_publication = not mail_plan.reopen if mail_plan else row['version'] == 1
            target = event_store.publish(db, uid, tasks, incoming, fact,
                                         automatic=auto or (direct_add and first_publication),
                                         select=mail_plan.select if mail_plan else None, publication_cache=publication_cache)
            created = target is incoming
            if mail_plan is not None:
                mail_plan.link(incoming['id'], None if created else target['id'], draft, mail_fields)
    db.execute("UPDATE recognition_candidates SET state='applied',version=version+1,resolution=? WHERE id=?", (canonical, cid))
    submission_runtime.candidate_applied(db, uid, cid, target['id'], same_assignment=same_assignment)
    if action == 'create' and not created:
        # A new source must never grant auto-completion rights over the keeper.
        submission_runtime.manual_task_write(db, uid, tasks, previous=previous)
    return created
