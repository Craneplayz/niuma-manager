import json
import tempfile
import threading
import unittest
from http.cookiejar import CookieJar
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from unittest.mock import patch
from jsonschema import Draft202012Validator

import app
from ddl_text.adapters import AgentError
from task_planning.decomposition import ChatClient
from auth_test_support import registration_payload

CONTRACTS = Path(__file__).resolve().parent.parent / 'contracts' / 'task-decomposition'
EXAMPLES = json.loads((CONTRACTS / 'examples-v0.1.json').read_text(encoding='utf-8'))
SCHEMA = json.loads((CONTRACTS / 'schema-v0.1.json').read_text(encoding='utf-8'))


V2 = json.loads((CONTRACTS / 'examples-v0.2.json').read_text(encoding='utf-8'))

def validate_contract(name, value):
    Draft202012Validator({'$schema': SCHEMA['$schema'], '$defs': SCHEMA['$defs'],
                          '$ref': '#/$defs/' + name}).validate(value)

def assessment(complexity):
    return dict(summary='完成剩余项目工作', complexity=complexity, confidence=0.9,
                known_facts=[dict(text='需要完成项目', source='task')],
                assumptions=[], missing_information=[])


def step(identifier, title, duration, dependencies=None):
    return dict(id=identifier, title=title, outcome=title + '可检查', duration_minutes=duration,
                depends_on=dependencies or [], scheduled_start=None, scheduled_end=None,
                source_basis=['task'], assumption=False)


class TaskDecompositionApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        app.DB = Path(cls.tmp.name) / 'decomposition.sqlite3'
        app.initialize()
        cls.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}/api'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.tmp.cleanup()

    def client(self):
        return build_opener(HTTPCookieProcessor(CookieJar()))

    def call(self, client, path, data=None, method='POST'):
        request = Request(self.base + path, None if data is None else json.dumps(data).encode(),
                          {'Content-Type': 'application/json'}, method=method)
        try:
            response = client.open(request)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.loads(response.read())

    def register(self, client, email):
        account = registration_payload(dict(name='拆解测试', email=email, password='Test-password-2026'),
                                       lambda body: self.call(client, '/auth/email-code', body))
        status, _ = self.call(client, '/auth/register', account)
        self.assertEqual(status, 200)

    def save_task(self, client, task, version=0):
        return self.call(client, '/data/tasks', dict(value=[task], version=version), 'PUT')

    def test_clarification_then_preview_and_confirmed_apply(self):
        client, other = self.client(), self.client()
        self.register(client, 'decomposition@test.local')
        self.register(other, 'decomposition-other@test.local')
        task = dict(id='project', title='完成课程项目', description='实现任务页并准备展示',
                    status='not_started', plans=[], due=None,
                    subtasks=[dict(id='old', title='旧步骤', status='completed')])
        self.assertEqual(self.save_task(client, task)[0], 200)

        clarification = dict(status='needs_clarification', assessment={
            **assessment('uncertain'), 'missing_information': ['当前进度']},
            questions=[dict(id='progress', prompt='目前完成到哪一步？',
                            why='决定剩余步骤', answer_options=['尚未开始', '已有初稿'])], plan=None)
        with patch.object(app.task_decomposition, 'generate', return_value=clarification) as model:
            status, response = self.call(client, '/decomposition/proposals',
                                         dict(taskId='project', conversation=[]))
        self.assertEqual(status, 200)
        self.assertNotIn('requestId', response)
        self.assertEqual(self.call(client, '/workspace', None, 'GET')[1]['tasks']['value'][0]['subtasks'], task['subtasks'])
        self.assertEqual(model.call_args.args[0]['title'], '完成课程项目')

        ready = dict(status='ready_to_plan', assessment=assessment('multi_step'), questions=[],
                     plan=dict(goal='完成并演示课程项目', strategy='先实现再准备展示', warnings=[],
                               subtasks=[step('implementation', '完成任务页', 80),
                                         step('slides', '制作演示文稿', 40, ['implementation'])]))
        conversation = [dict(role='assistant', content='目前完成到哪一步？'),
                        dict(role='user', content='登录已完成，任务页尚未开始')]
        with patch.object(app.task_decomposition, 'generate', return_value=ready):
            status, response = self.call(client, '/decomposition/proposals',
                                         dict(taskId='project', conversation=conversation))
        self.assertEqual(status, 200)
        self.assertIn('requestId', response)
        self.assertEqual(response['taskId'], 'project')
        self.assertEqual(response['contract_version'], '0.1')
        self.assertEqual(self.call(client, '/decomposition/apply', dict(requestId=response['requestId'], taskId='other'))[0], 409)
        self.assertEqual(self.call(client, '/decomposition/apply', dict(requestId=response['requestId']))[0], 400)
        self.assertEqual(self.call(other, '/decomposition/apply', dict(requestId=response['requestId'], taskId='project'))[0], 404)
        before = self.call(client, '/workspace', None, 'GET')[1]['tasks']['value'][0]
        self.assertEqual(before['subtasks'], task['subtasks'])

        status, applied = self.call(client, '/decomposition/apply', dict(requestId=response['requestId'], taskId='project'))
        self.assertEqual(status, 200)
        updated = applied['value'][0]
        self.assertEqual(updated['subtasks'][0], task['subtasks'][0])
        self.assertEqual([item['title'] for item in updated['subtasks'][1:]], ['完成任务页', '制作演示文稿'])
        self.assertEqual(updated['estimatedMinutes'], 120)
        self.assertEqual(updated['subtasks'][2]['dependsOn'], [updated['subtasks'][1]['id']])
        self.assertEqual(self.call(client, '/decomposition/apply', dict(requestId=response['requestId'], taskId='project'))[0], 409)

    def test_completed_tasks_bad_conversation_and_stale_preview_are_rejected(self):
        client = self.client()
        self.register(client, 'decomposition-invalid@test.local')
        completed = dict(id='done', title='已完成', status='completed', plans=[], subtasks=[], due=None)
        self.assertEqual(self.save_task(client, completed)[0], 200)
        self.assertEqual(self.call(client, '/decomposition/proposals', dict(taskId='done'))[0], 400)
        self.assertEqual(self.call(client, '/decomposition/proposals',
                                   dict(taskId='done', conversation='bad'))[0], 400)

        active = dict(completed, id='active', title='进行中的项目', status='not_started')
        self.assertEqual(self.save_task(client, active, 1)[0], 200)
        ready = dict(status='ready_to_plan', assessment=assessment('multi_step'), questions=[],
                     plan=dict(goal='完成项目', strategy='分步执行', warnings=[],
                               subtasks=[step('one', '步骤一', 20), step('two', '步骤二', 20)]))
        with patch.object(app.task_decomposition, 'generate', return_value=ready):
            _, response = self.call(client, '/decomposition/proposals', dict(taskId='active'))
        changed = dict(active, description='任务已经修改')
        self.assertEqual(self.save_task(client, changed, 2)[0], 200)
        self.assertEqual(self.call(client, '/decomposition/apply', dict(requestId=response['requestId'], taskId='active'))[0], 409)

    def test_generated_compact_drafts_match_contract_and_fail_closed(self):
        client = self.client()
        self.register(client, 'compact@test.local')
        task = dict(id='p', title='上传项目', status='not_started', subtasks=[], plans=[], due=None,
                    sourceRequirements=['附带说明文件'])
        self.assertEqual(self.save_task(client, task)[0], 200)
        first = dict(title='整理说明', outcome='说明文档', minutes=15, refs=[2])
        second = dict(title='提交', outcome='有回执', minutes=5, refs=[1], after=[1])
        base = dict(summary='剩余工作', confidence=0.8)
        ready = dict(base, status='ready_to_plan', steps=[first, second])
        invalid = dict(ready, steps=[dict(first, refs=[99]), second])
        options = dict(key='stub', model='stub', endpoint='https://example.test')
        with patch.object(app.task_decomposition, 'live_options', return_value=options) as config:
            for draft in [dict(base, status='needs_clarification', questions=[dict(prompt='进度？', why='确认范围')]),
                          dict(base, status='no_split', steps=[first]), ready]:
                with patch.object(ChatClient, 'complete_json', return_value=json.dumps(draft)) as model:
                    code, response = self.call(client, '/decomposition/proposals', dict(taskId='p'))
                self.assertEqual(code, 200)
                model.assert_called_once()
                validate_contract('proposalResponse', response)
                if response['plan']:
                    step = response['plan']['subtasks'][0]
                    self.assertEqual(step['source_basis'], ['source:requirement-1'])
                    self.assertIsNone(step['scheduled_start'])
                    self.assertIsNone(step['scheduled_end'])
                else:
                    self.assertIsNone(response['plan'])
            for error, count, expected in [([json.dumps(invalid)] * 2, 2, 502),
                                           (AgentError('agent_timeout'), 1, 502),
                                           (AgentError('agent_unavailable', False, 'model_configuration'), 1, 503)]:
                with patch.object(ChatClient, 'complete_json', side_effect=error) as model:
                    code, response = self.call(client, '/decomposition/proposals', dict(taskId='p'))
                self.assertEqual((code, model.call_count), (expected, count))
                validate_contract('errorResponse', response)
            config.return_value = dict(options, key='')
            with patch.object(ChatClient, 'complete_json') as model:
                self.assertEqual(self.call(client, '/decomposition/proposals', dict(taskId='p'))[0], 503)
                model.assert_not_called()
        self.assertEqual(self.call(client, '/workspace', None, 'GET')[1]['tasks'], dict(value=[task], version=1))
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM decomposition_proposals WHERE task_id=?',
                                        ('p',)).fetchone()[0], 1)

    def test_legacy_done_task_blocks_preview_and_step_changes_until_reopened(self):
        task = dict(V2['before'], status='done', completedAt='2026-10-24',
                    subtasks=[dict(id='draft', title='准备初稿', status='pending', estimatedMinutes=20)])
        client, guard = self.account('legacy-done-steps', task)
        preview = dict(guard, taskId=task['id'], contract_version='0.2', conversation=[])
        change = dict(guard, taskId=task['id'], stepId='draft', status='completed')
        with patch.object(app.task_decomposition, 'generate', return_value=V2['no_split']['response']) as generate:
            result = self.call(client, '/decomposition/proposals', preview)
            write = self.call(client, '/decomposition/steps/status', change)
            self.assertEqual((result[0], write[0], generate.call_count), (400, 400, 0))
        saved = self.call(client, '/workspace', None, 'GET')[1]['tasks']
        self.assertEqual(saved, dict(version=guard['version'], value=[task]))
        self.assertEqual(self.save_task(client, dict(task, status='not_started', completedAt=''), guard['version'])[0], 200)
        code, updated = self.call(client, '/decomposition/steps/status', dict(change, version=guard['version'] + 1))
        self.assertEqual(code, 200)
        self.assertEqual(updated['value'][0]['subtasks'][0]['status'], 'completed')

    def test_non_actionable_tasks_do_not_reach_the_model(self):
        client = self.client()
        self.register(client, 'ineligible@test.local')
        with patch.object(app.task_decomposition, 'generate') as generate:
            for version, (fields, expected) in enumerate([(dict(content_type='notice'), 400),
                    (dict(status='completed'), 400), (dict(status='cancelled'), 400),
                    (dict(recycleBin={'status': 'not_started'}), 404)]):
                task = dict(id='p', title='无须拆解', status='not_started', subtasks=[], plans=[], due=None)
                self.assertEqual(self.save_task(client, {**task, **fields}, version)[0], 200)
                self.assertEqual(self.call(client, '/decomposition/proposals', dict(taskId='p'))[0], expected)
            generate.assert_not_called()

    def test_public_contract_examples_round_trip_without_exposing_internal_drafts(self):
        client = self.client()
        self.register(client, 'decomposition-contract@test.local')
        task = dict(id='project', title='完成课程项目', description='', status='not_started',
                    plans=[], subtasks=[], due=None)
        atomic = dict(task, id='atomic', title='提交报告')
        self.assertEqual(self.call(client, '/data/tasks', dict(value=[task, atomic], version=0), 'PUT')[0], 200)
        Draft202012Validator.check_schema(SCHEMA)
        for name in ['clarification', 'no_split', 'ready']:
            example = EXAMPLES[name]
            validate_contract('proposalRequest', example['request'])
            validate_contract('proposalResponse', example['response'])
            draft = {key: example['response'][key] for key in ['status', 'assessment', 'questions', 'plan']}
            app.task_decomposition.validate_model_draft(draft)
            with patch.object(app.task_decomposition, 'generate', return_value={**draft, 'schema_version': '0.1-internal'}):
                status, response = self.call(client, '/decomposition/proposals', example['request'])
            self.assertEqual(status, 200)
            self.assertNotIn('schema_version', response)
            validate_contract('proposalResponse', response)
            if name == 'ready':
                proposal_id = response['requestId']
                response['requestId'] = example['response']['requestId']
            self.assertEqual(response, example['response'])
        status, applied = self.call(client, '/decomposition/apply',
                                    dict(EXAMPLES['apply']['request'], requestId=proposal_id))
        self.assertEqual(status, 200)
        validate_contract('applyRequest', EXAMPLES['apply']['request'])
        validate_contract('applyResponse', EXAMPLES['apply']['response'])
        validate_contract('applyResponse', applied)
        for example in EXAMPLES['errors']:
            validate_contract('errorResponse', example['response'])
        expected = EXAMPLES['apply']['response']['value'][0]
        updated = applied['value'][0]
        for key in ['estimatedMinutes', 'title']:
            self.assertEqual(updated[key], expected[key])
        for actual, expected_step in zip(updated['subtasks'], expected['subtasks']):
            for key in ['title', 'status', 'outcome', 'estimatedMinutes', 'sourceBasis', 'assumption']:
                self.assertEqual(actual[key], expected_step[key])
        self.assertEqual(updated['subtasks'][1]['dependsOn'], [updated['subtasks'][0]['id']])
        self.assertEqual(updated['plans'], [])
        self.assertEqual(applied['value'][1], atomic)


    def account(self, name, task):
        client = self.client()
        self.register(client, name + '@test.local')
        self.assertEqual(self.save_task(client, task)[0], 200)
        workspace = self.call(client, '/workspace', None, 'GET')[1]
        guard = dict(owner=self.call(client, '/auth/me', None, 'GET')[1]['user']['id'],
                     version=workspace['tasks']['version'], generation=workspace['taskWriteGeneration'])
        return client, guard

    def test_versioned_schema_and_examples(self):
        schema = json.loads((CONTRACTS / 'schema-v0.2.json').read_text(encoding='utf-8'))
        Draft202012Validator.check_schema(schema)
        for name in ('clarification', 'ready', 'no_split', 'no_split_replan', 'apply', 'stepStatus'):
            kind = name if name in ('apply', 'stepStatus') else 'proposal'
            for side in ('request', 'response'):
                app.task_decomposition._VALIDATORS['0.2', kind + side.title()].validate(V2[name][side])
        validator = app.task_decomposition._VALIDATORS['0.2', 'proposalResponse']
        self.assertFalse(validator.is_valid(dict(V2['no_split']['response'], requestId='bad')))
        self.assertFalse(validator.is_valid(dict(V2['no_split_replan']['response'], replacedSteps=[])))

    def test_no_split_replacement_requires_receipt_scope_version_and_explicit_confirmation(self):
        task = dict(V2['before'], due={'date': '2027-03-09', 'precision': 'date'},
                    plans=[{'id': 'old-plan', 'title': '保留安排', 'isLocked': True}])
        client, guard = self.account('atomic-owner', task)
        other, other_guard = self.account('atomic-other', task)
        example = V2['no_split_replan']
        draft = {k: example['response'][k] for k in ('status', 'assessment', 'questions', 'plan')}
        with patch.object(app.task_decomposition, 'generate', return_value=draft):
            status, legacy = self.call(client, '/decomposition/proposals', dict(taskId=task['id']))
            self.assertEqual(status, 200)
            self.assertNotIn('requestId', legacy)
            status, preview = self.call(client, '/decomposition/proposals', {**example['request'], **guard})
        self.assertEqual(status, 200)
        self.assertEqual(preview, dict(example['response'], **guard, requestId=preview['requestId']))
        apply = dict(V2['apply']['request'], **guard, requestId=preview['requestId'])
        path = '/decomposition/apply'
        self.assertEqual(self.call(other, path, apply)[0], 409)
        self.assertEqual(self.call(other, path, {**apply, **other_guard})[0], 404)
        for invalid in [dict(apply, replaceStepIds=[]), dict(apply, version=2), dict(apply, generation=1),
                        dict(taskId=task['id'], requestId=preview['requestId'])]:
            self.assertEqual(self.call(client, path, invalid)[0], 409)
        self.assertEqual(self.call(client, '/workspace', None, 'GET')[1]['tasks']['value'], [task])
        with patch.object(app.task_operations, 'write_tasks', side_effect=RuntimeError('synthetic storage failure')):
            self.assertEqual(self.call(client, path, apply)[0], 502)
        self.assertEqual(self.call(client, '/workspace', None, 'GET')[1]['tasks']['value'], [task])
        code, saved = self.call(client, path, apply)
        self.assertEqual(code, 200)
        self.assertEqual(self.call(client, path, apply)[0], 409)
        original, added = saved['value'][0]['subtasks']
        self.assertEqual(original, task['subtasks'][0])
        self.assertEqual(added, dict(V2['apply']['response']['value'][0]['subtasks'][1], id=added['id']))
        self.assertEqual(saved['value'][0], dict(task, subtasks=[original, added], estimatedMinutes=5))
        self.assertEqual(self.call(client, '/workspace', None, 'GET')[1]['tasks'], saved)
        self.assertEqual(self.call(other, '/workspace', None, 'GET')[1]['tasks']['value'], [task])
        finish = dict(V2['stepStatus']['request'], owner=guard['owner'], stepId=added['id'])
        code, saved = self.call(client, '/decomposition/steps/status', finish)
        self.assertEqual(code, 200)
        self.assertEqual(saved['value'][0]['estimatedMinutes'], 0)
        self.assertEqual(saved['value'][0]['status'], 'not_started')
        with patch.object(app.task_decomposition, 'generate', return_value=draft):
            code, advice = self.call(client, '/decomposition/proposals',
                                     dict(example['request'], **guard) | dict(version=3))
        self.assertEqual(code, 200)
        self.assertNotIn('requestId', advice)

    def test_dependency_order_no_op_reopen_and_two_browser_writers(self):
        task = dict(V2['before'], subtasks=EXAMPLES['apply']['response']['value'][0]['subtasks'])
        client, guard = self.account('two-windows', task)
        other, _ = self.account('two-windows-other', task)
        path = '/decomposition/steps/status'
        first, second = [dict(guard, taskId=task['id'], stepId=s['id'], status='completed') for s in task['subtasks']]
        self.assertEqual(self.call(client, path, second)[0], 409)
        self.assertEqual(self.call(other, path, first)[0], 409)
        self.assertEqual(self.call(client, path, dict(first, generation=3))[0], 409)
        self.assertEqual(self.call(client, path, dict(first, status='done'))[0], 400)
        self.assertEqual(self.call(client, path, dict(first, stepId='not-here'))[0], 404)
        window = self.client()
        self.assertEqual(self.call(window, '/auth/login', dict(email='two-windows@test.local',
                                                            password='Test-password-2026'))[0], 200)
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda c: self.call(c, path, first), [client, window]))
        self.assertEqual(sorted(code for code, _ in replies), [200, 409])
        written = next(s for code, s in replies if code == 200)
        self.assertEqual(written['value'][0]['estimatedMinutes'], 40)
        self.assertEqual(self.call(client, path, dict(first, version=2)), (200, written))
        status, both = self.call(window, path, dict(second, version=2))
        self.assertEqual(status, 200)
        self.assertTrue(all(s['completedAt'] for s in both['value'][0]['subtasks']))
        self.assertEqual(both['value'][0]['status'], 'not_started')
        self.assertEqual(self.call(client, path, dict(first, status='pending', version=3))[0], 409)
        self.assertEqual(self.call(client, path, dict(second, status='pending', version=3))[0], 200)
        code, reopened = self.call(window, path, dict(first, status='pending', version=4))
        self.assertEqual((code, reopened['version']), (200, 5))
        self.assertEqual(reopened['value'][0], dict(task, estimatedMinutes=120))
        self.assertEqual(self.call(client, '/workspace', None, 'GET')[1]['tasks'], reopened)

    def test_replan_matches_only_explicit_deliverables_once_and_keeps_history(self):
        completed = dict(id='done', title='生成图表', outcome='第一组数据图表', status='completed',
                         history=['v1'], completedAt='2026-11-30T19:15:00+08:00')
        unknown = dict(id='legacy', title='生成图表', status='completed')
        task = dict(V2['before'], subtasks=[completed, unknown, V2['before']['subtasks'][1]])
        client, guard = self.account('same-title', task)
        items = [dict(step('a', '生成图表', 30), outcome='第一组数据图表'),
                 dict(step('b', '生成图表', 45, ['a']), outcome='第二组数据图表'),
                 dict(step('c', '生成图表', 5, ['b']), outcome='第一组数据图表')]
        draft = dict(status='ready_to_plan', assessment=assessment('multi_step'), questions=[],
                     plan=dict(goal='结果', strategy='按组完成', warnings=[], subtasks=items))
        request = dict(guard, taskId=task['id'], contract_version='0.2')
        with patch.object(app.task_decomposition, 'generate', return_value=draft):
            status, preview = self.call(client, '/decomposition/proposals', request)
        self.assertEqual(status, 200)
        self.assertEqual(preview['completedMatches'], {'a': 'done'})
        self.assertEqual(preview['replacedSteps'], task['subtasks'][2:])
        apply = dict(request, requestId=preview['requestId'], replaceStepIds=['old'])
        status, saved = self.call(client, '/decomposition/apply', apply)
        self.assertEqual(status, 200)
        updated = saved['value'][0]
        self.assertEqual(updated['subtasks'][:2], [completed, unknown])
        new, again = updated['subtasks'][2:]
        self.assertEqual((new['status'], new['outcome'], new['dependsOn']), ('pending', '第二组数据图表', ['done']))
        self.assertEqual((again['status'], again['dependsOn']), ('pending', [new['id']]))
        self.assertEqual(updated['estimatedMinutes'], 50)

    def test_inflight_changes_and_corrupt_legacy_dependencies_do_not_overwrite(self):
        task = V2['before']
        client, guard = self.account('inflight', task)
        def generate(*args):
            self.assertEqual(self.save_task(client, dict(task, title='修改后'), 1)[0], 200)
            return V2['ready']['response']
        with patch.object(app.task_decomposition, 'generate', side_effect=generate):
            self.assertEqual(self.call(client, '/decomposition/proposals',
                                       {**V2['no_split_replan']['request'], **guard})[0], 409)
        bad = dict(task, subtasks=[dict(id='one', title='甲', status='pending', dependsOn=['two']),
                                   dict(id='two', title='乙', status='pending', dependsOn=['one'])])
        self.assertEqual(self.save_task(client, bad, 2)[0], 200)
        self.assertEqual(self.call(client, '/decomposition/steps/status', dict(guard, taskId='atomic',
                                                    stepId='one', version=3, status='completed'))[0], 409)
        self.assertEqual(self.call(client, '/workspace', None, 'GET')[1]['tasks']['value'], [bad])


if __name__ == '__main__':
    unittest.main()
