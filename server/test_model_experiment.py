"""Isolated HTTP and SQLite acceptance for online evaluation."""
import io
import json
import os
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, build_opener
from unittest import TestCase
from unittest.mock import patch

import app
from server import model_experiment as experiment, operations


class ModelExperimentTests(TestCase):
    def setUp(self):
        from test_usage import UsageTests
        UsageTests.setUp(self)
        self.addCleanup(UsageTests.tearDown, self)
        config=patch.dict(os.environ, NIUMA_EXPERIMENT_ID='test-models', NIUMA_EXPERIMENT_SALT='x'*40,
                          NIUMA_EXPERIMENT_B_KEY='synthetic-alt', NIUMA_EXPERIMENT_B_MODEL='google/gemini-3.1-flash-lite',
                          NIUMA_EXPERIMENT_B_ENDPOINT='https://api.modelink.ai/v1', NIUMA_EXPERIMENT_ACCOUNTS=self.uid)
        config.start()
        self.addCleanup(config.stop)

    def call(self, *args, **kwargs):
        from test_usage import UsageTests
        return UsageTests.call(self,*args,**kwargs)

    def result(self, module, status='success', observed=True, tokens=()):
        base=dict(provider='qiniu',key='synthetic-not-stored',model='deepseek/deepseek-v4.1-flash',endpoint='https://api.qnaigc.com/v1')
        def evaluate():
            selected=experiment.options(base)
            expected=os.environ['NIUMA_EXPERIMENT_B_MODEL'] if experiment.feedback_assignment(self.uid)['arm']=='B' else base['model']
            self.assertEqual(selected['model'],expected)
            self.assertEqual(selected['key'],'synthetic-alt' if expected!=base['model'] else base['key'])
            self.assertEqual(experiment.assignment(self.uid),experiment.assignment(self.uid))
            if observed:operations.emit('model_call')
            for count in tokens:
                self.assertTrue(operations.producer(dict(contract_version='producer-observation/0.1',
                    stage='model_call',duration_ms=1,result_code='ok',input_tokens=None,
                    output_tokens=None,total_tokens=count)))
            return {'status':status,'private':'not stored'}
        with app.connection() as db:
            result, receipt = experiment.run(db,self.uid,module,evaluate)
            if status!='rejected':experiment.accept(db,receipt,status)
            db.commit()
            return result

    def test_result_feedback_prompt_and_access(self):
        self.assertTrue(self.call('/usage/visit',{})[1]['modelExperiment'])
        self.result('text',tokens=(10,))
        self.result('estimation',status='rejected')
        self.result('estimation',observed=False)
        self.result('text',status='failed')
        first=self.call('/usage/model-experiment')[1]
        self.assertEqual(len(first['results']),1)
        self.assertFalse(first['promptDue'])
        self.result('decomposition','ready_to_plan')
        second=self.call('/usage/model-experiment')[1]
        self.assertFalse(second['promptDue'])
        self.assertEqual([r['ordinal'] for r in second['results']],[2,1])
        receipt=second['results'][0]['id']
        self.assertIsNone(self.call('/usage/model-experiment/prompt',{})[1]['result'])
        first_id=first['results'][0]['id']
        self.assertEqual(self.call('/usage/model-experiment',{'id':first_id,'score':5})[0],200)
        self.assertEqual(self.call('/usage/model-experiment',{'id':receipt,'score':2})[0],200)
        self.assertEqual(self.call('/usage/model-experiment',{'id':receipt,'score':6})[0],400)
        self.assertEqual(self.call('/usage/model-experiment',{'id':receipt,'score':True})[0],400)
        self.assertEqual(self.call('/usage/model-experiment',{'id':receipt,'score':3,'message':'禁止'})[0],400)
        self.assertEqual(self.call('/admin/model-experiment')[0],401)
        with patch.dict(os.environ,NIUMA_ADMIN_USER_IDS=self.uid):
            self.assertEqual(self.call('/admin/auth/login',{'email':'usage@example.test','password':'Usage-Test-2026!'})[0],200)
            admin=self.call('/admin/model-experiment')[1]['rows']
        self.assertEqual(sum(row['attempts'] for row in admin),4)
        self.assertEqual(sum(row['tokens'] or 0 for row in admin),10)
        self.assertEqual(sum(row['missingCalls'] for row in admin),4)
        self.assertEqual(sum(row['feedback'] for row in admin),2)
        self.assertEqual(sum(row['score5'] or 0 for row in admin),1)
        self.assertEqual(sum(row['score2'] or 0 for row in admin),1)
        self.assertNotIn('synthetic-not-stored',str(admin))
        self.client=build_opener(HTTPCookieProcessor(CookieJar()))
        self.call('/auth/register',{'name':'Other','email':'other@example.test','password':'Usage-Test-2026!'})
        self.assertEqual(self.call('/usage/model-experiment')[1]['results'],[])
        self.assertEqual(self.call('/usage/model-experiment',{'id':receipt,'score':5})[0],404)

    def test_baseline_results_can_be_rated_with_ab_disabled(self):
        with patch.dict(os.environ, NIUMA_EXPERIMENT_B_KEY='',
                        NIUMA_ENABLE_MODEL_FEEDBACK='1'):
            self.assertIsNone(experiment.assignment(self.uid))
            self.assertTrue(self.call('/usage/visit',{})[1]['modelExperiment'])
            self.result('text')
            self.assertFalse(self.call('/usage/model-experiment')[1]['promptDue'])
            self.result('teaching',status='no_tasks')
            self.assertTrue(self.call('/usage/model-experiment')[1]['promptDue'])
            result=self.call('/usage/model-experiment/prompt',{})[1]['result']
            self.assertEqual(result['ordinal'],2)
            self.assertEqual(result['preview'],[])
            self.assertEqual(self.call('/usage/model-experiment',{'id':result['id'],'score':4})[0],200)
            with patch.dict(os.environ,NIUMA_ADMIN_USER_IDS=self.uid):
                self.assertEqual(self.call('/admin/auth/login',{'email':'usage@example.test','password':'Usage-Test-2026!'})[0],200)
                rows=self.call('/admin/model-experiment')[1]['rows']
            self.assertEqual({r['arm'] for r in rows},{'baseline'})
            self.assertEqual(sum(r['feedback'] for r in rows),1)

    def test_recognition_prompt_is_offered_every_two_accepted_results(self):
        for ordinal,module in enumerate(('text','teaching','text','teaching'),1):
            with self.subTest(ordinal=ordinal,module=module):
                self.result(module,status='no_tasks')
                expected=ordinal%2==0
                self.assertEqual(self.call('/usage/model-experiment')[1]['promptDue'],expected)
                result=self.call('/usage/model-experiment/prompt',{})[1]['result']
                if expected:
                    self.assertEqual(result['ordinal'],ordinal)
                    self.assertEqual(result['preview'],[])
                else:
                    self.assertIsNone(result)
                self.assertIsNone(self.call('/usage/model-experiment/prompt',{})[1]['result'])
                self.assertFalse(self.call('/usage/model-experiment')[1]['promptDue'])

    def test_alternative_is_fixed_and_unenrolled_uses_baseline(self):
        with patch.object(experiment,'actor',return_value='1'*64):
            self.result('teaching')
        self.assertIsNone(experiment.assignment('not-enrolled'))
        with patch.dict(os.environ,NIUMA_EXPERIMENT_B_ENDPOINT='https://example.test/v1'):
            self.assertIsNone(experiment.assignment(self.uid))

    def test_corrected_experiment_decomposition_through_remaining_work_calendar(self):
        from ddl_text import chat_client

        day = (app.datetime.now(app.TZ) + app.timedelta(days=2)).date().isoformat()
        task = dict(id='report', title='交报告', status='not_started', plans=[], subtasks=[],
                    due=dict(date=day, precision='date'))
        self.assertEqual(self.call('/data/tasks', dict(value=[task], version=0), 'PUT')[0], 200)
        guard = dict(owner=self.uid, generation=0, version=1)
        request = dict(guard, contract_version='0.2', taskId='report')
        compact = dict(status='ready_to_plan', summary='完成报告并提交', confidence=0.9, facts=[1],
                       steps=[dict(title='写报告', outcome='可提交的文件', minutes=40, refs=[1]),
                              dict(title='上传', outcome='有提交回执', minutes=5, refs=[1], after=[1])])

        def response(content):
            return io.BytesIO(json.dumps(dict(usage={'total_tokens': 10}, choices=[
                dict(finish_reason='stop', message={'content': json.dumps(content)})])).encode())

        with patch.dict(os.environ, DDL_PROVIDER='qiniu', QINIU_API_KEY='synthetic-base'), \
                patch.object(chat_client, 'build_opener') as transport:
            transport.return_value.open.side_effect = [response(dict(compact, facts=[999])), response(compact)]
            code, preview = self.call('/decomposition/proposals', request)
            self.assertEqual(code, 200, preview)
            self.assertEqual(transport.return_value.open.call_count, 2)
        code, result = self.call('/decomposition/apply', dict(request, requestId=preview['requestId'], replaceStepIds=[]))
        self.assertEqual(code, 200, result)
        write, submit = result['value'][0]['subtasks']
        guard['version'] = result['version']
        code, result = self.call('/decomposition/steps/status',
                                 dict(guard, taskId='report', stepId=write['id'], status='completed'))
        self.assertEqual(code, 200, result)
        guard['version'] = result['version']
        with patch.object(app.planning, 'live_options', side_effect=AssertionError('unexpected estimation')):
            code, proposal = self.call('/planning/proposals', dict(guard, taskIds=['report'], availability={
                'startTime': '19:00', 'endTime': '22:00', 'weekdays': list(range(7))}))
        self.assertEqual(code, 200, proposal)
        self.assertEqual(proposal['estimates'], {'report': 5})
        self.assertEqual(self.call('/planning/apply', dict(guard, requestId=proposal['requestId']))[0], 200)
        task = self.call('/workspace')[1]['tasks']['value'][0]
        self.assertEqual((task['status'], task['due']['date']), ('not_started', day))
        self.assertEqual(task['subtasks'][0]['status'], 'completed')
        self.assertEqual(task['plans'][0]['stepId'], submit['id'])
        self.assertEqual(task['plans'][0]['proposalId'], proposal['requestId'])
        with operations.connection(app.DB) as db:
            rows = db.execute('SELECT module,status,tokens,known_calls FROM model_exposures').fetchall()
        self.assertEqual([tuple(row) for row in rows], [('decomposition', 'ready_to_plan', 20, 2)])

    def test_experiment_estimates_only_unknown_tasks_and_keeps_confirmed_minutes(self):
        from ddl_text import chat_client

        date = (app.datetime.now(app.TZ)+app.timedelta(days=2)).date().isoformat()
        known = dict(id='known', title='已确认图表步骤', status='not_started', plans=[],
                     due=dict(date=date, precision='date'), subtasks=[
                         dict(id='done', status='completed', estimatedMinutes=35),
                         dict(id='chart', status='pending', estimatedMinutes=45)])
        unknown = dict(known, id='unknown', title='尚未估时的任务', subtasks=[])
        self.assertEqual(self.call('/data/tasks', {'value':[known, unknown], 'version':0}, 'PUT')[0], 200)

        def response(estimates):
            return io.BytesIO(json.dumps({'usage':{'total_tokens':10}, 'choices':[
                {'finish_reason':'stop', 'message':{'content':json.dumps({'estimates':estimates})}}]}).encode())

        with patch.dict(os.environ, DDL_PROVIDER='qiniu', QINIU_API_KEY='synthetic-base', HARNESS_URL=''), \
                patch.object(chat_client, 'build_opener') as transport:
            transport.return_value.open.side_effect = [response({'unknown':30}),
                                                       response({'unknown':30, 'known':999}),
                                                       HTTPError('https://synthetic.invalid', 429, 'quota', {}, io.BytesIO())]
            status, preview = self.call('/planning/proposals', {'availability':{
                'startTime':'19:00', 'endTime':'22:00', 'weekdays':list(range(7))}})
            self.assertEqual(status, 200)
            self.assertEqual(preview['estimates'], {'known':45, 'unknown':30})
            sent = json.loads(transport.return_value.open.call_args.args[0].data)
            payload = json.loads(sent['messages'][1]['content'])
            self.assertEqual([task['id'] for task in payload['tasks']], ['unknown'])
            self.assertEqual(self.call('/planning/proposals', {})[0], 502)
            status, partial = self.call('/planning/proposals', {})
            self.assertEqual(status, 200, partial)
            self.assertEqual(partial['estimates'], {'known':45})
            self.assertIn(dict(taskId='unknown', reason='no_estimate', missingMinutes=None), partial['shortfalls'])
            self.assertEqual(transport.return_value.open.call_count, 3)
        with operations.connection(app.DB) as db:
            self.assertEqual([tuple(row) for row in db.execute(
                'SELECT status,ordinal FROM model_exposures ORDER BY rowid')],
                [('success', 1), ('failed', None), ('failed', None)])
        results = self.call('/usage/model-experiment')[1]['results']
        self.assertEqual([(item['module'], item['ordinal']) for item in results], [('estimation', 1)])
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], [known, unknown])
        self.assertEqual(self.call('/planning/apply', {'requestId':preview['requestId']})[0], 200)
        updated = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual(updated[0]['subtasks'], known['subtasks'])
        self.assertTrue(updated[0]['plans'])

    def test_all_accounts_can_use_b_only_with_same_baseline_endpoint(self):
        base=dict(provider='qiniu',key='synthetic',model='baseline',endpoint='https://api.qnaigc.com/v1')
        with patch.dict(os.environ, NIUMA_EXPERIMENT_ALL_ACCOUNTS='1',
                        NIUMA_EXPERIMENT_ACCOUNTS='', NIUMA_EXPERIMENT_B_KEY='',
                        NIUMA_EXPERIMENT_USE_BASE_CREDENTIAL='1', DDL_PROVIDER='qiniu',
                        DDL_ENDPOINT=base['endpoint'], NIUMA_EXPERIMENT_B_ENDPOINT=base['endpoint']):
            with patch.object(experiment,'actor',return_value='1'*64):
                entry=experiment.assignment('another-account')
            self.assertEqual(entry['arm'],'B')
            token=experiment._current.set(entry)
            try:
                self.assertEqual(experiment.options(base)['model'], os.environ['NIUMA_EXPERIMENT_B_MODEL'])
                self.assertEqual(experiment.options(base)['key'],base['key'])
                changed=dict(base,endpoint='https://api.modelink.ai/v1')
                self.assertEqual(experiment.options(changed),changed)
            finally:
                experiment._current.reset(token)
            with patch.dict(os.environ,NIUMA_EXPERIMENT_B_ENDPOINT='https://api.modelink.ai/v1'):
                self.assertIsNone(experiment.assignment('another-account'))

    def test_one_account_receives_and_rates_results_from_both_arms(self):
        base=dict(provider='qiniu',key='synthetic',model='baseline',endpoint='https://api.qnaigc.com/v1')
        def evaluate():
            selected=experiment.options(base)
            self.assertEqual(experiment.options(base),selected)
            operations.emit('model_call')
            return selected['model']
        with patch.dict(os.environ, NIUMA_EXPERIMENT_RANDOMIZE_RESULTS='1'), \
                patch.object(experiment.secrets,'randbelow',side_effect=[0,1]):
            with app.connection() as db:
                for expected in (base['model'],os.environ['NIUMA_EXPERIMENT_B_MODEL']):
                    actual,receipt=experiment.run(db,self.uid,'text',evaluate)
                    self.assertEqual(actual,expected)
                    experiment.accept(db,receipt,'success')
                    db.commit()
        result=self.call('/usage/model-experiment')[1]
        self.assertEqual([row['ordinal'] for row in result['results']],[2,1])
        self.assertFalse(result['promptDue'])
        for row in result['results']:
            self.assertEqual(self.call('/usage/model-experiment',{'id':row['id'],'score':4})[0],200)
        with patch.dict(os.environ,NIUMA_ADMIN_USER_IDS=self.uid):
            self.assertEqual(self.call('/admin/auth/login',{'email':'usage@example.test','password':'Usage-Test-2026!'})[0],200)
            rows=self.call('/admin/model-experiment')[1]['rows']
        self.assertEqual([(r['arm'],r['feedback']) for r in rows],[('A',1),('B',1)])

    def test_legacy_exposures_keep_ratings_and_usage_on_upgrade(self):
        with operations.connection(app.DB) as db:
            experiment.initialize(db)
            db.execute('ALTER TABLE model_exposures DROP COLUMN known_calls')
            db.executemany('''INSERT INTO model_exposures VALUES
                (?, ?, ?, 'A', 'text', 'legacy', strftime('%s','now'), 25,'success',2,?,?,?,0)''',
                [('1'*32,'test-models',experiment.actor(self.uid,'test-models'),13,5,1),
                 ('2'*32,'test-models',experiment.actor(self.uid,'test-models'),None,2,2)])
        with patch.dict(os.environ,NIUMA_ADMIN_USER_IDS=self.uid):
            self.assertEqual(self.call('/admin/auth/login',{'email':'usage@example.test','password':'Usage-Test-2026!'})[0],200)
            row, = self.call('/admin/model-experiment')[1]['rows']
        self.assertEqual((row['tokens'],row['measuredCalls'],row['missingCalls'],row['feedback']),(13,2,2,2))
        self.result('text')
        self.assertEqual([r['score'] for r in self.call('/usage/model-experiment')[1]['results']],[None,2,5])

    def test_planning_commit_and_decomposition_capture_actual_transport_usage(self):
        from ddl_text import chat_client
        from test_task_decomposition_api import EXAMPLES

        task = dict(id='project',title='课程项目',description='',status='not_started',plans=[],subtasks=[],
                    due=dict(date=(app.datetime.now(app.TZ)+app.timedelta(days=2)).date().isoformat(),precision='date'))
        self.assertEqual(self.call('/data/tasks',{'value':[task],'version':0},'PUT')[0],200)
        draft = {k:EXAMPLES['clarification']['response'][k] for k in ('status','assessment','questions','plan')}
        compact = dict(status=draft['status'], summary=draft['assessment']['summary'],
                       confidence=draft['assessment']['confidence'], facts=[1], assumptions=[],
                       questions=[dict(prompt=q['prompt'], why=q['why'], options=q['answer_options'])
                                  for q in draft['questions']])
        def response(content):
            return io.BytesIO(json.dumps({'usage':{'total_tokens':10},'choices':[
                {'finish_reason':'stop','message':{'content':json.dumps(content)}}]}).encode())

        with patch.dict(os.environ,DDL_PROVIDER='qiniu',QINIU_API_KEY='synthetic-base',HARNESS_URL=''), \
                patch.object(chat_client,'build_opener') as transport:
            transport.return_value.open.side_effect=[
                response({'estimates':{'project':30}}), response({'estimates':{'project':30}}),
                response({'estimates':{'project':30}}), response(compact)]
            with patch.object(app.planning_api,'validate_proposal',side_effect=ValueError):
                self.assertEqual(self.call('/planning/proposals',{})[0],502)
            with patch.object(app.timetable,'read',side_effect=[{'version':0,'value':[]},{'version':0,'value':[]},{'version':1,'value':[]}]):
                self.assertEqual(self.call('/planning/proposals',{})[0],409)
            self.assertEqual(self.call('/usage/model-experiment')[1]['results'],[])
            self.assertEqual(self.call('/planning/proposals',{})[0],200)
            self.assertEqual(self.call('/decomposition/proposals',{'taskId':'project'})[0],200)
        results = self.call('/usage/model-experiment')[1]['results']
        self.assertEqual([result['module'] for result in results],['decomposition','estimation'])
        with operations.connection(app.DB) as db:
            self.assertEqual([tuple(row) for row in db.execute(
                'SELECT status,tokens,known_calls,ordinal FROM model_exposures ORDER BY rowid')],
                [('rejected',10,1,None),('rejected',10,1,None),('success',10,1,1),('needs_clarification',10,1,2)])
