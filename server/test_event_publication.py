"""Synthetic source publication and durable user choices through the real HTTP API."""
import copy
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import unittest
from unittest.mock import patch

import app
import recognition
import test_task_operations
from server import event_store


class PublicationTests(unittest.TestCase):
    setUp = test_task_operations.TaskOperationTests.setUp
    tearDown = test_task_operations.TaskOperationTests.tearDown
    call = test_task_operations.TaskOperationTests.call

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
