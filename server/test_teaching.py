"""HTTP integration: captured v0.4 snapshot, recognition, cards, auto-apply and retries."""
from copy import deepcopy
import json
import os
import tempfile
import threading
import unittest
from http.cookiejar import CookieJar
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor
from unittest.mock import patch

import app
from auth_test_support import registration_payload
import teaching
from jsonschema import Draft202012Validator
from contracts.teaching_io import snapshot_digest
from ddl_text.config import Settings
from ddl_text.teaching_pipeline import process_teaching_request
from ddl_text.tests.test_teaching_pipeline import example, RecordClient
from ddl_text.tests.teaching_cases import empty_reply


class TeachingTitleMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_db = app.DB
        self.addCleanup(setattr, app, 'DB', self.old_db)
        app.DB = Path(self.tmp.name) / 'title-migration.sqlite3'
        app.initialize(recover=False)

    def legacy_batch(self, count=1, *, candidate_title=None, task_title=None):
        request, drafts = example(('explicit-complete',) * count)
        for key, value in drafts.items():
            draft = json.loads(value)
            draft['tasks'][0].update(title='通知 · 加入课程微信群', content_type='notice')
            drafts[key] = json.dumps(draft)
        trusted = {snapshot_digest(entry) for entry in request['records']}
        result = process_teaching_request(request, client=RecordClient(drafts), settings=Settings(),
                                         verified_snapshot_digests=trusted)
        teaching.validate_teaching_result(request, result, verified_snapshot_digests=trusted)
        self.assertEqual(result['status'], 'success', result)
        tasks = []
        with app.connection() as db:
            db.execute("DELETE FROM teaching_migrations WHERE name='original-platform-title-v2'")
            db.execute('INSERT INTO recognition_batches(user_id,request_id,fingerprint,request,result,demo) VALUES(?,?,?,?,?,0)',
                       ('synthetic', request['request_id'], 'synthetic', json.dumps(request), json.dumps(result)))
            for index, (entry, row) in enumerate(zip(request['records'], result['record_results'])):
                decision, = row['decisions']
                card = teaching.candidate_view(decision, entry, model_routing=True, single=True)
                card['title'] = candidate_title or decision['title']
                cid = 'legacy-' + str(index)
                db.execute('INSERT INTO recognition_candidates(id,user_id,request_id,candidate,state,resolution) VALUES(?,?,?,?,?,?)',
                           (cid, 'synthetic', request['request_id'], json.dumps(card), 'applied', '{"auto_apply":true}'))
                tasks.append(dict(id=cid, title=task_title or card['title'], source='教学网',
                                  recognitionHistory=[dict(storageId=cid)]))
            db.execute('INSERT INTO workspace VALUES(?,?,?,?)', ('synthetic', 'tasks', json.dumps(tasks), 7))

    def stored(self):
        with app.connection() as db:
            return {table: [dict(row) for row in db.execute('SELECT * FROM ' + table + ' ORDER BY rowid')]
                    for table in ('recognition_batches', 'recognition_candidates', 'workspace')}

    def test_initialize_preserves_valid_multirecord_batch(self):
        self.legacy_batch(2)
        before = self.stored()
        app.initialize()
        app.initialize()
        self.assertEqual(self.stored(), before)

    def test_historical_model_decisions_without_a_current_platform_binding_keep_their_titles(self):
        self.legacy_batch()
        before = self.stored()
        app.initialize()
        self.assertEqual(self.stored(), before)

    def test_initialize_preserves_user_edited_titles(self):
        self.legacy_batch(candidate_title='用户确认的标题', task_title='用户编辑的任务标题')
        before = self.stored()
        app.initialize()
        self.assertEqual(self.stored(), before)

    def test_initialize_preserves_user_edited_task_title(self):
        self.legacy_batch(task_title='用户编辑的任务标题')
        before = self.stored()
        app.initialize()
        after = self.stored()
        self.assertEqual(after['workspace'], before['workspace'])
        self.assertEqual(after['recognition_batches'], before['recognition_batches'])
        self.assertEqual(after['recognition_candidates'], before['recognition_candidates'])


