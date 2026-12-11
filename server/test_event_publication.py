"""Synthetic source publication and durable user choices through the real HTTP API."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

import app
import recognition
import test_task_operations
from server import event_store


CONTRACTS = Path(__file__).parents[1] / 'contracts'
API = Draft202012Validator(json.loads((CONTRACTS/'schemas/same-event-api-v0.1.schema.json').read_text()))


class PublicationTests(unittest.TestCase):
    setUp = test_task_operations.TaskOperationTests.setUp
    tearDown = test_task_operations.TaskOperationTests.tearDown
    def call(self, path, body=None, user='alice', method='POST'):
        code, result = test_task_operations.TaskOperationTests.call(self, path, body, user, method)
        if '/duplicates' in path:
            API.validate(result)
            if code == 200 and body is not None:
                API.validate(body)
        return code, result

    def state(self):
        return self.call('/workspace')[1]['tasks']

    def put(self, rows, version=0):
        status, output = self.call('/data/tasks', dict(version=version, value=rows), method='PUT')
        self.assertEqual(status, 200, output)

    def offer(self, rid, *, platform='manual', title='提交第三次作业', course='数算',
              day='2026-09-30', kind='create', user='alice', copies=1):
        sample = json.loads((Path(__file__).parents[1]/'contracts/text-to-app/text-contract-v0.2.json').read_text())
        record = dict(sample['request']['records'][0], platform=platform, course_or_project=course)
        request = dict(sample['request'], request_id=rid, records=[record])
        card = sample['expected']['tasks'][0]
        card['sources'][0]['platform'] = platform
        card.update(title=title, course_or_project=course, course_basis='provided' if course else 'unknown',
                    notice_type=kind)
        card['deadline']['value'] = day
        if kind != 'create':
            card['evidence'][0]['supports'].extend(['target_reference','notice_type'])
            card.update(target_reference='需求报告', needs_review=True, review_reasons=['核对原任务'])
        cards = [dict(card, candidate_id=f'c{i}') for i in range(copies)]
        result = dict(sample['expected'], request_id=rid, status='success', tasks=cards, errors=[],
                      record_results=[dict(input_id=record['input_id'], task_ids=[c['candidate_id'] for c in cards],
                                           status='success', warnings=[])])
        with patch.object(recognition, 'recognize', return_value=result):
            status, output = self.call('/recognition/batches', request, user=user)
        self.assertEqual(status, 200, output)

    def view(self, task_id, user='alice'):
        status, output = self.call('/tasks/'+task_id+'/duplicates', user=user)
        self.assertEqual(status, 200, output)
        return output

    def test_three_channels_one_task_and_original_matching_after_user_edits(self):
        self.offer('teaching:one', platform='teaching_web', course='数据结构与算法')
        task, = self.state()['value']
        task.update(title='周末完成', status='completed', due=dict(date='2026-09-28', precision='date'))
        self.put([task], 1)
        self.offer('email:one', platform='email', title='Fwd: 第3次作业（还剩1天）')
        self.offer('manual:one', title='DSA HW3', course='DSA')
        self.offer('email:one', platform='email', title='Fwd: 第3次作业（还剩1天）')
        saved, = self.state()['value']
        self.assertEqual(len(saved['recognitionHistory']), 3)
        for key in ('title', 'due', 'status', 'id', 'course'):
            self.assertEqual(saved[key], task[key])
        self.assertEqual(len(self.call('/recognition/task-evidence', dict(task_id=task['id']))[1]['evidence']), 3)
        self.assertEqual(len(self.view(task['id'])['sources']), 3)
        self.offer('new:one', title='第四次作业')
        self.assertEqual(len(self.state()['value']), 2)
        self.assertFalse(self.view(task['id'])['items'])
        self.offer('email:one', platform='email', user='bob')
        self.assertEqual(self.call('/tasks/'+task['id']+'/duplicates', user='bob')[0], 404)

    def test_independent_actions_from_one_record_and_ties_remain_visible(self):
        self.offer('one', copies=2)
        self.offer('two')
        tasks = self.state()['value']
        self.assertEqual(len(tasks), 3)
        self.assertEqual(len(self.view(tasks[2]['id'])['items']), 2)

    def test_change_links_without_overwrite(self):
        self.offer('one', title='提交需求报告', course='软件工程')
        task, = self.state()['value']
        self.offer('two', title='需求报告延期', course='软件工程', day='2026-10-01', kind='postpone')
        current, notice = self.state()['value']
        self.assertEqual(current, task)
        self.assertEqual(notice['content_type'], 'notice')
        self.assertEqual(notice['relatedTaskId'], current['id'])
        self.assertEqual(self.view(current['id'])['items'][0]['relation'], 'change')

    def test_automatic_join_is_reversible_and_rollback_is_atomic(self):
        self.offer('original')
        with patch.object(event_store, 'merge', side_effect=ValueError('rollback')):
            with self.assertRaises(AssertionError):
                self.offer('failure')
        task, = self.state()['value']
        self.assertEqual(len(task['recognitionHistory']), 1)
        self.assertEqual(len(self.call('/recognition/batches')[1]), 1)
        self.offer('retry')
        choice, = self.view(task['id'])['decisions']
        self.assertEqual(choice['action'], 'auto')
        result = self.call('/tasks/'+task['id']+'/duplicates/undo', dict(operation_id='undo-auto', owner='alice',
                           generation=0, tasks_version=2, decision_id=choice['decision_id']))
        self.assertEqual(result[0], 200, result)
        self.assertEqual([len(t['recognitionHistory']) for t in self.state()['value']], [1, 1])

    def test_manual_choices_replay_restart_isolation_and_undo(self):
        left = dict(self.task, title='提交实习报告', course='职业规划')
        right = dict(left, id='second', title='实习报告', description='用户备注')
        self.put([left, right])
        root = '/tasks/a/duplicates/'
        self.assertEqual(self.view('a')['items'][0]['task_id'], 'second')
        body = dict(owner='alice', operation_id='diff-1', other_id='second', tasks_version=1, generation=0)
        self.assertEqual(self.call(root+'different', body, user='bob')[0], 409)
        self.assertEqual(self.call(root+'different', dict(body, other_id='a'))[0], 400)
        self.assertEqual(self.call(root+'different', dict(body, generation=1))[0], 409)
        self.assertEqual(self.call(root+'different', dict(body, other_id='missing'))[0], 404)
        code, decision = self.call(root+'different', body)
        self.assertEqual(code, 200, decision)
        app.initialize(recover=False)
        self.assertFalse(self.view('second')['items'])
        self.assertTrue(self.call(root+'different', body)[1]['replayed'])
        self.assertEqual(self.call(root+'merge', body)[0], 409)
        undo = dict(owner='alice', operation_id='undo-1', decision_id=decision['decision_id'],
                    tasks_version=2, generation=0)
        self.assertEqual(self.call(root+'undo', undo)[0], 200)
        self.assertTrue(self.view('second')['items'])
        self.assertEqual(self.call(root+'merge', dict(body, operation_id='stale'))[0], 409)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda op: self.call(root+'merge', dict(body, tasks_version=3, operation_id=op)),
                                    ('merge-1', 'merge-2')))
        self.assertEqual(sorted(r[0] for r in results), [200, 409])
        self.assertEqual(self.state()['value'], [left])
        choice, = self.view('a')['decisions']
        self.put([dict(left, title='我改过的标题')], 4)
        self.assertEqual(self.call(root+'undo', dict(undo, operation_id='undo-2', tasks_version=5,
                                                     decision_id=choice['decision_id']))[0], 200)
        self.assertEqual(self.state()['value'], [dict(left, title='我改过的标题'), right])

    def test_competing_requests_publish_once(self):
        def run(i):
            with app.connection() as db:
                db.execute('BEGIN IMMEDIATE')
                task = dict(self.task, id=str(i), title='提交统计分析报告', course='统计学',
                            due=dict(date='2026-11-11', precision='date'))
                current = app.task_operations.workspace(db, 'alice')
                event_store.publish(db, 'alice', current['value'], task, event_store.projection(task))
                app.task_operations.write_tasks(db, 'alice', current['value'], current['version'] + 1)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(run, range(4)))
        self.assertEqual(len(self.state()['value']), 1)
        self.assertEqual(self.state()['version'], 4)

    def test_same_evidence_after_different_or_merge_never_prompts_again(self):
        self.offer('a', title='第三次作业', course=None)
        self.offer('b', title='作业3', course=None, platform='email')
        first, second = self.state()['value']
        root = '/tasks/'+first['id']+'/duplicates/'
        body = dict(owner='alice', generation=0, operation_id='different', tasks_version=2, other_id=second['id'])
        code, receipt = self.call(root+'different', body)
        self.assertEqual(code, 200, receipt)
        app.initialize(recover=False)
        self.offer('resent', title='作业3', course=None, platform='email')
        self.assertEqual(len(self.state()['value']), 2)
        self.assertFalse(self.view(first['id'])['items'])
        self.assertEqual(len(self.view(second['id'])['sources']), 2)
        undo = dict(owner='alice', operation_id='undo', generation=0, tasks_version=4,
                    decision_id=receipt['decision_id'])
        self.assertEqual(self.call(root+'undo', undo)[0], 200)
        self.assertEqual(self.call(root+'merge', dict(body, operation_id='join', tasks_version=5))[0], 200)
        self.offer('forwarded', title='作业3', course=None, platform='email')
        task, = self.state()['value']
        self.assertEqual(len(task['recognitionHistory']), 4)
        self.offer('other-week', title='作业3', course=None, platform='email', day='2026-10-07')
        self.assertEqual(len(self.state()['value']), 2)

    def test_change_replay_keeps_one_notice_and_does_not_block_later_regular_sources(self):
        self.offer('first', title='提交需求报告', course='软件工程')
        for rid in ('change', 'repeat'):
            self.offer(rid, title='需求报告延期', course='软件工程', day='2026-10-03', kind='postpone')
        self.offer('later', title='提交需求报告', course='软件工程')
        task, notice = self.state()['value']
        self.assertEqual([len(t['recognitionHistory']) for t in (task, notice)], [2, 2])
        self.assertEqual(notice['relatedTaskId'], task['id'])
        self.assertEqual(task['due']['date'], '2026-09-30')
        self.assertEqual(notice['due']['date'], '2026-10-03')
        self.offer('cancel', title='需求报告取消', course='软件工程', kind='cancel')
        self.assertEqual(self.state()['value'][-1]['relatedTaskId'], task['id'])
        self.assertEqual(len(self.state()['value']), 3)

    def test_group_does_not_bridge_incompatible_courses_or_sections(self):
        self.offer('first', title='提交期末个人总结', course='数算（1班）')
        self.offer('bridge', title='提交期末个人总结', course='数算')
        self.offer('last', title='提交期末个人总结', course='数算（2班）')
        self.assertEqual(len(self.state()['value']), 2)
