"""Planning through the real account API, with synthetic model transports."""
import copy
import hashlib
import io
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

from jsonschema import Draft202012Validator, FormatChecker, ValidationError

import app
from auth_test_support import registration_payload
import planning
from server.model_queue import ModelQueue
from ddl_text.adapters import AgentError
from ddl_text.codex_client import ENV_KEYS


CONTRACT = Path(__file__).resolve().parents[1] / 'contracts' / 'task-planning'
SCHEMA = json.loads((CONTRACT / 'api-schema.json').read_text(encoding='utf-8'))


def validate(name, item):
    Draft202012Validator({**SCHEMA, '$ref': '#/$defs/' + name}, format_checker=FormatChecker()).validate(item)


class PlanningRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.original_db = app.DB
        app.DB = Path(cls.folder.name) / 'planning.sqlite3'
        app.initialize()
        cls.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = 'http://127.0.0.1:%d/api' % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        app.DB = cls.original_db
        cls.folder.cleanup()

    def setUp(self):
        self.env = patch.dict(planning.os.environ, {**dict.fromkeys(ENV_KEYS, ''),
            'HARNESS_URL': '', 'HARNESS_TOKEN': '', 'DDL_PROVIDER': 'qiniu'})
        self.env.start()
        self.addCleanup(self.env.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = patch.object(planning, 'ROOT', Path(folder.name))
        self.root.start()
        self.addCleanup(self.root.stop)
        day = (app.datetime.now(app.TZ) + app.timedelta(days=1)).date().isoformat()
        self.task = dict(id='synthetic', title='报告', description='合成测试，不是私人作业',
                         status='not_started', plans=[], subtasks=[], due=dict(date=day, precision='date'))
        self.estimate_input = dict(id='synthetic', title='报告', status='not_started', due=self.task['due'])
        self.proposal = dict(estimates={'synthetic': 60}, blocks=[dict(taskId='synthetic', title='写报告',
            startAt=day+'T19:00:00+08:00', endAt=day+'T20:00:00+08:00')], warnings=[])
        self.client = self.new_client(self.id())

    def call(self, client, path, data=None, method=None):
        try:
            response = client.open(Request(self.base + path,
                None if data is None else json.dumps(data).encode(),
                {'Content-Type': 'application/json'}, method=method), timeout=10)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def new_client(self, name):
        client = build_opener(HTTPCookieProcessor(CookieJar()))
        account = registration_payload(dict(
            name='Synthetic planning', email=hashlib.sha256(name.encode()).hexdigest()[:32]+'@planning.test', password='Synthetic-only-2026!'),
            lambda body: self.call(client, '/auth/email-code', body))
        self.assertEqual(self.call(client, '/auth/register', account)[0], 200)
        self.assertEqual(self.call(client, '/data/tasks', dict(value=[self.task], version=0), 'PUT')[0], 200)
        self.assertEqual(self.call(client, '/data/availability', dict(value=dict(
            startTime='19:00', endTime='22:00', weekdays=list(range(7))), version=0), 'PUT')[0], 200)
        return client

    def propose(self, client=None):
        return self.call(client or self.client, '/planning/proposals', {})

    def guard(self, client=None):
        ws = self.call(client or self.client, '/workspace')[1]
        return dict(owner=ws['taskWriteOwner'], version=ws['tasks']['version'], generation=ws['taskWriteGeneration'])

    def replace_tasks(self, *tasks):
        self.assertEqual(self.call(self.client, '/data/tasks', dict(value=list(tasks), version=1), 'PUT')[0], 200)

    def due_day_window(self):
        day = app.datetime.fromisoformat(self.task['due']['date'])
        return dict(startTime='19:00', endTime='20:00', weekdays=[(day.weekday() + 1) % 7])

    def test_shared_examples(self):
        Draft202012Validator.check_schema(SCHEMA)
        examples = json.loads((CONTRACT / 'api-examples.json').read_text(encoding='utf-8'))
        for key, value in examples.items():
            name = {'replanResponse': 'proposalResponse', 'partialResponse': 'proposalResponse',
                    'eventOnlyResponse': 'proposalResponse', 'guardedApplyRequest': 'applyRequest',
                    'applyRequest': 'applyRequest', 'blocksQuery': 'blocksQuery', 'blocksResponse': 'blocksResponse',
                    'lockRequest': 'lockRequest', 'conflictResponse': 'errorResponse'}.get(key, 'proposalRequest')
            validate(name, value)
        for reason, minutes in [('no_estimate', 1), ('no_deadline', 0), ('no_deadline', -1), ('insufficient_time', None)]:
            with self.subTest(reason=reason), self.assertRaises(ValidationError):
                validate('proposalResponse', dict(examples['partialResponse'], shortfalls=[
                    dict(taskId='b', reason=reason, missingMinutes=minutes)]))

    def test_stored_string_deadlines_are_scheduled_in_beijing_without_rewriting_tasks(self):
        day = self.task['due']['date']
        dated = dict(self.task, id='date', due=day, estimatedMinutes=20)
        timed = dict(self.task, id='time', due=day+'T11:25:00Z', estimatedMinutes=25)
        self.replace_tasks(dated, timed)
        # An open slot this evening can also be within 24 hours of tomorrow's deadline.
        status, preview = self.call(self.client, '/planning/proposals', dict(availability=self.due_day_window()))
        self.assertEqual(status, 200, preview)
        validate('proposalResponse', preview)
        self.assertEqual(preview['shortfalls'], [])
        self.assertEqual({b['taskId'] for b in preview['blocks']}, {'date', 'time'})
        timed_block = next(b for b in preview['blocks'] if b['taskId'] == 'time')
        self.assertEqual(timed_block['endAt'], day+'T19:25:00+08:00')
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [dated, timed])

    def test_legacy_done_is_never_replanned_and_future_bookings_do_not_occupy_time(self):
        day = self.task['due']['date']
        old = dict(self.task, id='old', status='done', estimatedMinutes=60)
        active = dict(self.task, estimatedMinutes=60)
        self.replace_tasks(old, active)
        status, preview = self.call(self.client, '/planning/proposals', dict(availability=self.due_day_window()))
        self.assertEqual((status, preview.get('estimates')), (200, {active['id']: 60}))
        selected = dict(self.guard(), taskIds=[old['id']], replan=True)
        self.assertEqual(self.call(self.client, '/planning/proposals', selected)[0], 400)
        old['plans'] = [dict(id='retired', isLocked=True, startAt=day+'T19:00:00+08:00', endAt=day+'T20:00:00+08:00')]
        self.assertEqual(self.call(self.client, '/data/tasks', dict(value=[old, active], version=2), 'PUT')[0], 200)
        status, preview = self.call(self.client, '/planning/proposals', dict(availability=self.due_day_window()))
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview['blocks'][0]['startAt'], day+'T19:00:00+08:00')
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [old, active])

    def test_wall_deadline_does_not_block_other_tasks_or_rewrite_originals(self):
        day = self.task['due']['date']
        wall = dict(self.task, id='wall', due=day+'T19:25:00', estimatedMinutes=25)
        other = dict(self.task, id='other', due=day, estimatedMinutes=15)
        self.replace_tasks(wall, other)
        status, preview = self.call(self.client, '/planning/proposals', dict(availability=self.due_day_window()))
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview['shortfalls'], [])
        self.assertEqual({b['taskId'] for b in preview['blocks']}, {'wall', 'other'})
        self.assertEqual(next(b for b in preview['blocks'] if b['taskId'] == 'wall')['endAt'], day+'T19:25:00+08:00')
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [wall, other])

    def test_old_lock_without_end_counts_the_same_hour_as_the_calendar(self):
        day = self.task['due']['date']
        lock = dict(id='keep', startAt=day+'T19:00:00+08:00', isLocked=True)
        self.replace_tasks(dict(self.task, estimatedMinutes=80, plans=[lock]))
        status, preview = self.call(self.client, '/planning/proposals', dict(self.guard(), replan=True))
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview['priorityOrder'][0]['estimatedMinutes'], 20)
        self.assertEqual(preview['blocks'][0]['endAt'], day+'T20:20:00+08:00')
        self.assertEqual(preview['replannedTaskIds'], [])

    def test_explicit_event_only_returns_unknown_gap_without_estimation(self):
        event = dict(self.task, due=None, eventAt=dict(self.task['due'], time='19:00', precision='datetime'))
        self.replace_tasks(event)
        with patch.object(planning, 'plan') as estimate:
            status, preview = self.call(self.client, '/planning/proposals', dict(self.guard(), taskIds=[event['id']]))
        self.assertEqual(status, 200, preview)
        validate('proposalResponse', preview)
        estimate.assert_not_called()
        self.assertEqual(preview['shortfalls'], [dict(taskId=event['id'], reason='no_deadline', missingMinutes=None)])
        self.assertEqual(preview['estimates'], {})
        for field in ('blocks', 'priorityOrder', 'replannedTaskIds'):
            self.assertEqual(preview[field], [])
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [event])

    def test_selected_event_preserves_booking_and_other_tasks_still_schedule(self):
        day = self.task['due']['date']
        booking = dict(id='old', startAt=day+'T19:00:00+08:00', endAt=day+'T20:00:00+08:00', isLocked=False)
        event = dict(self.task, id='event', due=None, eventAt=self.task['due'], plans=[booking],
                     estimatedMinutes=100, subtasks=[dict(id='step', status='pending', estimatedMinutes=35)])
        report = dict(self.task, estimatedMinutes=25)
        self.replace_tasks(event, report)
        guard = self.guard()
        with patch.object(planning, '_ACTIVE') as queue:
            status, preview = self.call(self.client, '/planning/proposals',
                                        dict(guard, taskIds=[event['id'], report['id']], replan=True))
            queue.acquire.assert_not_called()
        self.assertEqual(status, 200, preview)
        validate('proposalResponse', preview)
        self.assertEqual(preview['shortfalls'], [dict(taskId='event', reason='no_deadline', missingMinutes=35)])
        self.assertEqual(preview['estimates'], {'event': 35, report['id']: 25})
        self.assertEqual(preview['replannedTaskIds'], [])
        self.assertEqual({b['taskId'] for b in preview['blocks']}, {report['id']})
        self.assertTrue(all(b['startAt'] >= booking['endAt'] for b in preview['blocks']))
        code, applied = self.call(self.client, '/planning/apply', dict(guard, requestId=preview['requestId']))
        self.assertEqual(code, 200, applied)
        self.assertEqual(applied['value'][0], event)

    def test_selected_known_steps_bypass_model_even_with_unestimated_sibling(self):
        due = (app.datetime.now(app.TZ) + app.timedelta(days=8)).date().isoformat()
        report = dict(self.task, id='p-1', due=dict(date=due, precision='date'), subtasks=[
            dict(id='s1', status='completed', estimatedMinutes=40),
            dict(id='s2', status='pending', estimatedMinutes=120, dependsOn=['s1']),
            dict(id='s3', status='pending', estimatedMinutes=45),
            dict(id='s4', status='pending', estimatedMinutes=20, dependsOn=['s2', 's3'])])
        self.replace_tasks(report, dict(self.task, id='p-2'))
        body = dict(self.guard(), taskIds=['p-1'])
        with patch.object(planning, '_ACTIVE') as queue, patch.object(planning, 'live_options') as config, \
                patch.object(planning, 'urlopen') as remote:
            status, preview = self.call(self.client, '/planning/proposals', body)
            queue.acquire.assert_not_called()
            config.assert_not_called()
            remote.assert_not_called()
        self.assertEqual(status, 200, preview)
        validate('proposalResponse', preview)
        self.assertEqual(preview['estimates'], {'p-1': 185})
        self.assertEqual(preview['shortfalls'], [])
        self.assertEqual({b['stepId'] for b in preview['blocks']}, {'s2', 's3', 's4'})

    def test_cyclic_steps_keep_task_blocks_without_disrupting_other_tasks(self):
        cyclic = dict(self.task, id='a', subtasks=[
            dict(id='s1', title='整理', status='pending', estimatedMinutes=20, dependsOn=['s2']),
            dict(id='s2', title='分析', status='pending', estimatedMinutes=20, dependsOn=['s1'])])
        normal = dict(self.task, id='b', title='复习', subtasks=[
            dict(id='quiz', title='自测', status='pending', estimatedMinutes=10, dependsOn=['read']),
            dict(id='read', title='阅读', status='pending', estimatedMinutes=10)])
        self.replace_tasks(cyclic, normal)
        guard = self.guard()
        status, preview = self.call(self.client, '/planning/proposals',
                                    dict(guard, availability=self.due_day_window()))
        self.assertEqual(status, 200, preview)
        validate('proposalResponse', preview)
        self.assertEqual(preview['shortfalls'], [])
        self.assertEqual([(b['taskId'], b['stepId'], b['startAt'][11:16], b['endAt'][11:16])
                          for b in preview['blocks']],
                         [('a', None, '19:00', '19:40'), ('b', 'read', '19:40', '19:50'),
                          ('b', 'quiz', '19:50', '20:00')])
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [cyclic, normal])

        status, applied = self.call(self.client, '/planning/apply', dict(guard, requestId=preview['requestId']))
        self.assertEqual(status, 200, applied)
        saved = self.call(self.client, '/workspace')[1]['tasks']['value']
        self.assertEqual(saved, applied['value'])
        self.assertEqual(saved[0]['subtasks'], cyclic['subtasks'])
        self.assertEqual([[p['stepId'] for p in t['plans']] for t in saved], [[None], ['read', 'quiz']])

    def test_manual_task_minutes_survive_delta_and_can_be_cleared(self):
        guard = self.guard()
        task = dict(self.task, estimatedMinutes=35)
        op = dict(id='edit-task-minutes', owner=guard['owner'], intent=dict(kind='save',
                  workspaceGeneration=guard['generation'], expected='previous',
                  draft=dict(id=task['id'], estimatedMinutes=35)))
        status, saved = self.call(self.client, '/tasks/delta',
                                  dict(version=guard['version'], operation=op, changes=[task]), 'PUT')
        self.assertEqual(status, 200, saved)
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks'], dict(version=saved['version'], value=[task]))
        status, preview = self.propose()
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview['estimates'], {task['id']: 35})
        self.assertIsNone(preview['blocks'][0]['stepId'])
        self.assertEqual(self.call(self.client, '/data/tasks', dict(version=saved['version'], value=[self.task]), 'PUT')[0], 200)
        self.assertEqual(self.propose()[0], 503)
        self.assertEqual(self.call(self.client, '/planning/apply', dict(requestId=preview['requestId']))[0], 409)

    def test_mixed_default_without_configuration_schedules_only_known_work(self):
        known = dict(self.task, id='a', estimatedMinutes=35)
        unknown = dict(self.task, id='b', title='待估时')
        incomplete = dict(self.task, id='c', due=None, estimatedMinutes=90, subtasks=[
            dict(id='first', status='pending', estimatedMinutes=10), dict(id='second', status='pending')])
        undated = dict(self.task, id='d', estimatedMinutes=15, due=None)
        self.replace_tasks(known, unknown, incomplete, undated)
        guard = self.guard()
        with patch.object(planning.planning_harness, 'generate') as model:
            status, preview = self.call(self.client, '/planning/proposals', guard)
            model.assert_not_called()
        self.assertEqual(status, 200, preview)
        validate('proposalResponse', preview)
        self.assertEqual(preview['estimates'], {'a': 35, 'd': 15})
        self.assertEqual([item['taskId'] for item in preview['priorityOrder']], ['a'])
        self.assertEqual([item['taskId'] for item in preview['blocks']], ['a'])
        examples = json.loads((CONTRACT / 'api-examples.json').read_text(encoding='utf-8'))
        self.assertCountEqual(preview['shortfalls'], examples['partialResponse']['shortfalls'])
        self.assertTrue(any('2 项' in w and '预计用时' in w for w in preview['warnings']))
        self.assertEqual(self.guard(), guard)
        status, applied = self.call(self.client, '/planning/apply', dict(guard, requestId=preview['requestId']))
        self.assertEqual(status, 200, applied)
        self.assertTrue(applied['value'][0]['plans'])
        self.assertEqual(applied['value'][1:], [unknown, incomplete, undated])
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks'], applied)

    def test_mixed_can_survive_timeout_quota_or_full_queue_without_retry(self):
        self.replace_tasks(self.task, dict(self.task, id='known', estimatedMinutes=25))
        def check_partial():
            status, preview = self.propose()
            self.assertEqual(status, 200, preview)
            self.assertEqual(preview['estimates'], {'known': 25})
            self.assertEqual(preview['shortfalls'], [dict(taskId=self.task['id'], reason='no_estimate', missingMinutes=None)])
            self.assertTrue(preview['warnings'])
            self.assertNotIn('synthetic-secret', json.dumps(preview))

        with patch.dict(planning.os.environ, QINIU_API_KEY='synthetic-key'):
            for error in (TimeoutError('synthetic-secret'), AgentError('agent_timeout', True),
                          AgentError('agent_unavailable', True, 'model_rate_limited')):
                with self.subTest(error=error), patch.object(planning.planning_harness.ChatClient, 'complete_json',
                                                            side_effect=error) as model:
                    check_partial()
                    model.assert_called_once()
                    self.assertEqual(json.loads(model.call_args.args[1])['tasks'], [self.estimate_input])
                    self.assertEqual(self.call(self.client, '/planning/proposals', dict(taskIds=[self.task['id']]))[0], 503)
        with patch.dict(planning.os.environ, HARNESS_URL='http://synthetic.invalid/planning'), \
                patch.object(planning.planning_harness, 'generate') as direct:
            for error in (TimeoutError('synthetic-secret'), ConnectionError('synthetic-secret'),
                          HTTPError('http://synthetic.invalid', 429, 'synthetic-secret', {}, io.BytesIO()),
                          HTTPError('http://synthetic.invalid', 502, 'upstream timeout', {}, io.BytesIO()),
                          HTTPError('http://synthetic.invalid', 503, 'busy', {}, io.BytesIO())):
                with self.subTest(error=error), patch.object(planning, 'urlopen', side_effect=error) as remote:
                    check_partial()
                    remote.assert_called_once()
            with patch.object(planning, '_ACTIVE', ModelQueue(limit=0, pending=0)), patch.object(planning, 'urlopen') as remote:
                check_partial()
                remote.assert_not_called()
            direct.assert_not_called()

    def test_model_only_replan_reallocates_around_a_retained_booking(self):
        day = self.task['due']['date']
        old = dict(id='old', startAt=day+'T19:00:00+08:00', endAt=day+'T19:30:00+08:00', isLocked=False)
        self.replace_tasks(dict(self.task, id='a'), dict(self.task, id='b', title='复习', plans=[old]))
        guard = self.guard()
        availability = self.due_day_window()
        with patch.dict(planning.os.environ, QINIU_API_KEY='synthetic-key'), \
                patch.object(planning.planning_harness.ChatClient, 'complete_json',
                             return_value=json.dumps(dict(estimates={'a': 60, 'b': 30}))) as model:
            status, preview = self.call(self.client, '/planning/proposals', dict(guard, replan=True, availability=availability))
        model.assert_called_once()
        self.assertEqual(status, 200, preview)
        validate('proposalResponse', preview)
        self.assertEqual(preview['replannedTaskIds'], [])
        self.assertEqual(preview['estimates'], {'a': 60, 'b': 30})
        self.assertEqual({p['taskId']: p['estimatedMinutes'] for p in preview['priorityOrder']}, {'a': 60, 'b': 0})
        block, = preview['blocks']
        self.assertEqual((block['taskId'], block['startAt'], block['endAt']), ('a', old['endAt'], day+'T20:00:00+08:00'))
        self.assertEqual(preview['shortfalls'], [dict(taskId='a', reason='insufficient_time', missingMinutes=30)])
        status, saved = self.call(self.client, '/planning/apply', dict(guard, requestId=preview['requestId']))
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved['value'][1]['plans'], [old])
        self.assertEqual(saved['value'][0]['plans'][0]['startAt'], old['endAt'])
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks'], saved)

    def test_replan_credits_retained_time_even_without_a_collision(self):
        day = self.task['due']['date']
        old = dict(id='old', startAt=day+'T20:00:00+08:00', endAt=day+'T20:20:00+08:00', isLocked=False)
        self.replace_tasks(dict(self.task, id='a', estimatedMinutes=60),
                           dict(self.task, id='b', title='复习', plans=[old], estimatedMinutes=30))
        status, preview = self.call(self.client, '/planning/proposals',
                                    dict(self.guard(), replan=True, availability=self.due_day_window()))
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview['shortfalls'], [dict(taskId='b', reason='insufficient_time', missingMinutes=10)])
        self.assertEqual([b['taskId'] for b in preview['blocks']], ['a'])
        self.assertTrue(any('复习' in w and '尚缺 10 分钟' in w for w in preview['warnings']))

    def test_replan_retains_bookings_until_every_replacement_has_a_block(self):
        day = self.task['due']['date']
        first = dict(id='c1', startAt=day+'T19:00:00+08:00', endAt=day+'T19:30:00+08:00')
        last = dict(id='b1', startAt=day+'T19:40:00+08:00', endAt=day+'T20:00:00+08:00')
        self.replace_tasks(dict(self.task, id='a', estimatedMinutes=40),
                           dict(self.task, id='b', estimatedMinutes=20, plans=[last]),
                           dict(self.task, id='c', estimatedMinutes=20, plans=[first]))
        guard = self.guard()
        status, preview = self.call(self.client, '/planning/proposals',
                                    dict(guard, replan=True, availability=self.due_day_window()))
        self.assertEqual(status, 200, preview)
        block, = preview['blocks']
        self.assertEqual((block['taskId'], block['startAt'], block['endAt']), ('a', first['endAt'], last['startAt']))
        self.assertEqual(preview['shortfalls'], [dict(taskId='a', reason='insufficient_time', missingMinutes=30)])
        status, saved = self.call(self.client, '/planning/apply', dict(guard, requestId=preview['requestId']))
        self.assertEqual(status, 200, saved)
        self.assertEqual([t['plans'] for t in saved['value'][1:]], [[last], [first]])

    def test_partial_replan_reserves_unknown_bookings_and_preserves_them_on_apply(self):
        day = self.task['due']['date']
        now = app.datetime.fromisoformat(day + 'T18:00:00+08:00')
        old = dict(id='old', title='原安排', isLocked=False, origin='manual',
                   startAt=day+'T19:00:00+08:00', endAt=day+'T19:20:00+08:00')
        unknown = dict(self.task, plans=[old])
        known = dict(self.task, id='known', estimatedMinutes=60,
                     plans=[dict(old, id='replace', startAt=old['endAt'], endAt=day+'T19:40:00+08:00')],
                     due=dict(date=day, precision='datetime', time='20:00'))
        self.replace_tasks(known, unknown)
        guard = self.guard()
        with patch.object(app.planning_api, 'datetime', wraps=app.datetime) as clock, \
                patch.object(planning, 'datetime', wraps=app.datetime) as dispatch:
            clock.now.return_value = dispatch.now.return_value = now
            status, result = self.call(self.client, '/planning/proposals', dict(guard, replan=True))
            self.assertEqual(status, 200, result)
            validate('proposalResponse', result)
            self.assertEqual(result['replannedTaskIds'], ['known'])
            self.assertEqual(result['blocks'][0]['startAt'], old['endAt'])
            self.assertCountEqual(result['shortfalls'], [
                dict(taskId='known', reason='insufficient_time', missingMinutes=20),
                dict(taskId=unknown['id'], reason='no_estimate', missingMinutes=None)])
            self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [known, unknown])
            status, applied = self.call(self.client, '/planning/apply', dict(guard, requestId=result['requestId']))
        self.assertEqual(status, 200, applied)
        self.assertEqual(applied['value'][1], unknown)
        self.assertEqual([p['startAt'] for p in applied['value'][0]['plans']], [old['endAt']])

    def test_clock_buffer_blackout_active_steps_calendar_read_and_lock(self):
        day = self.task['due']['date']
        now = app.datetime.fromisoformat(day + 'T19:12:03+08:00')
        tomorrow = (now + app.timedelta(days=1)).date().isoformat()
        task = dict(self.task, estimatedMinutes=999, due=dict(date=day, time='20:40', precision='datetime'),
                    subtasks=[dict(id='done', title='收集数据', status='completed', estimatedMinutes=50),
                              dict(id='write', title='写报告', status='pending', estimatedMinutes=30, dependsOn=['chart']),
                              dict(id='chart', title='制图', status='pending', estimatedMinutes=20, dependsOn=['done'])])
        self.replace_tasks(task)
        path = f'/planning/blocks?from={day}&to={tomorrow}'
        other = self.new_client(self.id() + 'other')
        guard = self.guard()
        request = dict(guard, taskIds=[task['id']], availability=dict(startTime='18:00', endTime='21:30',
            weekdays=list(range(7))), unavailable=[dict(startAt=day+'T19:30:00+08:00', endAt=day+'T19:40:00+08:00')])
        with patch.object(app.planning_api, 'datetime', wraps=app.datetime) as clock, \
                patch.object(planning, 'datetime', wraps=app.datetime) as dispatch, \
                patch.object(planning, 'live_options', side_effect=AssertionError('unexpected configuration read')), \
                patch.object(planning, 'urlopen', side_effect=AssertionError('unexpected HTTP model')):
            clock.now.return_value = dispatch.now.return_value = now
            status, proposal = self.call(self.client, '/planning/proposals', request)
            self.assertEqual(status, 200, proposal)
            validate('proposalRequest', request)
            validate('proposalResponse', proposal)
            self.assertEqual(proposal['estimates'], {task['id']: 50})
            self.assertEqual([(b['stepId'], b['startAt'][11:16], b['endAt'][11:16]) for b in proposal['blocks']],
                             [('chart', '19:15', '19:30'), ('chart', '19:40', '19:45'), ('write', '19:45', '20:15')])
            self.assertEqual(self.call(self.client, path)[1]['blocks'], [])
            clock.now.return_value += app.timedelta(seconds=5)
            apply = dict(guard, requestId=proposal['requestId'])
            self.assertEqual(self.call(other, '/planning/apply', apply)[0], 409)
            status, applied = self.call(self.client, '/planning/apply', apply)
            self.assertEqual(status, 200, applied)
            self.assertEqual(applied['value'][0]['due'], task['due'])
            status, calendar = self.call(self.client, path)
            self.assertEqual(status, 200, calendar)
            validate('applyRequest', apply)
            validate('writeResponse', applied)
            validate('blocksResponse', calendar)
            self.assertEqual(calendar['version'], applied['version'])
            self.assertEqual([b['stepId'] for b in calendar['blocks']], ['chart', 'chart', 'write'])
            self.assertTrue(all(b['proposalId'] == proposal['requestId'] and b['origin'] == 'ai'
                                and not b['isLocked'] and b['taskId'] == task['id'] for b in calendar['blocks']))
            self.assertEqual(self.call(other, path)[1]['blocks'], [])
            current = self.call(self.client, '/workspace')[1]
            self.assertEqual(current['tasks'], applied)
            self.assertEqual(current['availability']['value']['startTime'], '19:00')
            current_guard = self.guard()
            replan = dict(current_guard, taskIds=[task['id']], replan=True)
            status, before_lock = self.call(self.client, '/planning/proposals', replan)
            self.assertEqual(status, 200)
            lock = dict(current_guard, taskId=task['id'], blockId=calendar['blocks'][0]['id'], isLocked=True)
            self.assertEqual(self.call(other, '/planning/blocks/lock', lock)[0], 409)
            status, locked = self.call(self.client, '/planning/blocks/lock', lock)
            self.assertEqual(status, 200, locked)
            validate('lockRequest', lock)
            validate('writeResponse', locked)
            self.assertEqual(self.call(self.client, '/planning/apply', dict(requestId=before_lock['requestId']))[0], 409)
            self.assertEqual(self.call(self.client, '/planning/blocks/lock', lock)[0], 409)
            self.assertEqual(self.call(self.client, '/planning/blocks/lock', dict(lock, version=locked['version'])),
                             (200, locked))
            self.assertTrue(self.call(self.client, path)[1]['blocks'][0]['isLocked'])
            status, fresh = self.call(self.client, '/planning/proposals', dict(replan, version=locked['version']))
            self.assertEqual(status, 200, fresh)
            self.assertEqual(fresh['priorityOrder'][0]['estimatedMinutes'], 35)
            self.assertEqual(fresh['blocks'][0]['startAt'][11:16], '19:30')
            self.assertEqual([b['stepId'] for b in fresh['blocks']], ['chart', 'write'])
            self.assertEqual(fresh['blocks'][0]['endAt'][11:16], '19:35')
            status, changed = self.call(self.client, '/planning/apply', dict(requestId=fresh['requestId']))
            self.assertEqual(status, 200, changed)
            self.assertEqual(changed['value'][0]['plans'][0], locked['value'][0]['plans'][0])
            unlock = dict(lock, isLocked=False, version=changed['version'])
            self.assertEqual(self.call(self.client, '/planning/blocks/lock', unlock)[0], 200)
            self.assertFalse(self.call(self.client, path)[1]['blocks'][0]['isLocked'])

    def test_calendar_intersection_exclusive_end_legacy_records_and_account_scope(self):
        def block(key, start, end):
            return dict(id=key, startAt=start, endAt=end, title='学习', origin='manual')
        plans = [block('before', '2026-11-30T15:00:00Z', '2026-11-30T16:00:00Z'),
                 block('cross', '2026-11-30T15:50:00Z', '2026-11-30T16:30:00Z'),
                 block('inside', '2026-12-31T23:00:00+08:00', '2027-01-01T00:10:00+08:00'),
                 block('after', '2027-01-01T00:00:00+08:00', '2027-01-01T01:00:00+08:00')]
        task = dict(self.task, plans=plans, due=dict(date='2026-12-03', precision='date'))
        self.replace_tasks(task, dict(task, id='trash', recycleBin={'status': 'not_started'}),
                           dict(task, id='cancel', status='cancelled'))
        path = '/planning/blocks?from=2026-12-01&to=2027-01-01'
        status, response = self.call(self.client, path)
        self.assertEqual(status, 200, response)
        self.assertEqual([b['id'] for b in response['blocks']], ['cross', 'inside'])
        self.assertEqual(response['blocks'][0]['startAt'], '2026-11-30T23:50:00+08:00')
        self.assertTrue(all(b['stepId'] is None and b['proposalId'] is None for b in response['blocks']))
        self.assertEqual(self.call(build_opener(), path)[0], 401)
        for suffix in ('', 'from=2026-12-01', 'from=2026-02-30&to=2026-10-01',
                       'from=2027-01-01&to=2026-12-01', 'from=2026-12-01&to=2026-12-01',
                       'from=2026-12-01&from=2026-12-02&to=2027-01-01'):
            self.assertEqual(self.call(self.client, '/planning/blocks?' + suffix)[0], 400)

    def test_mixed_http_harness_only_receives_unknown_tasks_and_cannot_overwrite_minutes(self):
        known = dict(self.task, id='known', estimatedMinutes=25)
        self.replace_tasks(known, self.task)
        with patch.dict(planning.os.environ, HARNESS_URL='http://synthetic.invalid/planning'), \
                patch.object(planning, 'urlopen') as transport:
            transport.return_value = io.BytesIO(json.dumps(self.proposal).encode())
            code, preview = self.propose()
            self.assertEqual(code, 200, preview)
            self.assertEqual(preview['estimates'], {'known': 25, 'synthetic': 60})
            self.assertEqual(json.loads(transport.call_args.args[0].data)['tasks'], [self.estimate_input])
            extra = dict(self.proposal, estimates={'known': 999, 'synthetic': 60})
            transport.return_value = io.BytesIO(json.dumps(extra).encode())
            self.assertEqual(self.propose()[0], 502)
            transport.reset_mock()
            code, preview = self.call(self.client, '/planning/proposals', dict(taskIds=['known']))
            self.assertEqual(code, 200, preview)
            transport.assert_not_called()
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [known, self.task])

    def test_both_transports_send_only_effort_fields_and_schedule_with_private_bookings(self):
        from ddl_text import chat_client
        bridge = app.ThreadingHTTPServer(('127.0.0.1', 0), planning.planning_harness.Handler)
        bridge.options = dict(key='synthetic', endpoint='https://example.test', model='stub')
        bridge.token = 'local'
        thread = threading.Thread(target=bridge.serve_forever, kwargs=dict(poll_interval=.01))
        thread.start()
        self.addCleanup(bridge.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(bridge.shutdown)
        day = self.task['due']['date']
        def stamp(clock):
            return f'{day}T{clock}:00+08:00'
        target = dict(self.task, course='数算', description='private-mail-body',
                      mailOrigin=dict(senderAddress='private@example.test', subject='private-subject'),
                      recognitionHistory=[dict(storageId='private-source')], sourceRequirements=['private-quote'],
                      due=dict(self.task['due'], raw='private-deadline'),
                      subtasks=[dict(id='done', title='private-completed', status='completed'),
                                dict(id='a', title='整理', outcome='private-outcome', estimatedMinutes=10),
                                dict(id='b', title='校对', estimatedMinutes=False, notes='private-note')],
                      plans=[dict(id='locked', title='private-plan', startAt=stamp('20:00'),
                                  endAt=stamp('20:10'), isLocked=True)])
        other = dict(self.task, id='private-other', title='private-other-task',
                     plans=[dict(id='other', title='private-other-plan', startAt=stamp('19:00'), endAt=stamp('19:30'))])
        done = dict(self.task, id='private-history', title='上次报告', status='completed', course='数算',
                    plans=[dict(id='old', title='private-past', startAt='2020-01-01T10:00:00+08:00')])
        self.replace_tasks(target, other, done)
        feedback = dict(taskId=done['id'], actualMinutes=35, notes='private-feedback')
        self.assertEqual(self.call(self.client, '/data/feedback', dict(value=[feedback], version=0), 'PUT')[0], 200)
        body = dict(self.guard(), taskIds=[target['id']], replan=True,
                    unavailable=[dict(startAt=stamp('19:30'), endAt=stamp('20:00'))],
                    availability=dict(startTime='19:00', endTime='22:00',
                                      weekdays=[app.datetime.fromisoformat(day).isoweekday() % 7]))
        expected = dict(tasks=[dict(self.estimate_input, course='数算',
                                    subtasks=[dict(title='整理', estimatedMinutes=10), dict(title='校对')])],
                        completionHistory=[dict(title='上次报告', course='数算', stepCount=0, actualMinutes=35)])
        answer = dict(choices=[dict(finish_reason='stop', message=dict(content='{"estimates":{"synthetic":30}}'))])
        for endpoint in ('', f'http://127.0.0.1:{bridge.server_port}/planning'):
            with self.subTest(bridge=bool(endpoint)), \
                    patch.dict(planning.os.environ, HARNESS_URL=endpoint, HARNESS_TOKEN='local',
                               QINIU_API_KEY='synthetic-key'), \
                    patch.object(planning, 'urlopen', wraps=planning.urlopen) as http, \
                    patch.object(chat_client, 'build_opener') as provider:
                provider.return_value.open.return_value = io.BytesIO(json.dumps(answer).encode())
                code, preview = self.call(self.client, '/planning/proposals', body)
                self.assertEqual(code, 200, preview)
                provider.return_value.open.assert_called_once()
                sent = json.loads(provider.return_value.open.call_args.args[0].data)
                self.assertNotIn('private-', json.dumps(sent))
                self.assertEqual(json.loads(sent['messages'][1]['content']), expected)
                if endpoint:
                    http.assert_called_once()
                    self.assertEqual(json.loads(http.call_args.args[0].data),
                                     dict(expected, schemaVersion='2.0', estimatesOnly=True))
                else:
                    http.assert_not_called()
                self.assertEqual([(b['startAt'], b['endAt']) for b in preview['blocks']],
                                 [(stamp('20:10'), stamp('20:30'))])
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [target, other, done])

    def test_inflight_edits_and_bad_overrides(self):
        with patch.object(planning, 'plan') as model:
            for body in [dict(unavailable=[{}]), dict(unavailable=[dict(startAt='bad', endAt='bad')]),
                         dict(unavailable=[dict(startAt='2026-12-05T18:00', endAt='2026-12-05T19:00')]),
                         dict(availability=dict(startTime='20:00', endTime='21:00', weekdays=[0, 0])),
                         dict(availability=dict(startTime='20:00', endTime='18:00', weekdays=[0]))]:
                self.assertEqual(self.call(self.client, '/planning/proposals', body)[0], 400)
            model.assert_not_called()
        def change_availability(payload, Error):
            availability = dict(startTime='12:00', endTime='15:00', weekdays=[3])
            self.assertEqual(self.call(self.client, '/data/availability', dict(value=availability, version=1), 'PUT')[0], 200)
            return copy.deepcopy(self.proposal)
        with patch.object(planning, 'plan', side_effect=change_availability):
            self.assertEqual(self.propose()[0], 409)
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [self.task])

    def test_timeout_after_task_edit_still_rejects_stale_partial_preview(self):
        self.replace_tasks(self.task, dict(self.task, id='known', estimatedMinutes=25))
        guard = self.guard()
        updated = [self.task, dict(self.task, id='known', estimatedMinutes=40)]
        def edit_during_estimation(*args, **kwargs):
            saved = self.call(self.client, '/data/tasks', dict(value=updated, version=guard['version']), 'PUT')
            self.assertEqual(saved[0], 200)
            raise TimeoutError()
        with patch.dict(planning.os.environ, HARNESS_URL='http://synthetic.invalid/planning'), \
                patch.object(planning, 'urlopen', side_effect=edit_during_estimation):
            self.assertEqual(self.call(self.client, '/planning/proposals', guard)[0], 409)
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], updated)
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM proposals WHERE user_id=?', (guard['owner'],)).fetchone()[0], 0)

    def test_tight_deadline_never_spills_and_expired_confirmation_does_not_change_tasks(self):
        day = self.task['due']['date']
        task = dict(self.task, estimatedMinutes=90, due=dict(date=day, precision='datetime', time='20:05'))
        self.replace_tasks(task)
        now = app.datetime.fromisoformat(day+'T19:12:03+08:00')
        with patch.object(app.planning_api, 'datetime', wraps=app.datetime) as clock, \
                patch.object(planning, 'datetime', wraps=app.datetime) as dispatch:
            clock.now.return_value = dispatch.now.return_value = now
            code, proposal = self.propose()
            self.assertEqual(code, 200, proposal)
            self.assertEqual(proposal['shortfalls'], [dict(taskId=task['id'], missingMinutes=40, reason='insufficient_time')])
            self.assertEqual(proposal['blocks'][-1]['endAt'], day+'T20:05:00+08:00')
            clock.now.return_value += app.timedelta(minutes=4)
            self.assertEqual(self.call(self.client, '/planning/apply', dict(requestId=proposal['requestId']))[0], 409)
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks'], dict(value=[task], version=2))

    def test_replan_keeps_locked_bookings_and_only_places_unbooked_work(self):
        day = self.task['due']['date']
        def booking(pid, start, end, origin, locked=True):
            return dict(id=pid, title=pid, startAt=f'{day}T{start}:00+08:00',
                        endAt=f'{day}T{end}:00+08:00', origin=origin, isLocked=locked)
        locked = [booking('student', '19:00', '19:15', 'manual'),
                  booking('accepted', '19:10', '19:20', 'ai')]
        older = booking('movable', '20:30', '21:00', 'ai', False)
        task = dict(self.task, plans=locked + [older],
                    subtasks=[dict(id='step', status='pending', estimatedMinutes=60)])
        other = dict(self.task, id='other', plans=[booking('meeting', '19:20', '19:30', 'manual')])
        self.assertEqual(self.call(self.client, '/data/tasks', dict(value=[task, other], version=1), 'PUT')[0], 200)
        with patch.object(planning, 'live_options', side_effect=AssertionError('confirmed step sent to model')):
            status, result = self.call(self.client, '/planning/proposals', dict(taskIds=[task['id']], replan=True))
        self.assertEqual(status, 200, result)
        self.assertEqual(result['estimates'], {task['id']: 60})
        self.assertEqual(result['priorityOrder'][0]['estimatedMinutes'], 40)
        self.assertEqual(result['warnings'], [])
        self.assertEqual([(b['startAt'], b['endAt']) for b in result['blocks']],
                         [(f'{day}T19:30:00+08:00', f'{day}T20:10:00+08:00')])
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [task, other])
        status, applied = self.call(self.client, '/planning/apply', dict(requestId=result['requestId']))
        self.assertEqual(status, 200, applied)
        self.assertEqual(applied['value'][0]['plans'][:-1], locked)
        self.assertEqual(applied['value'][1], other)

    def test_all_steps_checked_filters_task_before_estimation(self):
        finished = dict(self.task, subtasks=[dict(id='done', status='completed', estimatedMinutes=40)])
        pending = dict(self.task, id='active', subtasks=[dict(id='work', status='pending', estimatedMinutes=15)])
        self.assertEqual(self.call(self.client, '/data/tasks', dict(value=[finished, pending], version=1), 'PUT')[0], 200)
        with patch.object(planning, 'live_options', side_effect=AssertionError('no estimation required')):
            status, result = self.propose()
            self.assertEqual(status, 200, result)
            self.assertEqual(result['estimates'], {'active': 15})
            self.assertEqual(self.call(self.client, '/planning/proposals',
                                      dict(taskIds=[finished['id']], replan=True))[0], 400)

    def test_delayed_model_preview_preserves_started_booking_and_is_confirmable(self):
        day = self.task['due']['date']
        started = app.datetime.fromisoformat(f'{day}T18:59:00+08:00')
        ready = started + app.timedelta(minutes=6)
        old = dict(id='previous', title='已经开始的安排', startAt=f'{day}T19:00:00+08:00',
                   endAt=f'{day}T19:20:00+08:00', origin='manual')
        task = dict(self.task, plans=[old])
        self.assertEqual(self.call(self.client, '/data/tasks', dict(value=[task], version=1), 'PUT')[0], 200)
        with patch.object(app.planning_api, 'datetime', wraps=app.datetime) as clock, \
                patch.object(planning, 'datetime', wraps=planning.datetime) as dispatch_clock, \
                patch.dict(planning.os.environ, {'HARNESS_URL': 'http://synthetic.invalid/planning'}):
            clock.now.return_value = dispatch_clock.now.return_value = started
            def slow_model(req, timeout):
                payload = json.loads(req.data)
                self.assertTrue(payload['estimatesOnly'])
                self.assertNotIn('existingPlans', payload)
                clock.now.return_value = ready
                return io.BytesIO(json.dumps(dict(estimates={task['id']: 30})).encode())
            with patch.object(planning, 'urlopen', side_effect=slow_model) as model:
                status, result = self.call(self.client, '/planning/proposals', dict(taskIds=[task['id']], replan=True))
                model.assert_called_once()
            self.assertEqual(status, 200, result)
            self.assertEqual(result['replannedTaskIds'], [])
            self.assertEqual(result['blocks'][0]['startAt'], old['endAt'])
            status, applied = self.call(self.client, '/planning/apply', dict(requestId=result['requestId']))
            self.assertEqual(status, 200, applied)
            self.assertEqual(applied['value'][0]['plans'][0], old)

    def test_direct_generate_uses_root_env_and_preserves_preview_apply_isolation(self):
        for key in ENV_KEYS:
            planning.os.environ.pop(key, None)
        (planning.ROOT / '.env').write_text('DDL_PROVIDER=qiniu\nQINIU_API_KEY=synthetic-file-key\n'
            'DDL_MODEL=synthetic-model\n', encoding='utf-8')
        other = self.new_client(self.id()+'-other')
        with patch.object(planning.planning_harness.ChatClient, 'complete_json',
                          return_value=json.dumps(self.proposal)) as model, \
                patch.object(planning, 'urlopen', side_effect=AssertionError('HTTP bridge used')):
            status, result = self.propose()
        self.assertEqual(status, 200, result)
        instructions, payload, settings = model.call_args.args
        self.assertEqual(instructions, planning.planning_harness.INSTRUCTIONS)
        self.assertEqual(json.loads(payload), dict(tasks=[self.estimate_input], completionHistory=[]))
        self.assertEqual((settings.model, settings.timeout_seconds, settings.max_retries), ('synthetic-model', 20, 0))
        self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [self.task])
        self.assertEqual(self.call(other, '/planning/apply', dict(requestId=result['requestId']))[0], 404)
        self.assertEqual(self.call(other, '/workspace')[1]['tasks']['value'], [self.task])
        status, applied = self.call(self.client, '/planning/apply', dict(requestId=result['requestId']))
        self.assertEqual(status, 200)
        self.assertEqual(len(applied['value'][0]['plans']), 1)
        self.assertEqual(applied['value'][0]['due'], self.task['due'])
        self.assertEqual(self.call(self.client, '/planning/apply', dict(requestId=result['requestId']))[0], 409)

    def test_explicit_environment_overrides_file_and_stale_proposal_cannot_apply(self):
        (planning.ROOT / '.env').write_text('DDL_PROVIDER=qiniu\nQINIU_API_KEY=synthetic-file\n', encoding='utf-8')
        with patch.dict(planning.os.environ, {'QINIU_API_KEY': 'synthetic-environment'}), \
                patch.object(planning.planning_harness, 'generate', return_value=self.proposal) as model:
            status, result = self.propose()
        self.assertEqual(status, 200)
        self.assertEqual(model.call_args.args[1]['key'], 'synthetic-environment')
        self.assertEqual(self.call(self.client, '/data/tasks', dict(value=[dict(self.task, title='已修改')], version=1), 'PUT')[0], 200)
        self.assertEqual(self.call(self.client, '/planning/apply', dict(requestId=result['requestId']))[0], 409)

    def test_http_switch_keeps_token_budget_and_does_not_load_local_credentials(self):
        def remote(req, timeout):
            self.assertEqual(req.full_url, 'http://synthetic.invalid/planning')
            self.assertEqual(req.get_header('Authorization'), 'Bearer synthetic-token')
            self.assertEqual(timeout, 25)
            self.assertEqual(json.loads(req.data)['tasks'], [self.estimate_input])
            return io.BytesIO(json.dumps(self.proposal).encode())
        with patch.dict(planning.os.environ, {'HARNESS_URL': 'http://synthetic.invalid/planning',
                                              'HARNESS_TOKEN': 'synthetic-token'}), \
                patch.object(planning, 'live_options', side_effect=AssertionError('local credentials read')), \
                patch.object(planning, 'urlopen', side_effect=remote):
            self.assertEqual(self.propose()[0], 200)

    def test_configuration_and_model_failures_do_not_save_and_release_lock(self):
        self.assertEqual(self.propose()[0], 503)
        (planning.ROOT / '.env').write_text('unknown=synthetic-secret', encoding='utf-8')
        status, result = self.propose()
        self.assertEqual(status, 503)
        self.assertNotIn('synthetic-secret', json.dumps(result))
        (planning.ROOT / '.env').write_text('', encoding='utf-8')
        with patch.dict(planning.os.environ, {'QINIU_API_KEY': 'synthetic-key'}):
            for error, expected in [(TimeoutError('synthetic-secret'), 503), (RuntimeError('synthetic-secret'), 502),
                                    (AgentError('invalid_agent_output', True), 502)]:
                with patch.object(planning.planning_harness, 'generate', side_effect=error):
                    status, result = self.propose()
                self.assertEqual(status, expected)
                self.assertNotIn('synthetic-secret', json.dumps(result))
            for invalid in [{}, dict(self.proposal, blocks=[{}]), dict(self.proposal, blocks=[None])]:
                with patch.object(planning.planning_harness, 'generate', return_value=invalid):
                    self.assertEqual(self.propose()[0], 502)
            self.assertEqual(self.call(self.client, '/workspace')[1]['tasks']['value'], [self.task])
            uid = self.call(self.client, '/auth/me')[1]['user']['id']
            with app.connection() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM proposals WHERE user_id=?', (uid,)).fetchone()[0], 0)
            with patch.object(planning.planning_harness, 'generate', return_value=self.proposal):
                self.assertEqual(self.propose()[0], 200)

    def test_http_errors_never_fall_back_to_a_second_paid_call(self):
        with patch.dict(planning.os.environ, {'HARNESS_URL': 'http://synthetic.invalid/planning'}), \
                patch.object(planning.planning_harness, 'generate', side_effect=AssertionError('local fallback')):
            for error, expected in [(HTTPError('http://synthetic.invalid', 503, 'busy', {}, io.BytesIO()), 503),
                                    (HTTPError('http://synthetic.invalid', 429, 'quota', {}, io.BytesIO()), 503),
                                    (TimeoutError('synthetic-secret'), 503)]:
                with patch.object(planning, 'urlopen', side_effect=error):
                    status, result = self.propose()
                self.assertEqual(status, expected)
                self.assertNotIn('synthetic-secret', json.dumps(result))
            for raw in [b'not JSON', b' ' * (planning.MAX_BYTES + 1)]:
                with patch.object(planning, 'urlopen', return_value=io.BytesIO(raw)):
                    self.assertEqual(self.propose()[0], 502)
            with patch.object(planning, 'urlopen', return_value=io.BytesIO(json.dumps(self.proposal).encode())):
                self.assertEqual(self.propose()[0], 200)

    def test_full_queue_is_shared_across_accounts_and_transports(self):
        other = self.new_client(self.id()+'-other')
        entered, release = threading.Event(), threading.Event()
        def blocked(*args):
            entered.set()
            if not release.wait(5):
                raise AssertionError('test did not release planning')
            return copy.deepcopy(self.proposal)
        with patch.dict(planning.os.environ, {'QINIU_API_KEY': 'synthetic-key'}), \
                patch.object(planning, '_ACTIVE', ModelQueue(limit=1,pending=0)), \
                patch.object(planning.planning_harness, 'generate', side_effect=blocked), \
                patch.object(planning, 'urlopen') as remote, ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.propose)
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.propose(other)[0], 503)
                with patch.dict(planning.os.environ, {'HARNESS_URL': 'http://synthetic.invalid/planning'}):
                    self.assertEqual(self.propose(other)[0], 503)
                remote.assert_not_called()
                self.assertEqual(self.call(other, '/workspace')[0], 200)
                anonymous = build_opener(HTTPCookieProcessor(CookieJar()))
                self.assertEqual(self.propose(anonymous)[0], 401)
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5)[0], 200)
            self.assertEqual(self.propose(other)[0], 200)


if __name__ == '__main__':
    unittest.main()
