"""Exercise opt-in synthetic drafts through the API, background worker and normal compilers."""
from contextlib import redirect_stderr
from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

import app
import manage_environment as manager
import runtime_environment as runtime
from server import model_experiment
from test_task_operations import AccountHttpFixture


ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / 'contracts'


def validate_proposal(schema_path, proposal):
    schema = json.loads((CONTRACTS / schema_path).read_text())
    Draft202012Validator({**schema, '$ref':'#/$defs/proposalResponse'}).validate(proposal)


class StubBoundaryTests(unittest.TestCase):
    def test_disabled_by_default_fail_closed_on_production_unmanaged_invalid_or_missing(self):
        with patch.dict(os.environ, clear=True):
            self.assertIsNone(runtime.stub_model())
            os.environ['NIUMA_STUB_MODEL'] = '1'
            for environment in (None,'production'):
                if environment:
                    os.environ['NIUMA_ENVIRONMENT'] = environment
                with patch.object(runtime,'validate_storage') as storage:
                    with self.assertRaisesRegex(ValueError, 'requires explicit'):
                        app.initialize()
                    storage.assert_not_called()
            for name in ('test','development'):
                os.environ['NIUMA_ENVIRONMENT'] = name
                self.assertEqual(runtime.stub_model().options['model'],'local-stub')
                with self.assertRaisesRegex(ValueError,'Live model disabled'):
                    runtime.model_env_path()
                with patch.dict(sys.modules, {'environment_tools.stub_model':None}):
                    with self.assertRaisesRegex(ValueError, 'source tools'):
                        runtime.stub_model()
            os.environ['NIUMA_STUB_MODEL'] = 'yes'
            with self.assertRaises(ValueError):
                runtime.stub_model()
            os.environ['NIUMA_STUB_MODEL'] = '0'
            self.assertIsNone(runtime.stub_model())

    def test_explicit_native_switch_and_release_exclusions(self):
        with redirect_stderr(io.StringIO()), patch.object(manager,'read_config') as config:
            for args in (['api','production'], ['local','production'], ['build','test'], ['up','test'], ['web','test']):
                with self.assertRaises(SystemExit):
                    manager.main([*args,'--stub-model'])
            config.assert_not_called()
            config.return_value = (ROOT, manager.defaults('development'))
            with patch.object(manager, 'local_environment', return_value={}), patch.object(manager.subprocess,'call') as run:
                manager.main(['api','development','--stub-model'])
                self.assertEqual(run.call_args.kwargs['env']['NIUMA_STUB_MODEL'],'1')
            with patch.object(manager, 'local_servers') as launch:
                manager.main(['local','test','--stub-model'])
                self.assertTrue(launch.call_args.kwargs['stub_model'])
        with patch.dict(os.environ, NIUMA_STUB_MODEL='1'):
            self.assertNotIn('NIUMA_STUB_MODEL',manager.clean_environment())
        rules = (ROOT/'server/deploy/Dockerfile.dockerignore').read_text().splitlines()
        for name in ('server/environment_tools','server/test_stub_model.py'):
            self.assertIn(name,rules)
            self.assertFalse(any(line.startswith('!') for line in rules[rules.index(name)+1:]))


