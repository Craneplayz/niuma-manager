"""Factual, account-scoped weekly reports through normal workspace HTTP writes."""
from datetime import datetime
import json
from pathlib import Path
from unittest.mock import patch
import unittest

from jsonschema import Draft202012Validator, FormatChecker

import app
import focus_history
from test_focus_history import MONDAY, running
from test_task_operations import AccountHttpFixture


BASE = Path(__file__).resolve().parents[1] / 'contracts/personal-review'
SCHEMA = json.loads((BASE / 'weekly-schema.json').read_text())
SAMPLE = json.loads((BASE / 'weekly-example.json').read_text())
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
NOW = int(datetime.fromisoformat(SAMPLE['asOf']).timestamp()*1000)
URL = '/review/weekly'


def task(key, date=None, clock=None, **fields):
    due = dict(date=date, precision='date') if date else None
    if clock:
        due.update(precision='datetime', time=clock)
    return dict(id=key, title=fields.pop('title', key), due=due, plans=[], subtasks=[],
                status=fields.pop('status', 'completed' if fields.get('completedAt') else 'not_started'), **fields)


class WeeklyReviewTests(AccountHttpFixture, unittest.TestCase):
    def read(self, query='', user='alice', now=NOW):
        with patch.object(focus_history, 'now_ms', return_value=now):
            status, result = self.call(URL+query, user=user)
        self.assertEqual(status, 200, result)
        VALIDATOR.validate(result)
        return result

    def save(self, name, value, version=0):
        status, result = self.call('/data/'+name, dict(owner='alice', value=value, version=version), method='PUT')
        self.assertEqual(status, 200, result)

    def start(self, at, duration, linked='', version=0):
        with patch.object(focus_history, 'now_ms', return_value=at):
            self.save('focus', running(at,duration,linked),version)

    def test_complete_contract_response_and_separate_timer_and_feedback(self):
        Draft202012Validator.check_schema(SCHEMA)
        VALIDATOR.validate(SAMPLE)
        self.save('tasks', [
            task('a','2026-12-07',completedAt='2026-12-08',title='习题',course='数学'),
            task('b',completedAt='2026-12-07',title='读书'),
            task('c','2026-12-09','08:00',completedAt='2026-12-09',title='证明',course='数学'),
            task('d','2026-12-11','11:59',title='报告',course='数学'),
            task('undated',status='completed'),task('today','2026-12-11'),task('later','2026-12-11','12:00'),
            task('event',eventAt=dict(date='2026-12-08')),task('cancelled','2026-12-07',status='cancelled'),
            task('notice','2026-12-08',content_type='notice',completedAt='2026-12-09'),
            task('trash','2026-12-08',recycleBin={'at':'today'},completedAt='2026-12-08')])
        self.save('feedback',[dict(taskId='b',actualMinutes=20,recordedAt='2026-12-15T00:00:00Z'),
                              dict(taskId='b',actualMinutes=20),dict(taskId='a',actualMinutes=12.5)])
        at = int(datetime.fromisoformat(SAMPLE['focusHistoryStart']).timestamp()*1000)
        self.start(at,90,'a')
        self.start(at+91000,10,version=1)
        self.assertEqual(self.read(), SAMPLE)
        app.initialize(recover=False)
        self.assertEqual(self.read('?week=2026-12-13'), SAMPLE)
        self.assertEqual(self.read('?week=2026-12-14')['totals']['actualMinutes'], 0)
        other = self.read(user='bob')
        self.assertEqual((other['owner'],other['completed'],other['courses'],other['focusHistoryStart']),
                         ('bob',[],[],None))

    def test_legacy_completion_does_not_become_overdue_and_allows_minutes(self):
        closed = task('legacy', '2026-12-07', status='done', completedAt='2026-12-08')
        active = task('active', '2026-12-10')
        self.save('tasks', [closed, active])
        report = self.read()
        status, record = self.call('/completion-minutes?taskId=legacy')
        self.assertEqual(([t['taskId'] for t in report['completed']], [t['taskId'] for t in report['stillOverdue']], status),
                         (['legacy'], ['active'], 200))
        self.assertEqual(report['totals']['lateCompleted'], 1)
        self.assertEqual(self.call('/completion-minutes', dict(record, actualMinutes=24), method='PUT')[0], 200)
        self.assertEqual(self.read()['totals']['actualMinutes'], 24)
        self.assertEqual(self.call('/completion-minutes?taskId=active')[0], 409)
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], [closed, active])

    def test_wall_deadline_uses_beijing_without_guessing_a_completion_time(self):
        old = dict(task('old'), due='2026-12-09T15:10:30')
        closed = dict(task('closed', completedAt='2026-12-09T07:10:31Z'), due=old['due'])
        unknown = dict(task('unknown', completedAt='2026-12-09T15:10:31'), due=old['due'])
        self.save('tasks', [old, closed, unknown])
        report = self.read()
        self.assertEqual([(t['taskId'], t['due']) for t in report['stillOverdue']], [('old', '2026-12-09T15:10:30+08:00')])
        self.assertEqual([(t['taskId'], t['late']) for t in report['completed']], [('closed', True)])
        self.assertEqual(report['undatedCompleted'], 1)
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], [old, closed, unknown])

    def test_instants_local_dates_and_unknown_lateness(self):
        self.save('tasks', [
            task('a','2026-12-07','09:00',completedAt='2026-12-07T01:00:01Z'),
            task('b','2026-12-07','09:00',completedAt='2026-12-07T01:00:00Z'),
            task('c','2026-12-07',completedAt='2026-12-06T16:00:00Z'),
            task('d','2026-12-06',completedAt='2026-12-06T15:59:59Z'),
            task('e','2026-12-06'),task('f','2026-12-10'),task('g','2026-12-14'),
            task('bad','n/a',completedAt='2026-12-07'),task('bad-date',completedAt='2026-02-29'),
            task('future',completedAt='2026-12-11T13:00:00+08:00')])
        result = self.read()
        self.assertEqual({t['taskId']:t['late'] for t in result['completed']},
                         dict(a=True,b=False,c=False,bad=None))
        self.assertEqual(result['totals']['lateCompleted'],1)
        self.assertEqual(result['undatedCompleted'],1)
        self.assertEqual([t['taskId'] for t in result['stillOverdue']],['f'])
        last_week = self.read('?week=2026-12-06')
        self.assertEqual([t['taskId'] for t in last_week['completed']],['d'])
        self.assertEqual([t['taskId'] for t in last_week['stillOverdue']],['e'])

    def test_reopen_recomplete_and_edit_do_not_multiply_minutes(self):
        done = task('a','2026-12-07',completedAt='2026-12-07')
        self.save('tasks',[done])
        value = self.call('/completion-minutes?taskId=a')[1]
        self.assertEqual(self.call('/completion-minutes',dict(value,actualMinutes=22),method='PUT')[0],200)
        self.assertEqual(self.read()['totals']['actualMinutes'],22)
        self.save('tasks',[dict(done,status='not_started',completedAt='')],1)
        result = self.read()
        self.assertEqual((result['totals']['actualMinutes'], result['totals']['stillOverdue']), (0,1))
        self.save('tasks',[dict(done,completedAt='2026-12-08')],2)
        result = self.read()
        self.assertEqual((result['totals']['actualMinutes'],result['totals']['lateCompleted']), (22,1))
        self.assertEqual(result['totals']['completed'],1)

    def test_running_interval_beijing_week_coverage_and_unassigned_course(self):
        self.save('tasks',[task('a')])
        self.start(MONDAY-30000,90,'a')
        previous = self.read('?week=2026-12-06')
        self.assertEqual((previous['focusCoverage'], previous['totals']['focusSeconds']), ('partial',30))
        current = self.read(now=MONDAY+22000)
        self.assertEqual((current['focusCoverage'],current['totals']['focusSeconds']), ('full',22))
        self.assertEqual(current['unlinkedFocusSeconds'],0)
        self.assertEqual(current['courses'][0]['course'],None)
        self.assertEqual(self.read()['totals']['focusSeconds'],60)
        self.assertEqual(self.read('?week=2026-11-29')['focusCoverage'],'none')

    def test_minutes_and_focus_survive_merge_undo_and_detach_on_permanent_delete(self):
        tasks = [task(key, '2026-12-08', completedAt='2026-12-08', title='提交实验报告', course='图形学')
                 for key in ('a', 'b')]
        self.save('tasks', tasks)
        self.start(MONDAY, 60, 'b')
        self.start(MONDAY+61000, 10, version=1)
        for key, minutes in [('a', 12), ('b', 18)]:
            record = self.call('/completion-minutes?taskId='+key)[1]
            code, saved = self.call('/completion-minutes', dict(record, actualMinutes=minutes), method='PUT')
            self.assertEqual((code, saved['version']), (200, 1))
        self.assertEqual(self.read()['totals']['actualMinutes'], 30)
        root = '/tasks/a/duplicates/'
        pair = dict(owner='alice', generation=0, tasks_version=1, operation_id='combine', other_id='b')
        code, merged = self.call(root+'merge', pair)
        self.assertEqual(code, 200, merged)
        totals = self.read()['totals']
        self.assertEqual((totals['completed'], totals['actualMinutes'], totals['focusSeconds']), (1, 12, 70))
        self.assertEqual(self.call('/completion-minutes', dict(saved, actualMinutes=8), method='PUT')[0], 409)
        undo = dict(owner='alice', generation=0, tasks_version=2, operation_id='restore', decision_id=merged['decision_id'])
        self.assertEqual(self.call(root+'undo', undo)[0], 200)
        totals = self.read()['totals']
        self.assertEqual((totals['completed'], totals['actualMinutes'], totals['focusSeconds']), (2, 30, 70))
        self.assertEqual(self.call(root+'merge', dict(pair, tasks_version=3, operation_id='again'))[0], 200)
        code, removed = self.call('/data/tasks', dict(version=4, ids=['a']), method='DELETE')
        self.assertEqual(code, 200, removed)
        self.assertEqual(removed['feedback'], [])
        self.assertEqual(self.read()['unlinkedFocusSeconds'], 70)
        self.save('tasks', tasks, 5)
        self.assertEqual(self.read()['totals']['actualMinutes'], 0)

    def test_empty_read_does_not_seed_history_and_invalid_queries_fail(self):
        before = self.call('/workspace')
        self.assertEqual(self.read()['focusCoverage'],'none')
        self.assertEqual(self.call('/workspace'),before)
        for query in ('week=', 'week=20261205','week=2026-02-29', 'week=2026-12-05&week=2026-12-07',
                      'week=9999-12-31','owner=bob'):
            self.assertEqual(self.call(URL+'?'+query)[0],400,query)
        self.assertEqual(self.call(URL,user='anonymous')[0],401)


if __name__ == '__main__':
    unittest.main()