class TeachingIntegrationTests(unittest.TestCase):
    def test_competing_stored_result_does_not_inherit_losing_attempt_diagnostics(self):
        import os
        from ddl_text.teaching_pipeline import _failure
        request,synced=self.capture(('explicit-complete',))
        rid=synced['requests'][0]['request_id'];body=dict(contract_version=teaching.RUN,request_id=rid)
        entered=False;attempt={}
        def model(current,ApiError,**kwargs):
            nonlocal entered
            if not entered:
                entered=True
                with app.connection() as other: teaching.run(other,self.uid,body,True,ApiError)
                return self.model(current,ApiError)
            result,policy=self.model(current,ApiError)
            result.update(status='failed',record_results=[_failure(current['records'][0],'agent_timeout',retryable=True,attempted=True)])
            return result,policy
        with patch.dict(os.environ,{'NIUMA_ENVIRONMENT':'test'}),patch.object(teaching,'recognize',side_effect=model),app.connection() as db:
            teaching.run(db,self.uid,body,True,app.ApiError,diagnostic_attempt=attempt)
            self.assertEqual(attempt,{})
            saved=json.loads(db.execute('SELECT result FROM recognition_batches WHERE request_id=?',(rid,)).fetchone()[0])
            self.assertEqual(saved['record_results'][0]['error']['code'],'agent_timeout')

    def test_batch_errors_bind_the_producing_attempt_not_the_latest(self):
        import os
        from ddl_text.teaching_pipeline import _failure
        entered=False
        def model(current,ApiError,**kwargs):
            nonlocal entered
            if not entered:
                entered=True
                result,policy=self.model(current,ApiError)
                result.update(status='failed',record_results=[_failure(current['records'][0],'invalid_agent_output',retryable=True,attempted=True)])
                return result,policy
            raise ValueError('later attempt outage')
        # The test environment issues its own session cookie; register under it.
        with patch.dict(os.environ,{'NIUMA_ENVIRONMENT':'test'}):
            self.assertEqual(self.call('/auth/register',dict(name='Synthetic',email='binding@example.test',password='Synthetic-password!'))[0],200)
            self.assertEqual(self.call('/sources/credentials',dict(username='synthetic-course-user',password='synthetic-password'))[0],200)
            with app.connection() as db: uid=db.execute("SELECT id FROM users WHERE email='binding@example.test'").fetchone()['id']
            _,synced=self.capture(('explicit-complete',))
            rid=synced['requests'][0]['request_id'];body=dict(contract_version=teaching.RUN,request_id=rid)
            with patch.object(teaching,'recognize',side_effect=model):
                status,out=self.call('/recognition/retry',body)
                self.assertEqual(status,200,out)
                batch=next(b for b in out if b['request']['request_id']==rid)
                self.assertTrue(batch['result']['errors'])
                # The second run fails and persists its own attempt; the stored result keeps the first.
                # A server-side failure is not malformed user input (HTTP 400).
                self.assertEqual(self.call('/recognition/retry',body)[0],500)
            with app.connection() as db:
                history=teaching.diagnostics.attempts(db,uid,rid)
                later=next(a for a in history if any(e.get('exception_type')=='ValueError' for e in a['events']))
                db.execute("UPDATE recognition_attempt_diagnostics SET created_at='9999' WHERE id=?",(later['attempt_id'],))
            status,out=self.call('/recognition/batches')
            self.assertEqual(status,200)
            batch=next(b for b in out if b['request']['request_id']==rid)
            error=batch['result']['errors'][0]
            self.assertIn('diagnostics',error)
            self.assertIn('invalid_agent_output',error['diagnostics'])
            self.assertNotIn('ValueError',error['diagnostics'])

    def test_upgrade_keeps_old_changed_candidate_in_history_when_sync_skips(self):
        request, drafts = example(); self.drafts.update(drafts)
        with app.connection() as db:
            first_sync = teaching.register(db, self.uid, 'synthetic-course-user', [request])
        first = self.legacy_request(first_sync['requests'][0])['items'][0]
        self.assertEqual(self.call('/recognition/candidates/'+first['id']+'/resolve',
                                  dict(action='create', auto_apply=True, version=1))[0], 200)
        request['records'][0]['record']['text'] += ' Additional requirement.'
        with app.connection() as db:
            changed = teaching.register(db, self.uid, 'synthetic-course-user', [request])
        item = self.legacy_request(changed['requests'][0])['items'][0]
        # The deployed predecessor saved the guard, but retained create.
        legacy = dict(item['candidate'], notice_type='create')
        with app.connection() as db:
            db.execute('UPDATE recognition_candidates SET candidate=? WHERE id=?', (json.dumps(legacy), item['id']))
        app.initialize(recover=False)
        app.initialize(recover=False)  # Idempotent, including candidate version.
        with app.connection() as db:
            repeated = teaching.register(db, self.uid, 'synthetic-course-user', [request])
        self.assertEqual(repeated['requests'], [])
        batches = self.call('/recognition/batches')[1]
        current = next(c for b in batches for c in b['items'] if c['id'] == item['id'])
        self.assertEqual(current['candidate']['notice_type'], 'uncertain')
        self.assertEqual(current['state'], 'ignored')
        tasks = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual([task['content_type'] for task in tasks], ['task'])

    def test_changed_source_publishes_notices_without_overwriting_decisions(self):
        request,drafts=example();self.drafts.update(drafts)
        with app.connection() as db:sync=teaching.register(db,self.uid,'synthetic-course-user',[request])
        first=self.run_request(sync['requests'][0])['items'][0]
        status,out=self.call('/recognition/candidates/'+first['id']+'/resolve',dict(action='create',auto_apply=True,version=1))
        self.assertEqual(status,200,out)
        tasks=self.call('/workspace')[1]['tasks']['value']
        tasks[0].update(title='用户已修改的任务',status='completed',completedAt='2026-10-10')
        original=deepcopy(tasks[0])
        with app.connection() as db:
            db.execute('UPDATE workspace SET value=?,version=version+1 WHERE user_id=? AND name="tasks"',(json.dumps(tasks),self.uid))
            decision=dict(db.execute('SELECT state,version,resolution FROM recognition_candidates WHERE id=?',(first['id'],)).fetchone())
        for _ in range(2):
            request['records'][0]['record']['text']+=' 补充要求。'
            with app.connection() as db:sync=teaching.register(db,self.uid,'synthetic-course-user',[request])
            item=self.run_request(sync['requests'][0])['items'][0]
            self.assertEqual(item['candidate']['notice_type'],'uncertain')
            self.assertTrue(item['candidate']['needs_review'])
            saved=self.call('/workspace')[1]['tasks']
            self.assertEqual(saved['value'][0],original)
            self.assertEqual(saved['value'][-1]['content_type'],'notice')
            self.assertEqual(saved['value'][-1]['recognitionHistory'][0]['storageId'],item['id'])
            with app.connection() as db:
                self.assertEqual(dict(db.execute('SELECT state,version,resolution FROM recognition_candidates WHERE id=?',(first['id'],)).fetchone()),decision)

    def test_changed_source_never_auto_duplicates_prior_task_or_deleted_task(self):
        request,drafts=example();self.drafts.update(drafts)
        for version in range(3):
            request['records'][0]['record']['references'] = ([] if version!=1 else [dict(
                ref_id='file:extra',kind='content_image',label='Changed reference',read_state='unsupported',text=None)])
            with app.connection() as db: sync=teaching.register(db,self.uid,'synthetic-course-user',[request])
            item=self.run_request(sync['requests'][0])['items'][0]
            status,_=self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))
            self.assertEqual(status,200)
            self.assertEqual(sum(t['content_type']=='task' for t in self.call('/workspace')[1]['tasks']['value']),1 if version<2 else 0)
            if version==1:
                with app.connection() as db:db.execute('UPDATE workspace SET value=? WHERE user_id=? AND name="tasks"',('[]',self.uid))

    def test_test_environment_keeps_failure_diagnostics_after_retry_and_scopes_endpoint(self):
        from server import recognition_diagnostics as diagnostics
        import os
        with patch.dict(os.environ,{'NIUMA_ENVIRONMENT':'test'}):
            self.assertEqual(self.call('/auth/login',dict(email='teaching@example.test',password='Synthetic-password!'))[0],200)
            with app.connection() as db:
                with diagnostics.capture(db,self.uid,'synthetic:failed'):
                    diagnostics.event('result',code='invalid_agent_output',schema={'schema_path':'properties/tasks/items/required','rule':'required'})
                with diagnostics.capture(db,self.uid,'synthetic:failed'):diagnostics.event('result',status='success')
            status,out=self.call('/recognition/diagnostics',dict(request_id='synthetic:failed'))
            self.assertEqual(status,200);self.assertEqual(len(out['attempts']),2)
            self.assertEqual(out['attempts'][1]['events'][0]['code'],'invalid_agent_output')
            with app.connection() as db:self.assertEqual(diagnostics.attempts(db,'other-user','synthetic:failed'),[])
        with patch.dict(os.environ,{'NIUMA_ENVIRONMENT':'production'}):
            self.assertEqual(self.call('/auth/login',dict(email='teaching@example.test',password='Synthetic-password!'))[0],200)
            self.assertEqual(self.call('/recognition/diagnostics',dict(request_id='synthetic:failed'))[0],404)

    def test_one_teaching_sync_assigns_each_notice_to_its_own_random_model_result(self):
        from server import model_experiment, operations

        _,sync=self.capture(('explicit-complete','explicit-complete'))
        fixture_model=self.model
        base=dict(provider='qiniu',key='synthetic',model='test-baseline',endpoint='https://api.qnaigc.com/v1')
        alternate='google/gemini-3.1-flash-lite'
        selected=[]

        def observed(request, error):
            selected.append(model_experiment.options(base)['model'])
            operations.emit('model_call')
            return fixture_model(request,error)

        config=dict(NIUMA_EXPERIMENT_ID='teaching-synthetic',NIUMA_EXPERIMENT_SALT='synthetic'*5,
                    NIUMA_EXPERIMENT_B_KEY='synthetic',NIUMA_EXPERIMENT_B_MODEL=alternate,
                    NIUMA_EXPERIMENT_B_ENDPOINT=base['endpoint'],NIUMA_EXPERIMENT_ALL_ACCOUNTS='1',
                    NIUMA_EXPERIMENT_RANDOMIZE_RESULTS='1')
        with patch.dict(os.environ,config), patch.object(self,'model',side_effect=observed), \
                patch.object(model_experiment.secrets,'randbelow',side_effect=[0,1]):
            prompt='/usage/model-experiment/prompt'
            first=self.run_request(sync['requests'][0])['items'][0]
            self.assertIsNone(self.call(prompt,{})[1]['result'])
            second=self.run_request(sync['requests'][1])['items'][0]
            self.assertEqual(selected,[base['model'],alternate])
            self.assertEqual(second['state'],'applied')
            # Even-numbered results that still need review must not claim an invitation.
            with app.connection() as db:
                db.execute("UPDATE recognition_candidates SET state='pending' WHERE id=?", (second['id'],))
            self.assertIsNone(self.call(prompt,{})[1]['result'])
            with app.connection() as db:
                db.execute("UPDATE recognition_candidates SET state='applied' WHERE id=?", (second['id'],))
            preview=self.call(prompt,{})[1]['result']
            self.assertEqual(preview['ordinal'],2)
            self.assertEqual([card['title'] for card in preview['preview']],[second['candidate']['title']])
            candidates=[first,second]
            self.assertIsNone(self.call(prompt,{})[1]['result'])
            receipts=[]
            for candidate,score in zip(candidates,[3,5]):
                path='/usage/model-experiment?candidate='+candidate['id']
                result=self.call(path)[1]['result']
                receipts.append(result['id'])
                self.assertEqual(self.call('/usage/model-experiment',{'id':result['id'],'score':score})[0],200)
            self.assertEqual(len(set(receipts)),2)
            with operations.connection(app.DB) as db:
                rows=db.execute('SELECT arm,model,score FROM model_exposures ORDER BY ordinal')
                self.assertEqual([tuple(row) for row in rows],[('A',base['model'],3),('B',alternate,5)])

    def test_shared_notices_and_tasks_auto_apply_through_same_workspace(self):
        cases=json.loads((Path(__file__).parents[1]/'contracts/examples/teaching-content-types-v04.json').read_text(encoding='utf-8'))['cases']
        expected=[]
        for case in cases:
            request=case['request'];record=request['records'][0]['record']
            self.drafts[record['input_id']]=json.dumps(case['draft'])
            with app.connection() as db:sync=teaching.register(db,self.uid,'synthetic-course-user',[request])
            batch=self.run_request(sync['requests'][0])
            for item,draft in zip(batch['items'],case['draft']['tasks']):
                self.assertEqual(item['candidate']['content_type'],draft['content_type'])
                self.assertFalse(item['candidate']['needs_review'])
                status,out=self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))
                self.assertEqual(status,200,out)
                expected.append((draft['title'],draft['content_type']))
        saved=self.call('/workspace')[1]['tasks']['value']
        self.assertEqual([(t['title'],t['content_type']) for t in saved],expected)
        for task in saved:
            if task['title']=='选课结果公示':
                self.assertEqual(task['due'],dict(date='2026-10-20',time='18:00',precision='datetime'))
            else:self.assertIsNone(task['due'])
            if task['content_type']=='notice':self.assertTrue(task['planningExcluded'])
        evidence=self.call('/recognition/task-evidence',dict(task_id=saved[0]['id']))[1]
        self.assertIn('理教408',json.dumps(evidence,ensure_ascii=False))

    def test_real_synthetic_model_results_replay_through_http_and_workspace(self):
        fixtures=json.loads((Path(__file__).parents[1]/'contracts/examples/teaching-model-routing-v04-cases.json').read_text(encoding='utf-8'))['cases']
        added=0
        for case in fixtures:
            with self.subTest(case=case['name']):
                with app.connection() as db:sync=teaching.register(db,self.uid,'synthetic-course-user',[case['request']])
                view=sync['requests'][0]
                with app.connection() as db:request=teaching.resolve_snapshot(db,self.uid,view['request_id'],app.ApiError)
                result=deepcopy(case['expected']);result['request_id']=request['request_id']
                row=result['record_results'][0];row['snapshot_id']=request['records'][0]['record']['snapshot_id']
                for d in row['decisions']:d['pair']['record']=deepcopy(request['records'][0]['record'])
                with patch.object(teaching,'recognize',return_value=(result,dict(version=result['policy_version']))):
                    status,batches=self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=view['request_id']))
                self.assertEqual(status,200,batches)
                batch=next(b for b in batches if b['request']['request_id']==view['request_id'])
                route=case['expected_classification']['recommendation']
                if route in ('filtered','no_tasks'):
                    self.assertFalse(batch['items']);self.assertFalse(batch['result']['errors'])
                else:
                    item=batch['items'][0]
                    self.assertEqual(item['candidate']['needs_review'],route=='candidate')
                    status,_=self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))
                    self.assertEqual(status,200)
                    added+=1
        self.assertEqual(len(self.call('/workspace')[1]['tasks']['value']),added)

    def test_partial_model_task_auto_applies_while_candidate_and_filtered_remain_distinct(self):
        request,drafts=example(('explicit-complete',)*3)
        for entry,route in zip(request['records'],('task','candidate','filtered')):
            record=entry['record'];record['body_status']='partial'
            task=json.loads(drafts[record['input_id']])['tasks'][0]
            task.update(recommendation=route,reason='' if route=='task' else '缺少最终截止更正。' if route=='candidate' else '历史作业已失效。')
            drafts[record['input_id']]=json.dumps(dict(tasks=[task]))
        self.drafts.update(drafts)
        with app.connection() as db:sync=teaching.register(db,self.uid,'synthetic-course-user',[request])
        for view,route in zip(sync['requests'],('task','candidate','filtered')):
            batch=self.run_request(view)
            if route=='filtered':
                self.assertFalse(batch['items'])
                self.assertTrue(batch['result']['record_results'][0]['warnings'])
                continue
            item=batch['items'][0]
            self.assertEqual(item['candidate']['needs_review'],route=='candidate')
            status,_=self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))
            self.assertEqual(status,200)
        self.assertEqual(len(self.call('/workspace')[1]['tasks']['value']),2)

    def test_partial_non_action_stays_out_of_review_and_failure_retry(self):
        request,drafts=example();record=request['records'][0]['record']
        record.update(text='10月9日上午课程暂停一次。',body_status='partial')
        self.drafts[record['input_id']]=empty_reply(record)
        with app.connection() as db:sync=teaching.register(db,self.uid,'synthetic-course-user',[request])
        batch=self.run_request(sync['requests'][0])
        self.assertFalse(batch['items'])
        self.assertFalse(batch['result']['errors'])
        self.assertEqual(batch['result']['status'],'no_tasks')

    def test_teaching_task_evidence_survives_import_grouping_and_archive(self):
        capture=self.native_capture('active')
        view=self.sync_native(capture)['requests'][0]
        item=self.run_request(view)['items'][0]
        self.assertEqual(self.call('/recognition/imports',dict(import_id='teaching-import',created_at='2026-10-10T02:00:00Z',source='教学网',request_ids=[view['request_id']]))[0],200)
        batch=self.call('/recognition/batches')[1][0]
        self.assertEqual((batch['importKind'],batch['importId']),('teaching','teaching-import'))
        self.assertNotIn('importMail',batch)
        self.assertEqual(self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))[0],200)
        task=self.call('/workspace')[1]['tasks']['value'][0]
        self.assertEqual(self.call('/recognition/imports/archive',dict(request_ids=[view['request_id']]))[0],200)
        status,out=self.call('/recognition/task-evidence',dict(task_id=task['id']))
        self.assertEqual(status,200)
        evidence=out['evidence'][0]
        entry=capture['request']['records'][0]
        self.assertEqual(evidence['original'],entry['record']['text'])
        self.assertEqual(evidence['sourceUrl'],entry['source']['url'])
        self.assertEqual(evidence['platform'],'teaching_web')

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.old_db=app.DB
        # Claim the fresh directory before creating crawler fixtures, so the
        # same integration fixture also works with managed test environments.
        app.runtime_environment.validate_storage(Path(self.tmp.name)/'test.sqlite3')
        # Crawler execution is mocked below; its availability check must not
        # depend on a developer's node_modules (the server CI does not install it).
        crawler=Path(self.tmp.name)/'crawler'
        (crawler/'node_modules'/'tsx').mkdir(parents=True)
        self.crawler_patch=patch.object(app.source_sync,'CRAWLER',crawler)
        self.crawler_patch.start();self.addCleanup(self.crawler_patch.stop)
        app.DB=Path(self.tmp.name)/'test.sqlite3'; app.initialize()
        self.server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}/api'
        self.client=build_opener(HTTPCookieProcessor(CookieJar()))
        self.assertEqual(self.call('/auth/register',dict(name='Synthetic',email='teaching@example.test',password='Synthetic-password!'))[0],200)
        self.assertEqual(self.call('/sources/credentials',dict(username='synthetic-course-user',password='synthetic-password'))[0],200)
        with app.connection() as db:self.uid=db.execute('SELECT id FROM users').fetchone()['id']
        self.drafts={}

    def tearDown(self):
        self.server.shutdown(); self.server.server_close();self.thread.join();app.DB=self.old_db;self.tmp.cleanup()

    def call(self,path,body=None,method=None):
        if path == '/auth/register':
            body = registration_payload(body, lambda request:self.call('/auth/email-code',request))
        req=Request(self.base+path, None if body is None else json.dumps(body).encode(), {'Content-Type':'application/json'}, method=method)
        try:
            with self.client.open(req,timeout=120) as response:return response.status,json.load(response)
        except HTTPError as response:return response.code,json.load(response)

    def capture(self,names):
        request,drafts=example(names);self.drafts.update(drafts)
        with patch.object(app.source_sync.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=json.dumps(request))):
            status,result=self.call('/sources/sync',dict(sources=['teaching_web']))
        self.assertEqual(status,200,result)
        return request,result

    def model(self,request,ApiError):
        # Includes spawn/import startup under parallel load on a 2-vCPU test host.
        # Production deadlines and dedicated timeout regressions stay unchanged.
        output=process_teaching_request(request,client=RecordClient(self.drafts),settings=Settings(timeout_seconds=30),
            verified_snapshot_digests={snapshot_digest(e) for e in request['records']})
        output['policy_version']='teaching-policy-v1:'+'0'*64
        return output,dict(version=output['policy_version'])

    def native_capture(self,state,when='2026-10-10T10:00:00+08:00'):
        request,drafts=example(); self.drafts.update(drafts)
        record=request['records'][0]['record'];record['collected_at']=when
        basis={'submitted':'review_submission_history_title','active':'active_assignment_page','unknown':'unknown'}[state]
        return dict(contract_version='teaching-capture/0.1',request=request,assignment=dict(
            state=state,basis=basis,course_id=record['course_id'],content_id=record['source_item_id']))

    def sync_native(self,capture):
        with patch.object(app.source_sync.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=json.dumps(capture))):
            status,result=self.call('/sources/sync',dict(sources=['teaching_web']))
        self.assertEqual(status,200,result)
        return result

    def test_native_repeat_never_creates_model_experiment_results(self):
        import os
        import recognition
        from server import operations
        capture = json.loads((Path(__file__).resolve().parents[1] /
                              'contracts/examples/teaching-platform-native.json').read_text())
        config = dict(NIUMA_EXPERIMENT_ID='test-native-no-model', NIUMA_EXPERIMENT_SALT='test'*10,
                      NIUMA_EXPERIMENT_B_MODEL='google/gemini-3.1-flash-lite',
                      NIUMA_EXPERIMENT_B_ENDPOINT='https://api.modelink.ai/v1',
                      NIUMA_EXPERIMENT_B_KEY='synthetic-b', NIUMA_EXPERIMENT_ACCOUNTS=self.uid)
        with patch.dict(os.environ, config), \
                patch.object(recognition._ACTIVE, 'acquire', side_effect=AssertionError('native path must not use model admission')), \
                patch.object(teaching, 'live_options', side_effect=AssertionError('native path must not load a model')):
            view, = self.sync_native(capture)['requests']
            status, batches = self.call('/recognition/retry', dict(contract_version=teaching.RUN, request_id=view['request_id']))
            self.assertEqual(status, 200, batches)
            saved = self.call('/workspace')[1]['tasks']
            self.assertEqual(len(saved['value']), 1)
            for _ in range(2):
                self.assertEqual(self.sync_native(capture)['requests'], [])
                self.assertEqual(self.call('/workspace')[1]['tasks'], saved)
                self.assertEqual(self.call('/usage/model-experiment')[1]['results'], [])
            with operations.connection(app.DB) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM model_exposures').fetchone()[0], 0)

    def test_native_assignment_displays_shared_teacher_text_once_and_keeps_raw_evidence(self):
        fixture = Path(__file__).resolve().parents[1] / 'contracts/examples/teaching-platform-native.json'
        request = json.loads(fixture.read_text())['request']
        entry, = request['records']
        record = entry['record']
        label = entry['source']['label']
        files = '已附加文件:\n实验说明.pdf\n(512 KB)'
        shared = '请完成实验并提交报告。\n教师要求在 12 月 1 日 23:59 前提交。'
        extra = '附上运行截图。\n到期日期：2026年12月2日 星期三 上午1:30'
        due = '2026-12-02T01:30:00+08:00'
        entry['platform_item']['due'] = due
        record['source_metadata_text'] = '平台到期时间：' + due
        for listing, detail, expected in [
            (files + '\n' + shared, shared + '\n' + extra, files + '\n' + shared + '\n' + extra),
            (files + '\n' + shared, shared, files + '\n' + shared),
            (shared + '\n' + extra, files + '\n' + shared, files + '\n' + shared + '\n' + extra),
            # Similar or apparently repeated instructions under different headings retain both contexts.
            ('第一次实验\n提交 A.zip', '第二次实验\n提交 B.zip', None),
            ('第一题\n上传报告\n第二题\n上传报告', '上传报告\n附运行截图', None),
        ]:
            with self.subTest(listing=listing, detail=detail):
                raw_detail = f'列表正文：{listing}\n\n作业详情：{detail}'
                record['text'] = label + '\n\n' + raw_detail
                result, manifest = teaching.recognize(request, app.ApiError)
                teaching.validate_current_result(request, result, manifest, app.ApiError)
                item, = teaching.result_view(request, result)['tasks']
                self.assertEqual(item['description'], expected if expected is not None else raw_detail)
                self.assertEqual(item['deadline']['value'], due)
                decision, = result['record_results'][0]['decisions']
                self.assertEqual(decision['pair']['record']['text'], label + '\n\n' + raw_detail)

    def test_existing_platform_fields_upgrade_in_place_without_overwriting_user_decisions(self):
        capture = json.loads((Path(__file__).parents[1] / 'contracts/examples/teaching-platform-native.json').read_text())
        entry, = capture['request']['records']
        raw = '列表正文：附实验说明.pdf\n请提交报告。\n\n作业详情：请提交报告。\n附上截图。'
        entry['record']['text'] = entry['source']['label'] + '\n' + raw
        notice = self.native_capture('unknown')
        notice['assignment'] = None
        e, = notice['request']['records']
        e['platform_item'] = dict(kind='announcement', due=None, submitted=False)
        e['source']['label'] = '课程分组安排'
        e['record'].update(text='课程分组安排\n明晚6:40-8:30为第一次小班课。', references=[],
                           published_at=dict(value='2026-09-15T13:00:00+08:00', basis='source'))
        with patch.object(teaching.teaching_platform, 'assignment_description', side_effect=lambda body: body), \
             patch.object(teaching.teaching_platform, 'body_deadline', return_value=teaching.teaching_platform.deadline()):
            for fixture in (capture, notice):
                view, = self.sync_native(fixture)['requests']
                status, batches = self.call('/recognition/retry', dict(contract_version=teaching.RUN, request_id=view['request_id']))
                self.assertEqual(status, 200, batches)
        with app.connection() as db:
            db.execute("DELETE FROM teaching_migrations WHERE name='platform-notice-time-and-detail-v1'")
            tasks, version = teaching.submission.controls.workspace(db, self.uid)
            lab, meeting = tasks
            self.assertEqual((lab['description'], meeting['due']), (raw, None))
            for change in ('manual', 'review', 'other-account', 'deleted', 'none'):
                with self.subTest(change=change):
                    db.execute('SAVEPOINT original')
                    if change == 'manual':
                        altered = deepcopy(tasks)
                        altered[0]['description'] = raw + ' 我的备注'
                        altered[1]['due'] = dict(date='2027-01-01', precision='date')
                        db.execute("UPDATE workspace SET value=? WHERE user_id=? AND name='tasks'", (json.dumps(altered), self.uid))
                    elif change == 'review':
                        db.execute('UPDATE teaching_submission_sources SET review_pending=1')
                    elif change == 'other-account':
                        db.execute("UPDATE source_credentials SET username='another-school-account'")
                    elif change == 'deleted':
                        db.execute("UPDATE workspace SET value='[]' WHERE user_id=? AND name='tasks'", (self.uid,))
                    before = teaching.submission.controls.workspace(db, self.uid)
                    teaching.upgrade_platform_fields(db)
                    after = teaching.submission.controls.workspace(db, self.uid)
                    if change == 'none':
                        fixed, new_version = after
                        self.assertEqual(new_version, version + 1)
                        self.assertEqual(fixed[0], dict(lab, description='附实验说明.pdf\n请提交报告。\n附上截图。'))
                        self.assertEqual(fixed[1], dict(meeting, due=dict(date='2026-09-16', time='18:40', precision='datetime')))
                    else:
                        self.assertEqual(before, after)
                    teaching.upgrade_platform_fields(db)
                    self.assertEqual(teaching.submission.controls.workspace(db, self.uid), after)
                    db.execute('ROLLBACK TO original')
                    db.execute('RELEASE original')

    def test_platform_assignment_without_model_is_idempotent_and_protects_user(self):
        import recognition
        fixture = Path(__file__).resolve().parents[1] / 'contracts/examples/teaching-platform-native.json'
        capture = json.loads(fixture.read_text())
        entry = capture['request']['records'][0]
        r = entry['record']
        view, = self.sync_native(capture)['requests']
        with patch.object(recognition._ACTIVE,'acquire',side_effect=AssertionError('unexpected model slot')):
            status, batches = self.call('/recognition/retry', dict(contract_version=teaching.RUN,request_id=view['request_id']))
        self.assertEqual(status,200,batches)
        item, = batches[0]['items']
        self.assertEqual(item['candidate']['title'],entry['source']['label'])
        self.assertEqual(item['candidate']['deadline']['value'],entry['platform_item']['due'])
        self.assertEqual(self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))[0],200)
        self.assertEqual(self.sync_native(capture)['requests'],[])
        self.assertEqual(len(self.call('/workspace')[1]['tasks']['value']),1)
        entry['platform_item']['due']='2026-12-03T01:30:00+08:00'
        r['source_metadata_text']='平台到期时间：'+entry['platform_item']['due']
        r['collected_at']='2026-11-02T10:00:00+08:00'
        changed, = self.sync_native(capture)['requests']
        status, batches=self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=changed['request_id']))
        self.assertEqual(status,200,batches)
        revised=next(b for b in batches if b['request']['request_id']==changed['request_id'])
        self.assertTrue(revised['items'][0]['candidate']['needs_review'])

        workspace = self.call('/workspace')[1]['tasks']
        self.assertEqual(len(workspace['value']), 1)
        self.assertEqual(self.call('/data/tasks', dict(workspace, value=[]), method='PUT')[0], 200)
        r['collected_at']='2026-11-03T10:00:00+08:00'
        r['text'] += '\n老师补充了材料格式。'
        changed, = self.sync_native(capture)['requests']
        self.assertEqual(self.call('/recognition/batches', dict(contract_version=teaching.RUN, request_id=changed['request_id']))[0], 200)
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], [])

    def test_structured_assignment_keeps_one_edited_task_through_sync_reprocessing_and_submission(self):
        import reprocessing
        capture = json.loads((teaching.ROOT/'contracts/examples/teaching-platform-native.json').read_text())
        entry, = capture['request']['records']
        record, platform = entry['record'], entry['platform_item']
        record['text'] += '\n另需阅读论文、参加答辩并上传材料。'

        def process():
            view, = self.sync_native(capture)['requests']
            status, batches = self.call('/recognition/retry', dict(contract_version=teaching.RUN, request_id=view['request_id']))
            self.assertEqual(status, 200, batches)

        process()
        saved = self.call('/workspace')[1]['tasks']
        original, = saved['value']
        task_id = original['id']
        self.assertIn('参加答辩', original['description'])
        original['title'] = '我修改的标题'
        self.assertEqual(self.call('/data/tasks', saved, method='PUT')[0], 200)
        platform['due'] = '2026-12-04T01:30:00+08:00'
        record.update(collected_at='2026-11-02T10:00:00+08:00', source_metadata_text='平台到期时间：'+platform['due'])
        process()
        latest, = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual((latest['id'], latest['title'], latest['due']['date']), (task_id, '我修改的标题', '2026-12-04'))
        evidence = self.call('/recognition/task-evidence', dict(task_id=task_id))[1]['evidence']
        self.assertEqual(evidence[-1]['original'], record['text'])
        self.assertEqual(self.sync_native(capture)['requests'], [])
        source = self.call('/recognition/reprocessing/sources')[1]['accounts'][0]
        status, run = self.call('/recognition/reprocessing/runs', dict(contract_version='reprocessing/0.1',
            operation_id='structured-assignment', source_account_id=source['source_account_id'], input_ids=[record['input_id']]))
        self.assertEqual(status, 202, run)
        self.assertTrue(reprocessing.wait_for_jobs(app.DB))
        self.assertEqual(self.call('/recognition/reprocessing/runs/'+run['run_id'])[1]['state'], 'succeeded')
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], [latest])

        platform.update(kind='listed_assignment', due=None)
        capture['assignment'].update(state='submitted', basis='review_submission_history_title')
        record['collected_at'] = '2026-11-03T10:00:00+08:00'
        self.sync_native(capture)
        saved = self.call('/workspace')[1]['tasks']
        completed, = saved['value']
        self.assertEqual((completed['id'], completed['status']), (task_id, 'completed'))
        completed['status'] = 'not_started'
        self.assertEqual(self.call('/data/tasks', saved, method='PUT')[0], 200)
        record['collected_at'] = '2026-11-04T10:00:00+08:00'
        self.sync_native(capture)
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'][0]['status'], 'not_started')

    def test_assignment_reschedule_matches_new_date_across_channels_and_keeps_original_evidence(self):
        from server import event_store
        capture = json.loads((teaching.ROOT/'contracts/examples/teaching-platform-native.json').read_text())
        entry, = capture['request']['records']

        def process():
            view, = self.sync_native(capture)['requests']
            status, result = self.call('/recognition/batches', dict(contract_version=teaching.RUN, request_id=view['request_id']))
            self.assertEqual(status, 200, result)

        process()
        saved = self.call('/workspace')[1]['tasks']
        task, = saved['value']
        task['title'] = '我的报告'
        self.assertEqual(self.call('/data/tasks', saved, method='PUT')[0], 200)
        entry['platform_item']['due'] = '2026-12-09T01:30:00+08:00'
        entry['record'].update(collected_at='2026-11-02T10:00:00+08:00',
                               source_metadata_text='平台到期时间：'+entry['platform_item']['due'])
        process()
        current, = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual((current['title'], current['due']['date']), ('我的报告', '2026-12-09'))
        original, = self.call('/tasks/'+task['id']+'/duplicates')[1]['sources']
        self.assertEqual((original['title'], original['due']['date']), ('第四章作业', '2026-12-02'))
        for day, expected in [('2026-12-02', 'incoming'), ('2026-12-09', task['id'])]:
            with self.subTest(day=day), app.connection() as db:
                db.execute('BEGIN')
                incoming = dict(id='incoming', title='第四章作业', course='合成课', source='微信',
                                due=dict(date=day, time='01:30', precision='datetime'))
                keeper = event_store.publish(db, self.uid, [deepcopy(current)], incoming, event_store.projection(incoming))
                db.rollback()
                self.assertEqual(keeper['id'], expected)

    def test_native_revision_does_not_rewrite_manual_keeper_or_leak_history_after_undo(self):
        capture = json.loads((teaching.ROOT/'contracts/examples/teaching-platform-native.json').read_text())
        entry, = capture['request']['records']
        manual = dict(id='manual', title=entry['source']['label'], course=entry['source']['course_or_project'],
                      due=dict(date='2026-12-02', time='01:30', precision='datetime'),
                      description='记得检查格式', content_type='task', status='not_started', plans=[], subtasks=[])
        self.assertEqual(self.call('/data/tasks', dict(version=0, value=[manual]), method='PUT')[0], 200)

        def process():
            view, = self.sync_native(capture)['requests']
            status, result = self.call('/recognition/batches', dict(contract_version=teaching.RUN, request_id=view['request_id']))
            self.assertEqual(status, 200, result)

        process()
        merged, = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual(merged['id'], manual['id'])
        self.assertEqual(len(merged['recognitionHistory']), 1)
        entry['platform_item']['due'] = '2026-12-09T01:30:00+08:00'
        entry['record'].update(collected_at='2026-11-02T10:00:00+08:00',
                               source_metadata_text='平台到期时间：'+entry['platform_item']['due'])
        process()
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], [merged])

        path = '/tasks/manual/duplicates'
        detail = self.call(path)[1]
        decision, = detail['decisions']
        self.assertEqual(decision['action'], 'auto')
        status, result = self.call(path+'/undo', dict(operation_id='undo-teaching-merge', owner=self.uid,
            generation=detail['generation'], tasks_version=detail['tasks_version'], decision_id=decision['decision_id']))
        self.assertEqual(status, 200, result)
        original, restored = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual(original, manual)
        self.assertEqual(restored['recognitionHistory'], merged['recognitionHistory'])

    def test_gradebook_submission_updates_only_exact_assignment_and_keeps_reopened_decision(self):
        capture = json.loads((teaching.ROOT/'contracts/examples/teaching-platform-native.json').read_text())
        capture['assignment'] = None
        entry, = capture['request']['records']
        item, record = entry['platform_item'], entry['record']
        item['kind'] = 'gradebook_assignment'
        record.update(input_id='pku:gradebook:course1.column3', source_item_id='_83_1')
        view, = self.sync_native(capture)['requests']
        self.assertEqual(self.call('/recognition/batches', dict(contract_version=teaching.RUN, request_id=view['request_id']))[0], 200)
        saved = self.call('/workspace')[1]['tasks']
        original, = saved['value']
        same_name = dict(original, id='manual', recognitionHistory=[])
        saved['value'].append(same_name)
        self.assertEqual(self.call('/data/tasks', saved, method='PUT')[0], 200)
        record['collected_at'] = '2026-11-02T10:00:00+08:00'
        item['submitted'] = True
        self.sync_native(capture)
        saved = self.call('/workspace')[1]['tasks']
        self.assertEqual([t['status'] for t in saved['value']], ['completed', 'not_started'])
        saved['value'][0]['status'] = 'not_started'
        self.assertEqual(self.call('/data/tasks', saved, method='PUT')[0], 200)
        record['collected_at'] = '2026-11-03T10:00:00+08:00'
        self.sync_native(capture)
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], saved['value'])

    def test_gradebook_and_linked_detail_reuse_task_and_preserve_deletion(self):
        native = json.loads((teaching.ROOT/'contracts/examples/teaching-platform-native.json').read_text())
        entry, = native['request']['records']
        entry['platform_item']['gradebook_id'] = '_83_1'
        grade = deepcopy(native)
        grade['assignment'] = None
        ge, = grade['request']['records']
        ge['platform_item'] = dict(kind='gradebook_assignment', due=None, submitted=False)
        ge['record'].update(input_id='pku:gradebook:course1.column3', source_item_id='_83_1')
        def process(capture):
            view, = self.sync_native(capture)['requests']
            self.assertEqual(self.call('/recognition/batches', dict(contract_version=teaching.RUN, request_id=view['request_id']))[0], 200)
        process(grade)
        first, = self.call('/workspace')[1]['tasks']['value']
        process(native)
        merged, = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual((merged['id'], merged['due']['date']), (first['id'], '2026-12-02'))
        submitted = deepcopy(native)
        submitted['assignment'].update(state='submitted', basis='review_submission_history_title')
        se, = submitted['request']['records']
        se['record']['collected_at']='2026-11-02T10:00:00+08:00'
        se['platform_item'].update(kind='listed_assignment', due=None)
        self.assertEqual(self.sync_native(submitted)['requests'], [])
        saved = self.call('/workspace')[1]['tasks']
        self.assertEqual([(t['id'],t['status']) for t in saved['value']], [(first['id'],'completed')])
        saved['value'] = []
        self.assertEqual(self.call('/data/tasks', saved, method='PUT')[0], 200)
        ge['record']['text'] += '\n新的材料说明。'
        ge['record']['collected_at']='2026-11-03T10:00:00+08:00'
        self.sync_native(grade)
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], [])

    def test_native_exercise_and_material_requirements(self):
        from teaching_platform import assignment, route
        fixture = Path(__file__).resolve().parents[1] / 'contracts/examples/teaching-platform-native.json'
        request = json.loads(fixture.read_text())['request']
        entry, = request['records']
        entry['platform_item']['due'] = None
        entry['record']['text'] = '第四章作业\n熟悉实验框架，无需提交。'
        self.assertEqual(route(entry), 'platform')
        output, _ = assignment(request)
        decision, = output['record_results'][0]['decisions']
        self.assertEqual(decision['submission_relation'], 'other')
        self.assertEqual(decision['recommendation'], 'task')
        self.assertIsNone(decision['pair']['assessment']['deadline']['value'])
        entry['record']['text'] = '第四章作业\n提交报告后另需准备答辩'
        self.assertEqual(route(entry), 'platform')
        for extra in ['按附件说明提交', '原截止日期推迟到周五']:
            with self.subTest(extra=extra):
                entry['record']['text'] = '第四章作业\n' + extra
                self.assertEqual(route(entry), 'platform')
                self.assertIsNone(assignment(request)[0]['record_results'][0]['decisions'][0]['pair']['assessment']['deadline']['value'])

    def test_missing_publication_or_linked_files_do_not_hide_platform_items(self):
        for kind, expected in [('announcement', 'notice'), ('listed_assignment', 'task')]:
            with self.subTest(kind=kind):
                capture = self.native_capture('unknown')
                capture['assignment'] = None
                entry, = capture['request']['records']
                entry['record']['input_id'] += kind
                entry['record']['published_at'] = None
                entry['record']['text'] = '变更说明详见附件。'
                entry['platform_item'] = dict(kind=kind, due=None, submitted=False)
                view, = self.sync_native(capture)['requests']
                with patch.object(app.recognition._ACTIVE, 'acquire', side_effect=AssertionError('model queue')):
                    status, batches = self.call('/recognition/retry', dict(contract_version=teaching.RUN, request_id=view['request_id']))
                self.assertEqual(status, 200, batches)
                batch = next(b for b in batches if b['request']['request_id'] == view['request_id'])
                card, = batch['items']
                self.assertEqual(card['candidate']['content_type'], expected)
                self.assertEqual(card['candidate']['description'], entry['record']['text'])
                self.assertIsNone(card['candidate']['deadline']['value'])

    def test_native_workspace_uses_the_source_heading_without_a_title_service(self):
        capture = json.loads((teaching.ROOT / 'contracts/examples/teaching-platform-native.json').read_text())
        entry, = capture['request']['records']
        with patch.object(teaching, '_extract', side_effect=AssertionError('called teaching model')):
            view, = self.sync_native(capture)['requests']
            run = dict(contract_version=teaching.RUN, request_id=view['request_id'])
            self.assertEqual(self.call('/recognition/retry', run)[0], 200)
            self.assertEqual(self.sync_native(capture)['requests'], [])
        workspace = self.call('/workspace')[1]
        task, = workspace['tasks']['value']
        self.assertEqual(task['title'], entry['source']['label'])
        self.assertNotIn('teachingTitleView', workspace)
        self.assertNotIn('teachingTitlesPending', workspace)
        self.assertEqual(self.call('/teaching/title-display', dict(short=True))[0], 404)

    def test_untyped_source_outside_course_content_keeps_the_teaching_extractor(self):
        request, _ = example(('explicit-complete',))
        entry, = request['records']
        self.assertFalse(entry.get('platform_item'))
        with patch.object(teaching, '_extract') as extract:
            self.assertIs(teaching.recognize(request, app.ApiError), extract.return_value)
        extract.assert_called_once_with(request, app.ApiError)

    def test_course_content_pages_retain_the_visible_source_without_creating_list_items(self):
        cases = [
            ('课程考核方式说明', '期末考试时间为十二月下旬。'),
            ('Required reading', 'Read chapters 4 and 5 before class.'),
            ('课件', '本节扩展内容不作考试要求。'),
            ('Past exercise solutions', 'See the attached solution.'),
        ]
        for i, (title, body) in enumerate(cases):
            with self.subTest(title=title):
                capture = self.native_capture('unknown')
                capture['assignment'] = None
                entry, = capture['request']['records']
                entry.pop('platform_item', None)
                entry['page_attachments'] = []
                entry['source']['label'] = title
                record = entry['record']
                record['course_term'] = None
                record.update(input_id=f'pku:source:material-{i}', source_item_id=f'_{100+i}_1',
                              source_metadata_text='栏目：Course Content', text=title+'\n'+body, references=[])
                view, = self.sync_native(capture)['requests']
                with patch.object(app.recognition._ACTIVE,'acquire',side_effect=AssertionError('model queue')):
                    status, batches = self.call('/recognition/retry', dict(contract_version=teaching.RUN,request_id=view['request_id']))
                self.assertEqual(status, 200, batches)
                batch = next(b for b in batches if b['request']['request_id'] == view['request_id'])
                self.assertEqual([v['candidate']['content_type'] for v in batch['items']], [])
                self.assertEqual(batch['request']['records'][0]['text'], record['text'])
                self.assertEqual(self.sync_native(capture)['requests'], [])

    def test_only_explicit_unambiguous_text_deadlines_are_published(self):
        capture = self.native_capture('unknown')
        entry, = capture['request']['records']
        entry['platform_item'] = dict(kind='listed_assignment', due=None, submitted=False)
        entry['record']['course_term'] = None
        for body, expected in [
            ('Deadline: 2026-12-02 18:30', '2026-12-02T18:30:00+08:00'),
            ('请于2026年12月2日前提交报告。', '2026-12-02'),
            ('考试时间为2026年12月2日。', None),
            ('报告于2026年12月2日截止，讲稿于2026年12月3日截止。', None),
            ('原截止2026年12月2日，已延期，另行通知。', None),
            ('Deadline: 2026-12-02 8:30 PM', '2026-12-02T20:30:00+08:00'),
            ('截止日期暂定为2026年12月2日。', None),
            ('第3周周三前提交。', None),
            ('Deadline: 2026-02-30', None),
        ]:
            with self.subTest(body=body):
                entry['record']['text'] = body
                result, manifest = teaching.recognize(capture['request'], app.ApiError)
                teaching.validate_current_result(capture['request'],result,manifest,app.ApiError)
                item, = teaching.result_view(capture['request'],result)['tasks']
                self.assertEqual(item['deadline']['value'], expected)
                self.assertEqual(item['description'], body)

    def test_announcement_event_start_and_rescheduled_date_use_publication(self):
        capture = self.native_capture('unknown')
        entry, = capture['request']['records']
        entry['platform_item'] = dict(kind='announcement', due=None, submitted=False)
        entry['source']['label'] = '课程安排'
        entry['record'].update(course_term=None, published_at=dict(value='2026-09-20',basis='source'))
        for body, expected in [
            ('课堂测验将于10月14日13:00-14:50举行。', '2026-10-14T13:00:00+08:00'),
            ('阶段性测试将在12月2日13:00–14:50举行。', '2026-12-02T13:00:00+08:00'),
            ('原定于周一（10月12日）的课程讲座，现调整至11月3日（周二）。', '2026-11-03'),
            ('The lecture previously scheduled for October 14 was moved to Nov 3.', '2026-11-03'),
            ('The midterm will be held on October 14 from 1:00 pm to 2:00 pm.', '2026-10-14T13:00:00+08:00'),
            ('测验将于10月14日举行。答辩定于11月3日。', None),
            ('原定于10月14日的讲座取消。', None),
            ('考试时间待定，暂定于10月14日。', None),
            ('9月7日发布了此次考试的复习资料。', None),
            ('The exam materials were posted on October 14.', None),
            ('期末考试的复习材料将于10月14日发布。', None),
        ]:
            with self.subTest(body=body):
                entry['record']['text'] = body
                result, manifest = teaching.recognize(capture['request'],app.ApiError)
                teaching.validate_current_result(capture['request'],result,manifest,app.ApiError)
                notice, = teaching.result_view(capture['request'],result)['tasks']
                self.assertEqual(notice['content_type'], 'notice')
                self.assertEqual(notice['deadline']['value'], expected)
                self.assertEqual(notice['description'], body)
                if expected:
                    self.assertEqual(notice['deadline']['status'], 'inferred')
        entry['record']['published_at']['value'] = '2026-12-20'
        entry['record']['text'] = 'The lecture has been moved to January 4.'
        self.assertEqual(teaching.teaching_platform.body_deadline(entry,notice=True)['value'], '2027-01-04')

    def test_relative_event_clock_uses_only_source_publication_and_course_timezone(self):
        capture = self.native_capture('unknown')
        entry, = capture['request']['records']
        entry['platform_item'] = dict(kind='announcement', due=None, submitted=False)
        entry['source']['label'] = '上课分组'
        body = '同学们好，明晚6:40-8:30为第一次小班课，请提前查看分组。'
        record = entry['record']
        # The same timestamp is already the next calendar day in the course timezone.
        record.update(text=body, timezone='Asia/Shanghai', references=[],
                      published_at=dict(value='2026-09-14T22:30:00Z', basis='source'))
        result, manifest = teaching.recognize(capture['request'], app.ApiError)
        teaching.validate_current_result(capture['request'], result, manifest, app.ApiError)
        notice, = teaching.result_view(capture['request'], result)['tasks']
        self.assertEqual((notice['content_type'], notice['description'], notice['deadline']['value']),
                         ('notice', body, '2026-09-16T18:40:00+08:00'))
        due = teaching.teaching_platform.body_deadline(entry, notice=True)
        self.assertEqual((due['derivation'], due['anchor'], due['evidence']),
                         ('relative', 'published_at', [dict(part_id='body', quote='明晚6:40')]))
        for publication in (None, dict(value='2026-09-15', basis='unverified')):
            record['published_at'] = publication
            self.assertIsNone(teaching.teaching_platform.body_deadline(entry, notice=True)['value'])

    def test_relative_event_clock_requires_unambiguous_event_start(self):
        entry = self.native_capture('unknown')['request']['records'][0]
        entry['source']['label'] = '课程安排'
        entry['record'].update(timezone='Asia/Shanghai', published_at=dict(value='2026-12-31',basis='source'))
        for body, expected in [
            ('讲座将于明天上午9:15开始。', '2027-01-01T09:15:00+08:00'),
            ('讲座明晚18:40举行。', '2027-01-01T18:40:00+08:00'),
            ('明晚6:40开小班课。', '2027-01-01T18:40:00+08:00'),
            ('讲座将于明晚6:40结束。', None),
            ('讲座结束时间为明晚6:40。', None),
            ('小班课资料将于明晚6:40发布。', None),
            ('明晚6:40为准备下一次考试。', None),
            ('明晚6:40-8:30为第一次小班课，现已取消。', None),
            ('考试定于明晚8:30。讲座定于后天15:10。', None),
            ('明晚12:00为第一次小班课。', None),
            ('明晚7:80为第一次小班课。', None),
        ]:
            with self.subTest(body=body):
                entry['record']['text'] = body
                self.assertEqual(teaching.teaching_platform.body_deadline(entry, notice=True)['value'], expected)
                self.assertIsNone(teaching.teaching_platform.body_deadline(entry)['value'])

    def test_new_column_identity_retires_existing_review_without_a_second_task(self):
        fixture = Path(__file__).resolve().parents[1] / 'contracts/examples/teaching-platform-native.json'
        native = json.loads(fixture.read_text())
        grade = deepcopy(native)
        grade['assignment'] = None
        ge = grade['request']['records'][0]
        ge['platform_item']['kind'] = 'gradebook_assignment'
        ge['record'].update(input_id='pku:gradebook:old', source_item_id='_8_1')
        ids = []
        from contextlib import nullcontext
        for record in [grade, native]:
            view, = self.sync_native(record)['requests']
            # Simulate a provisional grade row retained by a pre-publication release.
            legacy = patch.object(app.recognition, 'publish_results', return_value=set()) if record is grade else nullcontext()
            with legacy:
                status, batches = self.call('/recognition/retry', dict(contract_version=teaching.RUN,request_id=view['request_id']))
            self.assertEqual(status, 200, batches)
            ids.append(next(b for b in batches if b['request']['request_id']==view['request_id'])['items'][0]['id'])
        self.assertEqual(self.call('/recognition/candidates/'+ids[1]+'/resolve',dict(action='create',auto_apply=True,version=1))[0],200)
        native['request']['records'][0]['platform_item']['gradebook_id'] = '_8_1'
        for _ in range(2):
            self.assertEqual(self.sync_native(native)['requests'], [])
            self.assertEqual([i['id'] for b in self.call('/recognition/batches')[1] for i in b['items']], [ids[1]])
            self.assertEqual(len(self.call('/workspace')[1]['tasks']['value']), 1)

    def test_gradebook_title_alone_preserves_task_without_creating_a_duplicate(self):
        import recognition
        native = self.native_capture('active')
        entry = native['request']['records'][0]
        entry['source']['label'] = '实验报告'
        entry['record'].update(text='实验报告\n提交实验报告。', references=[], body_status='complete', course_term=None)
        entry['platform_item'] = dict(kind='native_assignment', due=None, submitted=False)
        grade = deepcopy(native)
        grade['assignment'] = None
        grade_entry = grade['request']['records'][0]
        grade_entry['platform_item']['kind'] = 'gradebook_assignment'
        grade_entry['record'].update(input_id='pku:gradebook:sample', source_item_id='_1_1', body_status='summary')
        def process(capture):
            view, = self.sync_native(capture)['requests']
            status, batches = self.call('/recognition/retry', dict(contract_version=teaching.RUN,request_id=view['request_id']))
            self.assertEqual(status, 200, batches)
            return next(b for b in batches if b['request']['request_id'] == view['request_id'])['items'][0]
        with patch.object(recognition._ACTIVE,'acquire', side_effect=AssertionError('unexpected model slot')):
            grade_card = process(grade)
            self.assertTrue(grade_card['candidate']['needs_review'])
            self.assertEqual(grade_card['state'], 'applied')
            saved, = self.call('/workspace')[1]['tasks']['value']
            detail_card = process(native)
        self.assertTrue(detail_card['candidate']['needs_review'])
        self.assertIn(teaching.teaching_identity.GRADEBOOK_REVIEW, detail_card['candidate']['review_reasons'])
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], [saved])
        self.assertEqual(detail_card['state'], 'pending')
        self.assertEqual(self.sync_native(native)['requests'], [])

    def test_whole_announcement_keeps_relative_dates_in_original_body(self):
        capture = self.native_capture('unknown')
        capture['assignment'] = None
        entry, = capture['request']['records']
        entry['source']['label'] = '关于分组与提纲的通知'
        entry['platform_item'] = dict(kind='announcement', due=None, submitted=False)
        entry['record'].update(text='明天加入课程微信群。后天提交提纲。', published_at=dict(value='2026-10-01',basis='source'),
                               references=[], body_status='complete')
        view, = self.sync_native(capture)['requests']
        with patch.object(app.recognition._ACTIVE,'acquire',side_effect=AssertionError('model queue')):
            status, batches = self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=view['request_id']))
        self.assertEqual(status, 200, batches)
        card, = [item['candidate'] for item in batches[0]['items']]
        self.assertEqual((card['title'], card['content_type'], card['description']),
                         (entry['source']['label'], 'notice', entry['record']['text']))
        self.assertIsNone(card['deadline']['value'])
        self.assertEqual(self.sync_native(capture)['requests'], [])

    def mixed_capture(self,state,when='2026-10-10T10:00:00+08:00'):
        capture=self.native_capture(state,when)
        record=capture['request']['records'][0]['record']
        record['text']='第二次作业：提交练习1至3，2026年10月23日截止。提交后另需阅读补充材料，2026年10月23日截止。'
        first=json.loads(self.drafts[record['input_id']])['tasks'][0]
        first['title']='提交第二次作业';first['description']='提交练习1至3。'
        first['assessment']['action']['evidence'][0]['quote']='第二次作业：提交练习1至3'
        second=deepcopy(first);second.update(title='阅读补充材料',description='提交后阅读补充材料。')
        second['assessment']['action']['evidence'][0]['quote']='提交后另需阅读补充材料'
        self.drafts[record['input_id']]=json.dumps(dict(tasks=[first,second]))
        return capture

    def test_legacy_file_listing_uses_page_on_retry_and_upgrades_links_in_place(self):
        import reprocessing
        capture=self.native_capture('active')
        entry,=capture['request']['records']
        entry['platform_item']=dict(kind='listed_assignment',due=None,submitted=False)
        entry['source']['label']='第3讲作业'
        file=dict(ref_id='file:1',kind='attachment',label='练习.pdf',read_state='complete',text='附件中写着明天截止')
        record=entry['record']
        record.update(input_id='pku:source:fixture',text='第3讲作业\n已附加文件:\n练习.pdf\n(162.8 KB)',
                      body_status='complete',references=[file])
        rid=self.sync_native(capture)['requests'][0]['request_id']
        with patch.object(teaching.teaching_assets,'load',side_effect=AssertionError('read original')), \
             patch.object(teaching.teaching_assets,'enrich',side_effect=AssertionError('read file')), \
             patch.object(teaching,'live_options',side_effect=AssertionError('called model')):
            status,batches=self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=rid))
            self.assertEqual(status,200,batches)
            task,=self.call('/workspace')[1]['tasks']['value']
            self.assertIsNone(task['due'])
            with app.connection() as db:
                old=teaching.resolve_snapshot(db,self.uid,rid,app.ApiError)
                replay=deepcopy(old)
                replay['request_id']='reprocessing:test'
                output,_=reprocessing.recognize_saved(replay,True,app.ApiError,attachments=teaching.attachment_context(db,self.uid,rid))
                self.assertEqual(output['status'],'success')
                self.assertEqual(replay['records'][0]['record']['references'],[])
            record['references']=[]
            link=dict(ref_id='file:1',label='练习.pdf',url='https://course.pku.edu.cn/bbcswebdav/1')
            entry['page_attachments']=[link]
            self.assertEqual(self.sync_native(capture)['requests'],[])
            with app.connection() as db:
                current=teaching.resolve_snapshot(db,self.uid,rid,app.ApiError)
                self.assertEqual(current['records'][0]['record']['snapshot_id'],old['records'][0]['record']['snapshot_id'])
                self.assertEqual(current['records'][0]['page_attachments'],[link])
            evidence=self.call('/recognition/task-evidence',dict(task_id=task['id']))[1]['evidence']
            self.assertEqual(evidence[0]['attachments'], [link])
            record['text']+='\n周五截止。'
            self.assertNotEqual(self.sync_native(capture)['requests'][0]['request_id'],rid)
            self.assertEqual(teaching.teaching_platform.route(entry),'platform')

    def test_listed_assignment_with_two_requirements_saves_one_assignment_and_deadline(self):
        capture = self.mixed_capture('active')
        entry, = capture['request']['records']
        entry['platform_item'] = dict(kind='listed_assignment', due=None, submitted=False)
        entry['source']['label'] = '第二次作业'
        rid = self.sync_native(capture)['requests'][0]['request_id']
        with patch.object(teaching, '_extract', side_effect=AssertionError('unexpected model')):
            status, batches = self.call('/recognition/batches', dict(contract_version=teaching.RUN, request_id=rid))
        self.assertEqual(status, 200, batches)
        task, = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual(task['due']['date'], '2026-10-23')
        self.assertIn('作业', task['title'])
        self.assertIn('提交后另需阅读补充材料', task['description'])
        self.assertEqual(self.sync_native(capture)['requests'], [])

    def test_submitted_unknown_scope_is_recognized_but_needs_manual_review(self):
        capture=self.native_capture('submitted')
        result=self.sync_native(capture)
        self.assertEqual(result['summary'],dict(total=1,skipped=0,pending=1))
        item=self.run_request(result['requests'][0])['items'][0]
        self.assertTrue(item['candidate']['needs_review'])
        self.assertIn('尚未明确对应哪些行动',' '.join(item['candidate']['review_reasons']))
        self.assertEqual(item['state'], 'pending')
        self.assertEqual(self.sync_native(capture)['requests'],[])
        app.initialize(recover=False)
        self.assertFalse(self.call('/workspace')[1].get('tasks', {}).get('value'))

    def test_native_submitted_assignment_filtered_without_cross_source_matching(self):
        capture=self.native_capture('submitted')
        iid=capture['request']['records'][0]['record']['input_id']
        draft=json.loads(self.drafts[iid])
        draft['tasks'][0]['submission_relation']='assignment_submission'
        self.drafts[iid]=json.dumps(draft)
        sync=self.sync_native(capture)
        batch=self.run_request(sync['requests'][0])
        self.assertTrue(batch['items'])
        self.assertTrue(all(i['state']=='ignored' for i in batch['items']))
        with app.connection() as db:
            detail=json.loads(db.execute('SELECT detail FROM submission_controls').fetchone()[0])
            self.assertEqual(detail['observation']['snapshot']['state'],'submitted')
            self.assertTrue(all(a['relation']=='assignment_submission' for a in detail['observation']['actions']))

    def prepare_action_limit_history(self):
        capture=self.native_capture('active')
        record=capture['request']['records'][0]['record'];iid=record['input_id']
        template=json.loads(self.drafts[iid])['tasks'][0]
        template.update(submission_relation='assignment_submission',recommendation='candidate',reason='需核对作业细节。')
        for version in range(2):
            record['text']+=f'\n补充说明{version}。'
            record['collected_at']=f'2026-10-10T10:0{version}:00+08:00'
            self.drafts[iid]=json.dumps(dict(tasks=[dict(deepcopy(template),title=f'练习 {version}-{index}') for index in range(50)]))
            with patch.object(teaching.teaching_identity, 'ambiguous_legacy_assignment', return_value=False):
                self.assertEqual(len(self.run_request(self.sync_native(capture)['requests'][0])['items']),50)
        with app.connection() as db:
            detail=json.loads(db.execute('SELECT detail FROM submission_controls').fetchone()[0])
            self.assertEqual(len(detail['observation']['actions']),100)
            self.assertEqual(detail['observation']['scope'],'unknown')
        self.drafts[iid]=json.dumps(dict(tasks=[template]))
        return capture

    def test_action_limit_does_not_roll_back_recognition(self):
        capture=self.prepare_action_limit_history()
        capture['request']['records'][0]['record']['text']+='\n第三次补充。'
        capture['request']['records'][0]['record']['collected_at']='2026-10-10T10:02:00+08:00'
        batch=self.run_request(self.sync_native(capture)['requests'][0])
        self.assertEqual(len(batch['items']),1);self.assertEqual(batch['items'][0]['state'],'pending')
        self.assertFalse(batch['result']['errors'])
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM recognition_candidates').fetchone()[0],101)
            self.assertEqual(db.execute('SELECT count(*) FROM recognition_batches').fetchone()[0],3)
            detail=json.loads(db.execute('SELECT detail FROM submission_controls').fetchone()[0])
            self.assertEqual(detail['observation']['scope'],'unknown')

    def test_action_limit_tombstones_do_not_interrupt_reprocessing(self):
        import reprocessing
        capture=self.prepare_action_limit_history()
        iid=capture['request']['records'][0]['record']['input_id']
        source=self.call('/recognition/reprocessing/sources')[1]['accounts'][0]
        with patch.object(reprocessing,'recognize_saved',side_effect=lambda req,*a,**k:self.model(req,app.ApiError)):
            status,run=self.call('/recognition/reprocessing/runs',dict(contract_version='reprocessing/0.1',
                operation_id='action-limit-upgrade',source_account_id=source['source_account_id'],input_ids=[iid]))
            self.assertEqual(status,202,run);self.assertTrue(reprocessing.wait_for_jobs(app.DB))
        saved=self.call('/recognition/reprocessing/runs/'+run['run_id'])[1]
        self.assertEqual(saved['state'],'succeeded',saved)
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM recognition_candidates WHERE state='pending'").fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM recognition_batches').fetchone()[0],3)
            detail=json.loads(db.execute('SELECT detail FROM submission_controls').fetchone()[0])
            self.assertEqual(detail['observation']['scope'],'unknown')

    def test_submitted_assignment_keeps_independent_reading(self):
        capture=self.mixed_capture('submitted')
        iid=capture['request']['records'][0]['record']['input_id']
        draft=json.loads(self.drafts[iid])
        draft['tasks'][0]['submission_relation']='assignment_submission'
        draft['tasks'][1]['submission_relation']='other'
        self.drafts[iid]=json.dumps(draft)
        batch=self.run_request(self.sync_native(capture)['requests'][0])
        by_title={i['candidate']['title']:i for i in batch['items']}
        self.assertEqual(by_title['提交第二次作业']['state'],'ignored')
        self.assertEqual(by_title['阅读补充材料']['state'],'pending')
        self.assertFalse(by_title['阅读补充材料']['candidate']['needs_review'])

    def test_recognized_native_assignment_completes_when_later_submitted(self):
        capture=self.native_capture('active')
        iid=capture['request']['records'][0]['record']['input_id']
        draft=json.loads(self.drafts[iid]);draft['tasks'][0]['submission_relation']='assignment_submission'
        self.drafts[iid]=json.dumps(draft)
        item=self.run_request(self.sync_native(capture)['requests'][0])['items'][0]
        status,result=self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))
        self.assertEqual(status,200,result)
        self.sync_native(self.native_capture('submitted','2026-10-10T11:00:00+08:00'))
        tasks=self.call('/workspace')[1]['tasks']['value']
        self.assertEqual(len(tasks),1);self.assertEqual(tasks[0]['status'],'completed')

    def test_reprocessing_legacy_submitted_candidate_binds_new_action_and_withdraws_it(self):
        import reprocessing
        capture=self.native_capture('submitted')
        iid=capture['request']['records'][0]['record']['input_id']
        old=self.legacy_request(self.sync_native(capture)['requests'][0])['items'][0]
        self.assertEqual(old['state'],'pending')
        draft=json.loads(self.drafts[iid]);draft['tasks'][0]['submission_relation']='assignment_submission'
        self.drafts[iid]=json.dumps(draft)
        source=self.call('/recognition/reprocessing/sources')[1]['accounts'][0]
        with patch.object(reprocessing,'recognize_saved',side_effect=lambda req,*a,**k:self.model(req,app.ApiError)):
            status,run=self.call('/recognition/reprocessing/runs',dict(contract_version='reprocessing/0.1',
                operation_id='native-submitted-upgrade',source_account_id=source['source_account_id'],input_ids=[iid]))
            self.assertEqual(status,202,run);self.assertTrue(reprocessing.wait_for_jobs(app.DB))
        saved=self.call('/recognition/reprocessing/runs/'+run['run_id'])[1]
        self.assertEqual(saved['state'],'succeeded',saved)
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM recognition_candidates WHERE state='pending'").fetchone()[0],0)

    def recognized_submitted_assignment(self):
        capture=self.native_capture('submitted')
        iid=capture['request']['records'][0]['record']['input_id']
        draft=json.loads(self.drafts[iid]);draft['tasks'][0]['submission_relation']='assignment_submission'
        self.drafts[iid]=json.dumps(draft)
        item=self.run_request(self.sync_native(capture)['requests'][0])['items'][0]
        self.assertEqual((item['state'],item['version']),('ignored',2))
        return capture,item

    def reprocess_native(self, capture, operation):
        import reprocessing
        source=self.call('/recognition/reprocessing/sources')[1]['accounts'][0]
        with patch.object(reprocessing,'recognize_saved',side_effect=lambda req,*a,**k:self.model(req,app.ApiError)):
            status,run=self.call('/recognition/reprocessing/runs',dict(contract_version='reprocessing/0.1',
                operation_id=operation,source_account_id=source['source_account_id'],
                input_ids=[capture['request']['records'][0]['record']['input_id']]))
            self.assertEqual(status,202,run);self.assertTrue(reprocessing.wait_for_jobs(app.DB))
        saved=self.call('/recognition/reprocessing/runs/'+run['run_id'])[1]
        self.assertEqual(saved['state'],'succeeded',saved)
        return saved

    def test_automatic_withdrawal_stays_filtered_after_repeated_reprocessing(self):
        capture,_=self.recognized_submitted_assignment()
        for index in range(2):
            app.initialize()
            saved=self.reprocess_native(capture,f'auto-withdrawal-{index}')
            self.assertEqual(saved['records'][0]['decision_summary']['preserved'],0)
            self.assertEqual(saved['records'][0]['decision_summary']['new_pending'],0)
            with app.connection() as db:
                rows=db.execute('SELECT state,version,resolution FROM recognition_candidates').fetchall()
                self.assertEqual(len(rows),1)
                self.assertEqual((rows[0]['state'],rows[0]['version']),('ignored',2))
                self.assertEqual(json.loads(rows[0]['resolution'])['action'],'submission_policy_completed')

    def test_reopened_automatic_withdrawal_survives_restart_sync_and_reprocessing(self):
        capture,item=self.recognized_submitted_assignment()
        status,out=self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='reopen',version=2))
        self.assertEqual(status,200,out)
        for index in range(2):
            app.initialize()
            capture['request']['records'][0]['record']['collected_at']=f'2026-10-10T11:0{index}:00+08:00'
            self.sync_native(capture)
            with app.connection() as db:
                row=db.execute('SELECT state,version FROM recognition_candidates WHERE id=?',(item['id'],)).fetchone()
                self.assertEqual(tuple(row),('applied',4))
        saved=self.reprocess_native(capture,'preserve-reopened')
        self.assertEqual(saved['records'][0]['decision_summary']['preserved'],1)
        with app.connection() as db:
            self.assertEqual(tuple(db.execute('SELECT state,version FROM recognition_candidates WHERE id=?',(item['id'],)).fetchone()),('applied',4))

    def test_reopened_candidate_transfers_pause_to_manually_created_task(self):
        capture,item=self.recognized_submitted_assignment()
        self.assertEqual(self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='reopen',version=2))[0],200)
        app.initialize()
        capture['request']['records'][0]['record']['collected_at']='2026-10-10T11:00:00+08:00'
        self.sync_native(capture)
        tasks=self.call('/workspace')[1]['tasks']['value']
        self.assertEqual(len(tasks),1);self.assertEqual(tasks[0]['status'],'not_started')

    def test_manual_ignore_is_not_replaced_as_automatic_withdrawal(self):
        capture=self.native_capture('active')
        iid=capture['request']['records'][0]['record']['input_id']
        draft=json.loads(self.drafts[iid]);draft['tasks'][0]['submission_relation']='assignment_submission'
        self.drafts[iid]=json.dumps(draft)
        item=self.legacy_request(self.sync_native(capture)['requests'][0])['items'][0]
        body=dict(action='ignore',version=1)
        self.assertEqual(self.call('/recognition/candidates/'+item['id']+'/resolve',body)[0],200)
        saved=self.reprocess_native(capture,'manual-ignore')
        self.assertEqual(saved['records'][0]['decision_summary']['preserved'],1)
        with app.connection() as db:
            row=db.execute('SELECT state,version,resolution FROM recognition_candidates WHERE id=?',(item['id'],)).fetchone()
            self.assertEqual((row['state'],row['version']),('ignored',2))
            self.assertEqual(json.loads(row['resolution']),body)

    def test_submitted_preserves_submission_and_independent_reading_candidates(self):
        sync=self.sync_native(self.mixed_capture('active'))
        batch=self.run_request(sync['requests'][0])
        self.assertEqual({i['candidate']['title'] for i in batch['items']},{'提交第二次作业','阅读补充材料'})
        with app.connection() as db:
            before=[tuple(r) for r in db.execute('SELECT id,candidate,state,version,resolution FROM recognition_candidates ORDER BY id')]
            original=db.execute('SELECT result FROM recognition_batches').fetchone()[0]
        self.sync_native(self.mixed_capture('submitted','2026-10-10T11:00:00+08:00'))
        stored=self.call('/recognition/batches')[1][0]
        self.assertEqual([i['state'] for i in stored['items']],['pending','pending'])
        self.assertTrue(all(i['candidate']['needs_review'] for i in stored['items']))
        self.assertEqual(stored['result']['status'],'success')
        self.assertEqual(len(stored['result']['tasks']),2)
        self.assertTrue(all(c['needs_review'] for c in stored['result']['tasks']))
        with app.connection() as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT id,candidate,state,version,resolution FROM recognition_candidates ORDER BY id')],before)
            self.assertEqual(db.execute('SELECT result FROM recognition_batches').fetchone()[0],original)
        for item in stored['items']:
            self.assertEqual(self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))[0],400)

    def test_submitted_preserves_applied_tasks_and_user_ignored_decisions(self):
        sync=self.sync_native(self.native_capture('active'));view=sync['requests'][0]
        iid=view['records'][0]['input_id'];draft=json.loads(self.drafts[iid]);draft['tasks']*=2;self.drafts[iid]=json.dumps(draft)
        first,second=self.legacy_request(view)['items']
        self.assertEqual(self.call('/recognition/candidates/'+first['id']+'/resolve',dict(action='create',auto_apply=True,version=1))[0],200)
        self.assertEqual(self.call('/recognition/candidates/'+second['id']+'/resolve',dict(action='ignore',version=1))[0],200)
        before=self.call('/workspace')[1]['tasks']
        self.sync_native(self.native_capture('submitted','2026-10-10T11:00:00+08:00'))
        self.assertEqual(self.call('/workspace')[1]['tasks'],before)
        states={i['id']:(i['state'],i['version']) for i in self.call('/recognition/batches')[1][0]['items']}
        self.assertEqual(states,{first['id']:('applied',2),second['id']:('ignored',2)})
        self.assertEqual(self.call('/recognition/candidates/'+first['id']+'/resolve',dict(action='create',auto_apply=True,version=1))[0],200)

    def test_late_model_and_late_capture_cannot_restore_submitted_candidate(self):
        sync=self.sync_native(self.native_capture('active'));view=sync['requests'][0]
        submitted=self.native_capture('submitted','2026-10-10T11:00:00+08:00')
        def complete_during_model(request,ApiError):
            output=self.model(request,ApiError)
            with app.connection() as db:teaching.register(db,self.uid,'synthetic-course-user',[submitted])
            return output
        with patch.object(teaching,'recognize',side_effect=complete_during_model):
            self.assertEqual(self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=view['request_id']))[0],409)
        self.assertEqual(self.call('/recognition/batches')[1],[])
        self.assertEqual(self.sync_native(self.native_capture('active'))['requests'],[])
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT state FROM teaching_submission_sources').fetchone()[0],'submitted')

    def test_submitted_active_submitted_keeps_candidates_and_pauses_model_after_restart(self):
        view=self.sync_native(self.mixed_capture('submitted'))['requests'][0]
        items=self.run_request(view)['items']
        for state,when in [('active','2026-10-10T11:00:00+08:00'),('submitted','2026-10-10T12:00:00+08:00')]:
            with patch.object(teaching,'recognize') as model:
                self.assertEqual(self.sync_native(self.mixed_capture(state,when))['requests'],[])
                with app.connection() as db:
                    teaching.initialize(db)
                    source=db.execute('SELECT * FROM teaching_submission_sources').fetchone()
                    self.assertEqual((source['state'],source['review_pending']),(state,1))
                    rid=db.execute('SELECT request_id FROM teaching_sources').fetchone()[0]
                self.assertEqual(self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=rid))[0],409)
            model.assert_not_called()
            current=self.call('/recognition/batches')[1][0]['items']
            self.assertEqual({i['id'] for i in current},{i['id'] for i in items})
            self.assertTrue(all('来源核对状态尚未明确解除' in ' '.join(i['candidate']['review_reasons']) for i in current))
            app.initialize(recover=False)
            self.assertFalse(self.call('/workspace')[1].get('tasks', {}).get('value'))
            for item in self.call('/recognition/batches')[1][0]['items']:
                self.assertEqual(item['state'], 'ignored')
                self.assertEqual(self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))[0],409)
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT review_pending FROM teaching_submission_sources').fetchone()[0],1)

    def test_missing_native_state_after_submitted_does_not_falsely_keep_completion(self):
        view=self.sync_native(self.native_capture('submitted'))['requests'][0]
        self.run_request(view)
        capture=self.native_capture('unknown','2026-10-10T11:00:00+08:00');capture['assignment']=None
        self.assertEqual(self.sync_native(capture)['requests'],[])
        item=self.call('/recognition/batches')[1][0]['items'][0]
        self.assertEqual(item['state'],'pending')
        self.assertTrue(item['candidate']['needs_review'])
        app.initialize(recover=False)
        self.assertFalse(self.call('/workspace')[1].get('tasks', {}).get('value'))
        with app.connection() as db:
            row=db.execute('SELECT state,review_pending FROM teaching_submission_sources').fetchone()
            self.assertEqual(tuple(row),('unknown',1))

    def test_unknown_scope_submitted_does_not_hide_saved_failure_or_error(self):
        view=self.sync_native(self.native_capture('active'))['requests'][0]
        self.drafts[view['records'][0]['input_id']]='not json'
        self.assertEqual(self.run_request(view)['result']['status'],'failed')
        self.sync_native(self.native_capture('submitted','2026-10-10T11:00:00+08:00'))
        result=self.call('/recognition/batches')[1][0]['result']
        self.assertEqual(result['status'],'failed');self.assertTrue(result['errors'])
        self.assertIn('submission_scope_unknown',' '.join(result['record_results'][0]['warnings']))
        with app.connection() as db:
            original=json.loads(db.execute('SELECT result FROM recognition_batches').fetchone()[0])
            self.assertEqual(original['status'],'failed')

    def test_late_model_cannot_bypass_reopened_source_review_latch(self):
        view=self.sync_native(self.native_capture('submitted'))['requests'][0]
        def state_changes_during_model(request,ApiError):
            output=self.model(request,ApiError)
            with app.connection() as db:
                teaching.register(db,self.uid,'synthetic-course-user',[self.native_capture('active','2026-10-10T11:00:00+08:00')])
                teaching.register(db,self.uid,'synthetic-course-user',[self.native_capture('submitted','2026-10-10T12:00:00+08:00')])
            return output
        with patch.object(teaching,'recognize',side_effect=state_changes_during_model):
            self.assertEqual(self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=view['request_id']))[0],409)
        self.assertEqual(self.call('/recognition/batches')[1],[])

    def test_assignment_identity_and_browser_supplied_state_are_rejected(self):
        capture=self.native_capture('submitted');capture['assignment']['content_id']='other'
        with patch.object(app.source_sync.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=json.dumps(capture))):
            self.assertEqual(self.call('/sources/sync',dict(sources=['teaching_web']))[0],502)
        self.assertEqual(self.call('/recognition/batches',self.native_capture('submitted'))[0],400)

    def test_submitted_account_cannot_withdraw_other_accounts_candidates(self):
        view=self.sync_native(self.native_capture('active'))['requests'][0]
        first=self.run_request(view)['items'][0]
        self.call('/sources/credentials',dict(username='another-campus-account',password='synthetic-password'))
        self.sync_native(self.native_capture('submitted','2026-10-10T11:00:00+08:00'))
        self.assertEqual(self.call('/recognition/batches')[1][0]['items'][0]['state'],'applied')
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT version FROM recognition_candidates WHERE id=?',(first['id'],)).fetchone()[0],2)

    def legacy_request(self, view):
        with patch.object(app.recognition, 'publish_results', return_value=set()):
            return self.run_request(view)

    def run_request(self,view):
        schema=json.loads((teaching.ROOT/'contracts/schemas/teaching-workspace-v0.1.schema.json').read_text(encoding='utf-8'))
        Draft202012Validator(schema).validate(view)
        with patch.object(teaching,'recognize',side_effect=self.model):
            status,result=self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=view['request_id']))
        self.assertEqual(status,200,result)
        batch=next(b for b in result if b['request']['request_id']==view['request_id'])
        Draft202012Validator(schema).validate(batch['result'])
        return batch

    def test_sync_recognize_and_apply_preserves_course_date_and_repeat_decisions(self):
        request,sync=self.capture(('unread-supplement','yearless-current-assignment-term','yearless-unknown-age'))
        for index,view in enumerate(sync['requests']):
            batch=self.run_request(view);item=batch['items'][0];card=item['candidate']
            self.assertEqual(card['course_or_project'],'测试课程')
            self.assertFalse(card['needs_review'])
            self.assertEqual(card['deadline']['value'],'2026-10-23')
            status,result=self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))
            self.assertEqual(status,200,result)
            with app.connection() as db:
                row=db.execute('SELECT request,result FROM recognition_batches WHERE request_id=?',(view['request_id'],)).fetchone()
                self.assertEqual(json.loads(row['request'])['contract_version'],'0.4')
                self.assertEqual(json.loads(row['result'])['policy_version'],'teaching-policy-v1:'+'0'*64)
        tasks=self.call('/workspace')[1]['tasks']['value']
        self.assertEqual(len(tasks),3);self.assertTrue(all(t['course']=='测试课程' for t in tasks))
        self.assertTrue(all(t['due']==dict(date='2026-10-23',precision='date') for t in tasks))
        _,again=self.capture(('unread-supplement','yearless-current-assignment-term','yearless-unknown-age'))
        self.assertEqual(again['summary'],dict(total=3,skipped=3,pending=0))

    def test_saved_success_reuses_result_without_reading_attachment_context(self):
        _, sync = self.capture(('explicit-complete',))
        view = sync['requests'][0]
        saved = self.run_request(view)
        with patch.object(teaching, 'attachment_context') as attachments, patch.object(teaching, 'recognize') as model:
            status, result = self.call('/recognition/retry',
                                       dict(contract_version=teaching.RUN, request_id=view['request_id']))
        self.assertEqual((status, result), (200, [saved]))
        attachments.assert_not_called()
        model.assert_not_called()

    def test_stored_unknown_age_card_refreshes_date_without_changing_user_state(self):
        _,sync=self.capture(('yearless-unknown-age',))
        batch=self.run_request(sync['requests'][0]); item=batch['items'][0]
        with app.connection() as db:
            legacy=deepcopy(item['candidate']);legacy['deadline'].update(status='unknown',value=None,precision='unknown')
            db.execute('UPDATE recognition_candidates SET candidate=? WHERE id=?',(json.dumps(legacy),item['id']))
        current=self.call('/recognition/batches')[1][0]['items'][0]
        self.assertEqual(current['id'],item['id'])
        self.assertEqual((current['state'],current['version']),('applied',2))
        self.assertEqual(current['candidate']['deadline']['value'],'2026-10-23')
        self.assertEqual(current['candidate']['deadline']['status'],'explicit')
        self.assertFalse(current['candidate']['needs_review'])

    def test_same_quote_merges_action_and_deadline_support_without_losing_native_proof(self):
        request,sync=self.capture(('explicit-complete',))
        record=request['records'][0]['record'];iid=record['input_id']
        draft=json.loads(self.drafts[iid]);quote=dict(part_id='body',quote=record['text'])
        for field in ('action','deadline'):draft['tasks'][0]['assessment'][field]['evidence']=[quote]
        self.drafts[iid]=json.dumps(draft)
        batch=self.run_request(sync['requests'][0])
        proof=batch['items'][0]['candidate']['evidence']
        self.assertEqual(len(proof),1)
        self.assertEqual(proof[0]['supports'],['title','description','deadline'])
        with app.connection() as db:
            raw=json.loads(db.execute('SELECT result FROM recognition_batches').fetchone()['result'])
        assessment=raw['record_results'][0]['decisions'][0]['pair']['assessment']
        self.assertEqual(assessment['action']['evidence'],[quote])
        self.assertEqual(assessment['deadline']['evidence'],[quote])

    def test_old_overdue_results_and_user_decisions_are_not_reclassified_on_read(self):
        _,sync=self.capture(('explicit-complete','explicit-complete','explicit-complete'))
        expected={}
        for view,state in zip(sync['requests'],('pending','applied','ignored')):
            batch=self.legacy_request(view);item=batch['items'][0]
            with app.connection() as db:
                row=db.execute('SELECT request,result FROM recognition_batches WHERE request_id=?',(view['request_id'],)).fetchone()
                request,result=json.loads(row['request']),json.loads(row['result'])
                decision=result['record_results'][0]['decisions'][0]
                # Reproduce a result stored by the earlier 30-day policy.
                request['records'][0]['record']['collected_at']='2026-10-24T12:00:00+08:00'
                decision['pair']['record']['collected_at']='2026-10-24T12:00:00+08:00'
                decision.update(recommendation='candidate',review_reasons=['截止已过，是否仍需执行请核对原通知。'])
                result.pop('classification_mode',None)
                raw=json.dumps(result)
                db.execute('UPDATE recognition_batches SET request=?,result=? WHERE request_id=?',
                           (json.dumps(request),raw,view['request_id']))
                db.execute('UPDATE recognition_candidates SET state=? WHERE id=?',(state,item['id']))
                expected[view['request_id']]=(state,raw,item['id'])
        with patch.object(teaching,'recognize') as model:
            batches=self.call('/recognition/batches')[1]
        model.assert_not_called()
        for batch in batches:
            state,raw,item_id=expected[batch['request']['request_id']]
            self.assertEqual(len(batch['result']['tasks']),1)
            self.assertEqual(batch['result']['record_results'][0]['status'],'success')
            self.assertEqual([i['state'] for i in batch['items']],[state])
            with app.connection() as db:
                self.assertEqual(db.execute('SELECT result FROM recognition_batches WHERE request_id=?',
                    (batch['request']['request_id'],)).fetchone()['result'],raw)
                saved=db.execute('SELECT state,version FROM recognition_candidates WHERE id=?',(item_id,)).fetchone()
                self.assertEqual((saved['state'],saved['version']),(state,1))

    def test_failed_record_retry_preserves_other_success_and_no_duplicate_cards(self):
        _,sync=self.capture(('explicit-complete','explicit-complete'))
        bad=sync['requests'][0];iid=bad['records'][0]['input_id'];valid=self.drafts[iid];self.drafts[iid]='invalid JSON'
        self.assertEqual(self.run_request(bad)['result']['status'],'failed')
        good=self.run_request(sync['requests'][1]);original=good['items'][0]['id']
        self.drafts[iid]=valid
        self.assertEqual(self.run_request(bad)['result']['status'],'success')
        self.assertEqual(self.run_request(sync['requests'][1])['items'][0]['id'],original)

    def test_browser_cannot_grant_trust_and_stale_or_removed_sources_cannot_apply(self):
        request,sync=self.capture(('explicit-complete',));view=sync['requests'][0]
        self.assertEqual(self.call('/recognition/batches',request)[0],400)
        self.assertEqual(self.call('/recognition/batches',dict(contract_version=teaching.RUN,request_id=view['request_id'],records=[]))[0],400)
        batch=self.legacy_request(view);item=batch['items'][0]
        newer=deepcopy(request);newer['records'][0]['record']['text']+=' 新增备注。'
        with app.connection() as db:teaching.register(db,self.uid,'synthetic-course-user',[newer])
        self.assertEqual(self.call('/recognition/candidates/'+item['id']+'/resolve',dict(action='create',auto_apply=True,version=1))[0],409)
        self.assertEqual(self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=view['request_id']))[0],409)
        self.call('/sources/credentials/remove',{})
        self.assertEqual(self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=view['request_id']))[0],409)

    def test_incomplete_source_is_preserved_but_does_not_repeat_model_until_capture_changes(self):
        request,sync=self.capture(('unread-supplement',))
        view=sync['requests'][0];iid=view['records'][0]['input_id']
        self.drafts[iid]=empty_reply(request['records'][0]['record'],'incomplete')
        batch=self.run_request(view)
        self.assertEqual(batch['result']['errors'],[])
        self.assertEqual(batch['result']['status'],'no_tasks')
        with patch.object(teaching,'recognize') as model:
            status,result=self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=view['request_id']))
            self.assertEqual(status,200,result)
            # Collection time alone does not make the same missing data retryable.
            unchanged=deepcopy(request);unchanged['records'][0]['record']['collected_at']='2026-10-11T10:00:00+08:00'
            with app.connection() as db:
                again=teaching.register(db,self.uid,'synthetic-course-user',[unchanged])
            self.assertEqual(again['summary'],dict(total=1,skipped=1,pending=0))
        model.assert_not_called()
        self.assertEqual(self.call('/recognition/batches')[1][0],batch)
        complete=deepcopy(unchanged);record=complete['records'][0]['record']
        record.update(text=record['text']+'\n补读内容：只是课程资料。',body_status='complete',references=[])
        with app.connection() as db:
            refreshed=teaching.register(db,self.uid,'synthetic-course-user',[complete])
        fresh=refreshed['requests'][0]
        self.assertNotEqual(fresh['request_id'],view['request_id'])
        self.drafts[iid]=empty_reply(record)
        self.assertEqual(self.run_request(fresh)['result']['status'],'no_tasks')
        self.assertEqual(len(self.call('/recognition/batches')[1]),2)

    def test_captured_platform_item_survives_empty_partial_read(self):
        for kind,expected in [('listed_assignment','task'),('announcement','notice')]:
            with self.subTest(kind=kind):
                capture=self.native_capture('unknown')
                entry,=capture['request']['records']
                record=entry['record']
                record['body_status']='partial'
                entry['platform_item']=dict(kind=kind,due=None,submitted=False)
                record['text'] = entry['source']['label']
                with patch.object(teaching,'_extract',side_effect=AssertionError('unexpected model')):
                    result,policy=teaching.recognize(capture['request'],app.ApiError)
                teaching.validate_current_result(capture['request'],result,policy,app.ApiError)
                item,=teaching.result_view(capture['request'],result)['tasks']
                self.assertEqual(item['content_type'],expected)
                self.assertIsNone(item['deadline']['value'])

    def test_no_tasks_and_multiple_tasks_are_distinct(self):
        request,sync=self.capture(('explicit-complete','explicit-complete'))
        first,second=sync['requests'];self.drafts[first['records'][0]['input_id']]=empty_reply(request['records'][0]['record'])
        iid=second['records'][0]['input_id'];draft=json.loads(self.drafts[iid]);draft['tasks']*=2;self.drafts[iid]=json.dumps(draft)
        self.assertEqual(self.run_request(first)['result']['status'],'no_tasks')
        batch=self.run_request(second);self.assertEqual(len(batch['items']),2)
        self.assertNotEqual(batch['items'][0]['candidate']['candidate_id'],batch['items'][1]['candidate']['candidate_id'])

    def test_another_user_cannot_run_a_captured_snapshot(self):
        _,sync=self.capture(('explicit-complete',));view=sync['requests'][0]
        self.client=build_opener(HTTPCookieProcessor(CookieJar()))
        self.call('/auth/register',dict(name='Other',email='other@example.test',password='Synthetic-password!'))
        self.call('/sources/credentials',dict(username='synthetic-course-user',password='synthetic-password'))
        with patch.object(teaching,'recognize') as model:
            self.assertEqual(self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=view['request_id']))[0],409)
        model.assert_not_called()

    def test_account_change_during_model_execution_discards_late_result(self):
        _,sync=self.capture(('explicit-complete',));view=sync['requests'][0]
        def change_account(request,ApiError):
            result=self.model(request,ApiError)
            with app.connection() as db:
                db.execute('UPDATE source_credentials SET username=? WHERE user_id=?',('different-course-account',self.uid))
            return result
        with patch.object(teaching,'recognize',side_effect=change_account):
            self.assertEqual(self.call('/recognition/retry',dict(contract_version=teaching.RUN,request_id=view['request_id']))[0],409)
        self.assertEqual(self.call('/recognition/batches')[1],[])