class StubApiTests(AccountHttpFixture, unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, NIUMA_ENVIRONMENT='development', NIUMA_STUB_MODEL='1',
                         HARNESS_URL='http://127.0.0.1:1', TEXT_HARNESS_URL='http://127.0.0.1:1')
        env.start()
        self.addCleanup(env.stop)
        super().setUp()
        for module, attr in [(app.task_decomposition,'live_options'), (app.planning,'live_options'),
                             (app.recognition,'live_options'), (app.recognition,'urlopen'), (app.planning,'urlopen'),
                             (model_experiment,'assignment')]:
            guard = patch.object(module, attr, side_effect=AssertionError('live route reached'))
            guarded = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(guarded.assert_not_called)

    def tearDown(self):
        app.text_jobs.wait_for_jobs(app.DB)
        super().tearDown()

    def post(self,path,body):
        status, result = self.call(path,body)
        self.assertEqual(status,200,result)
        return result

    def test_quick_entry_to_clarification_steps_mixed_planning_and_apply(self):
        self.assertTrue(self.call('/version')[1]['stubModel'])
        now = datetime.now(app.TZ)
        deadline = (now + timedelta(days=8)).date().isoformat()
        text = f'追问 课程项目 {deadline}。单步 交表 {deadline}。多步 练习 35分钟 {deadline}。'
        sample = json.loads((CONTRACTS/'text-to-app/text-contract-v0.2.json').read_text())['request']['records'][0]
        record = dict(sample, text=text, platform='manual', collected_at=now.isoformat())
        request = dict(contract_version='0.2',request_id='quick-add:stub',records=[record])
        jobs = '/recognition/text-jobs'
        self.post(jobs,request)
        app.text_jobs.wait_for_jobs(app.DB)
        job = self.call(jobs)[1]['jobs'][0]
        self.assertEqual(job['state'],'success',job)
        self.post(jobs,request)
        batch = self.call('/recognition/batches')[1][0]
        app.recognition.validate_result(request,batch['result'])
        for item in batch['result']['tasks']:
            self.assertIn(item['evidence'][0]['quote'],text)
        tasks = self.call('/workspace')[1]['tasks']
        self.assertEqual(len(tasks['value']),3)
        self.assertTrue(all(task['due']['date']==deadline for task in tasks['value']))
        self.assertNotIn('tasks',self.call('/workspace',user='bob')[1])
        ids = {task['title'][:2]:task['id'] for task in tasks['value']}
        guard = dict(owner='alice',generation=0,version=tasks['version'])
        def preview(keyword, **fields):
            response = self.post('/decomposition/proposals',dict(guard, contract_version='0.2',
                                                                 taskId=ids[keyword], **fields))
            validate_proposal('task-decomposition/schema-v0.2.json', response)
            return response
        question = preview('追问')
        self.assertEqual(question['status'],'needs_clarification')
        self.assertIsNone(question['plan'])
        self.assertEqual(preview('单步')['status'],'no_split')
        multiple = preview('多步')
        self.assertEqual(multiple['status'],'ready_to_plan')
        self.assertEqual(multiple['plan'],preview('多步')['plan'])
        self.assertEqual(len(multiple['plan']['subtasks']),3)
        answered = preview('追问',conversation=[dict(role='assistant',content=question['questions'][0]['prompt']),
                                               dict(role='user',content='已有初稿')])
        self.assertEqual(len(answered['plan']['subtasks']),2)
        self.assertIn('conversation:1',answered['plan']['subtasks'][0]['source_basis'])
        updated = self.post('/decomposition/apply',dict(guard,contract_version='0.2',taskId=ids['追问'],
                                                         requestId=answered['requestId'],replaceStepIds=[]))
        guard['version'] = updated['version']
        proposal = self.post('/planning/proposals',dict(guard,taskIds=list(ids.values())))
        validate_proposal('task-planning/api-schema.json',proposal)
        self.assertEqual(proposal['estimates'],{ids['追问']:30,ids['单步']:10,ids['多步']:35})
        self.assertTrue(proposal['blocks'])
        self.post('/planning/apply',dict(guard,requestId=proposal['requestId']))
        self.assertTrue(all(t['plans'] for t in self.call('/workspace')[1]['tasks']['value']))

    def test_stub_disabled_does_not_substitute_drafts_or_accept_an_http_switch(self):
        self.assertEqual(self.write()[0],200)
        with patch.dict(os.environ,NIUMA_STUB_MODEL='0'):
            self.assertNotIn('stubModel',self.call('/version?stubModel=1')[1])
            with patch.object(model_experiment,'assignment',return_value=None), \
                    patch.object(app.task_decomposition,'live_options',return_value=dict(key='')) as options:
                status, _ = self.call('/decomposition/proposals',dict(taskId='a'))
                self.assertEqual(status,503)
                options.assert_called_once()
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM decomposition_proposals').fetchone()[0],0)

    def test_quick_date_no_deadline_and_no_tasks(self):
        request = json.loads((CONTRACTS/'text-to-app/text-contract-v0.2.json').read_text())['request']
        record = dict(request['records'][0],platform='manual',collected_at='2026-12-30T16:30:00Z')
        request.update(request_id='quick-add:date', records=[
            dict(record,input_id=str(i),text=text) for i,text in enumerate(('明天提交报告','整理课堂笔记','无任务'))])
        batches = self.post('/recognition/batches',request)
        result = batches[0]['result']
        app.recognition.validate_result(request,result)
        self.assertEqual([r['status'] for r in result['record_results']],['success','success','no_tasks'])
        self.assertEqual([t['deadline']['value'] for t in result['tasks']],['2027-01-01',None])
        self.assertEqual(len(self.call('/workspace')[1]['tasks']['value']),2)


if __name__ == '__main__':
    unittest.main()
