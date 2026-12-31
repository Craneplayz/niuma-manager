"""Synthetic source publication and durable user choices through the real HTTP API."""
import json
import os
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
        if day is None:
            card['deadline'] = sample['expected']['tasks'][1]['deadline']
            card['evidence'][0]['supports'].remove('deadline')
        else:
            card['deadline'].update(value=day, precision='datetime' if 'T' in day else 'date')
            if day.endswith('Z'):
                card['deadline']['timezone'] = 'UTC'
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

    def test_topic_cannot_bridge_two_subjects_and_the_result_is_reversible(self):
        self.offer('bare', title='实验五', course='操作系统')
        self.offer('topic', platform='email', title='Fwd: Lab 5 - Process Isolation', course='OS')
        original, = self.state()['value']
        self.assertEqual(len(self.view(original['id'])['sources']), 2)
        self.offer('unrelated', platform='wechat', title='Lab 5: Paging', course='OS')
        self.assertEqual(len(self.state()['value']), 2)
        match, = self.view(original['id'])['items']
        self.assertEqual((match['decision'], match['reason']), ('review', 'conflicting_evidence'))
        decision, = self.view(original['id'])['decisions']
        code, result = self.call('/tasks/'+original['id']+'/duplicates/undo',
                                 dict(owner='alice', generation=0, tasks_version=3, operation_id='restore-topic',
                                      decision_id=decision['decision_id']))
        self.assertEqual(code, 200, result)
        self.assertEqual(len(self.state()['value']), 3)

    def test_numbered_topic_respects_a_split_input_and_user_separation(self):
        self.offer('same-record', title='实验五', course='操作系统', copies=2)
        a, b = self.state()['value']
        self.assertEqual(self.view(a['id'])['items'][0]['reason'], 'same_record')
        self.offer('nudge', title='Lab 5: File Systems', course='OS', platform='email')
        _, _, new = self.state()['value']
        self.assertEqual(len(self.view(new['id'])['items']), 2)
        code, data = self.call('/tasks/'+a['id']+'/duplicates/different',
                               dict(owner='alice', generation=0, tasks_version=self.state()['version'], operation_id='keep-both',
                                    other_id=new['id']))
        self.assertEqual(code, 200, data)
        self.assertEqual([v['task_id'] for v in self.view(new['id'])['items']], [b['id']])

    def test_no_course_deadline_prefix_stays_visible_in_summary_and_details(self):
        self.offer('short', title='采样授权书', course=None, platform='wechat')
        self.offer('dated', title='采样授权书，9月30日前交', course=None, platform='email')
        a, b = self.state()['value']
        summary = self.call('/tasks/duplicates/summary')[1]
        self.assertEqual({row['task_id']:row['possible_duplicate'] for row in summary['items']},
                         {a['id']:1, b['id']:1})
        for task in (a, b):
            item, = self.view(task['id'])['items']
            self.assertEqual((item['decision'], item['reason']), ('review', 'dated_reminder'))

    def test_teaching_label_on_text_does_not_imply_native_evidence(self):
        # A legacy text batch can have the same label, input and request ID as a capture.
        sample = json.loads((CONTRACTS/'text-to-app/text-contract-v0.2.json').read_text())
        rid = 'teaching:label-only'
        with app.connection() as db:
            db.execute('INSERT INTO teaching_submission_requests VALUES(?,?,?,?)',
                       ('alice', 'old-account', rid, sample['request']['records'][0]['input_id']))
        self.offer(rid, platform='teaching_web')
        with app.connection() as db:
            fact = json.loads(db.execute('SELECT fact FROM event_sources WHERE user_id=?', ('alice',)).fetchone()[0])
        self.assertEqual(fact['source'], 'teaching_web')
        self.assertNotIn('native_id', fact)
        self.assertNotIn('attachment_sha256', fact)

    def test_same_day_placeholders_are_reviewed_while_a_named_action_still_merges(self):
        for platform in ('teaching_web', 'email'):
            self.offer('placeholder-' + platform, platform=platform, title='按通知要求办理相关事项')
            self.offer('named-' + platform, platform=platform, title='提交红黑树性能对比表')
        tasks = self.state()['value']
        self.assertEqual(len(tasks), 3)
        first, named, other = tasks
        self.assertEqual(len(named['recognitionHistory']), 2)
        hint, = self.view(first['id'])['items']
        self.assertEqual((hint['decision'], hint['task_id']), ('review', other['id']))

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

    def test_scored_reminder_keeps_edits_and_exposes_the_hidden_source_until_undo(self):
        summary = '/tasks/duplicates/summary'
        self.assertEqual(self.call(summary, user='unknown')[0], 401)
        self.assertEqual(self.call(summary)[1]['items'], [])
        self.offer('orig', title='街区夜间照度分布图', course='建筑照明')
        task, = self.state()['value']
        task.update(title='发给导师', status='completed', due='2026-10-09')
        self.put([task], 1)
        other = '各位，街区夜间照度分布图记得传呀'
        self.offer('later', platform='wechat', title=other, course='建筑照明')
        saved, = self.state()['value']
        for key in ('id', 'title', 'due', 'status'):
            self.assertEqual(task[key], saved[key])
        self.assertEqual(self.call(summary)[1]['items'], [])
        view = self.view(task['id'])
        choice, = view['decisions']
        self.assertEqual((choice['action'], choice['other_title'], choice['other_source']), ('auto', other, '微信'))
        self.assertEqual(len(view['sources']), 2)
        url = '/tasks/'+task['id']+'/duplicates/undo'
        code, receipt = self.call(url, dict(operation_id='undo-score', owner=view['owner'],
                                  generation=view['generation'], tasks_version=view['tasks_version'],
                                  decision_id=choice['decision_id']))
        self.assertEqual(code, 200)
        first, restored = receipt['tasks']['value']
        self.assertEqual(first, task)
        self.assertEqual((restored['title'], restored['id']), (other, choice['other_id']))
        self.assertEqual(len(self.call(summary)[1]['items']), 2)
        self.assertEqual(self.view(first['id'])['items'][0]['reason'], 'action_overlap')
        self.offer('third', platform='email', title='大家，街区夜间照度分布图记得交呀', course='建筑照明')
        self.assertEqual(len(self.state()['value']), 3)

    def test_scoring_does_not_bridge_an_unconfirmed_object_through_a_merged_group(self):
        base = dict(self.task, title='街区夜间照度分布图', course='建筑照明', due='2026-09-30')
        self.put([base, dict(base, id='b', title=base['title']+'原始素材')])
        self.assertEqual(self.view('a')['items'][0]['decision'], 'review')
        code, _ = self.call('/tasks/a/duplicates/merge', dict(operation_id='choice', owner='alice',
                             tasks_version=1, generation=0, other_id='b'))
        self.assertEqual(code, 200)
        self.offer('later', title='街区夜间照度分布图，麻烦交一下呀', course='建筑照明')
        first, second = self.state()['value']
        for task in (first, second):
            item, = self.view(task['id'])['items']
            self.assertEqual((item['decision'], item['reason']), ('review', 'conflicting_evidence'))

    def test_string_due_and_object_due_use_the_same_rule_in_publication(self):
        item = dict(self.task, title='第八次实验', course='运动机能学', due='2026-09-30')
        self.put([item])
        self.offer('forwarded', platform='email', title='Fw: Lab No. 8 提交说明', course='运动机能学',
                   day='2026-09-29T16:05:00Z')
        saved, = self.state()['value']
        self.assertEqual(saved['id'], item['id'])
        self.assertEqual(saved['due'], item['due'])
        view = self.view(saved['id'])
        self.assertEqual(view['sources'][0]['due'], '2026-09-30')
        self.assertEqual(view['sources'][1]['due'], dict(date='2026-09-30', time='00:05', precision='datetime'))
        self.assertEqual(view['decisions'][0]['action'], 'auto')
        self.offer('other', platform='email', title='Fw: Lab No. 9 提交说明', course='运动机能学')
        self.assertEqual(len(self.state()['value']), 2)

    def test_new_deadline_stays_visible_even_with_strong_source_identity(self):
        due = dict(date='2027-10-05', precision='datetime', time='09:00')
        for key in ('attachment_sha256', 'native_id'):
            with self.subTest(key=key), app.connection() as db:
                tasks = []
                original = dict(self.task, id=key, title='提交实验报告', source='教学网')
                dated = dict(original, id=key+'-dated', due=due)
                for task in (original, dated):
                    fact = dict(event_store.projection(task), **{key: 'a'*64})
                    event_store.publish(db, 'alice', tasks, task, fact)
                self.assertEqual(tasks, [original, dated])
                self.assertIsNone(original['due'])
                self.assertEqual(len(event_store.Registry(db, 'alice', tasks).summary()), 2)

    def test_named_event_keeps_the_only_scheduled_deadline_and_the_users_original(self):
        original = dict(self.task, title='报名校园诗歌创作大赛', due=None, course=None)
        self.put([original])
        self.offer('deadline', title='校园诗歌创作大赛报名截止', platform='email', course=None)
        unchanged, dated = self.state()['value']
        self.assertEqual(unchanged, original)
        self.assertEqual(dated['due']['date'], '2026-09-30')
        item, = self.view('a')['items']
        self.assertEqual((item['decision'], item['reason']), ('same', 'named_event'))
        self.assertEqual(len(self.call('/tasks/duplicates/summary')[1]['items']), 2)
        # Keep the dated task explicitly, then feed two undated reminders.
        code, _ = self.call('/tasks/'+dated['id']+'/duplicates/merge',
                            dict(owner='alice', operation_id='keep-date', generation=0, tasks_version=2, other_id='a'))
        self.assertEqual(code, 200)
        for channel in ('wechat', 'email'):
            self.offer(channel, platform=channel, title=original['title'], course=None, day=None)
        kept, = self.state()['value']
        self.assertEqual(kept['id'], dated['id'])
        self.assertEqual(kept['due']['date'], '2026-09-30')
        self.assertEqual(len(self.view(kept['id'])['sources']), 4)
        self.offer('next', platform='wechat', title=original['title'], course=None, day='2026-10-07')
        self.assertEqual(len(self.state()['value']), 2)

    def test_qualifiers_remain_visible_and_suggestions_never_change_summary_or_tasks(self):
        from server import event_advice
        self.offer('outline', title='乡村儿童成长档案', course='社会调研')
        self.offer('form', title='乡村儿童成长档案授权表', course='社会调研')
        state = self.state()
        first, _ = state['value']
        with patch.dict(os.environ, NIUMA_DEDUP_MODEL='local-stub'), patch.object(
                event_advice, 'local_prediction') as predict:
            for suggested in ('different', 'review', 'same'):
                predict.return_value = dict(decision=suggested, reason='合成建议')
                item, = self.view(first['id'])['items']
                self.assertEqual(item['decision'], 'review')
                self.assertEqual(item['suggestion']['decision'], 'different' if suggested == 'different' else 'review')
                self.assertEqual(self.call('/tasks/duplicates/summary')[1]['items'],
                                 [dict(task_id=t['id'], possible_duplicate=1, change=0) for t in state['value']])
                self.assertEqual(self.state(), state)
            self.assertEqual(predict.call_count, 3)

    def test_change_links_without_overwrite(self):
        self.offer('one', title='提交需求报告', course='软件工程')
        task, = self.state()['value']
        self.offer('two', title='需求报告延期', course='软件工程', day='2026-10-01', kind='postpone')
        current, notice = self.state()['value']
        self.assertEqual(current, task)
        self.assertEqual(notice['content_type'], 'notice')
        self.assertEqual(notice['relatedTaskId'], current['id'])
        self.assertEqual(self.view(current['id'])['items'][0]['relation'], 'change')
        url = '/tasks/'+current['id']+'/duplicates/'
        args = dict(owner='alice', tasks_version=2, generation=0, operation_id='unlink', other_id=notice['id'])
        self.assertEqual(self.call(url+'merge', args)[0], 409)
        code, saved = self.call(url+'different', args)
        self.assertEqual(code, 200, saved)
        self.assertNotIn('relatedTaskId', self.state()['value'][1])
        self.assertEqual(self.call(url+'undo', dict(owner='alice', tasks_version=3, generation=0,
                         operation_id='relink', decision_id=saved['decision_id']))[0], 200)
        self.assertEqual(self.state()['value'][1]['relatedTaskId'], current['id'])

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
        self.assertEqual(choice['other_title'], right['title'])
        self.put([dict(left, title='我改过的标题')], 4)
        self.assertEqual(self.call(root+'undo', dict(undo, operation_id='undo-2', tasks_version=5,
                                                     decision_id=choice['decision_id']))[0], 200)
        self.assertEqual(self.state()['value'], [dict(left, title='我改过的标题'), right])

    def test_evidence_publish_invalidates_step_writes_without_replacing_locked_plans(self):
        self.offer('initial')
        task, = self.state()['value']
        task.update(subtasks=[dict(id='draft', title='撰写报告', status='pending', estimatedMinutes=30)],
                    plans=[dict(id='block', stepId='draft', isLocked=True, title='写作',
                                startAt='2026-12-17T18:00:00+08:00', endAt='2026-12-17T18:30:00+08:00')])
        self.put([task], 1)
        step = dict(owner='alice', version=2, generation=0, taskId=task['id'], stepId='draft', status='completed')
        self.offer('reminder', platform='email')
        self.assertEqual(self.call('/decomposition/steps/status', step)[0], 409)
        current, = self.state()['value']
        self.assertEqual(current['subtasks'], task['subtasks'])
        status, saved = self.call('/decomposition/steps/status', dict(step, version=3))
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved['version'], 4)
        self.assertEqual(saved['value'][0]['plans'], task['plans'])
        self.assertEqual(len(self.call('/recognition/task-evidence', dict(task_id=task['id']))[1]['evidence']), 2)
        decision, = self.view(task['id'])['decisions']
        undo = dict(owner='alice', generation=0, tasks_version=3, operation_id='undo', decision_id=decision['decision_id'])
        url = '/tasks/'+task['id']+'/duplicates/undo'
        self.assertEqual(self.call(url, undo)[0], 409)
        code, result = self.call(url, dict(undo, tasks_version=4))
        self.assertEqual(code, 200, result)
        restored, reminder = result['tasks']['value']
        self.assertEqual(restored['subtasks'], saved['value'][0]['subtasks'])
        self.assertEqual(restored['plans'], task['plans'])
        self.assertEqual([len(t['recognitionHistory']) for t in (restored, reminder)], [1, 1])

    def test_decision_rollback_and_replay_preserve_the_latest_planning_version(self):
        left = dict(self.task, title='提交实习报告', course='职业规划',
                    plans=[dict(id='keep', isLocked=False)])
        right = dict(left, id='other', title='实习报告', plans=[])
        self.put([left, right])
        body = dict(owner='alice', generation=0, tasks_version=1, operation_id='separate', other_id='other')
        path = '/tasks/a/duplicates/different'
        with patch.object(app.task_operations, 'write_tasks', side_effect=RuntimeError('synthetic write failure')):
            self.assertEqual(self.call(path, body)[0], 502)
        self.assertFalse(self.view('a')['decisions'])
        self.assertEqual(self.state(), dict(value=[left, right], version=1))
        status, receipt = self.call(path, body)
        self.assertEqual(status, 200, receipt)
        self.assertFalse(receipt['replayed'])
        self.assertEqual(receipt['tasks'], dict(value=[left, right], version=2))
        lock = dict(owner='alice', generation=0, taskId='a', blockId='keep', isLocked=True)
        self.assertEqual(self.call('/planning/blocks/lock', dict(lock, version=1))[0], 409)
        status, saved = self.call('/planning/blocks/lock', dict(lock, version=2))
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved['version'], 3)
        code, replay = self.call(path, body)
        self.assertEqual(code, 200, replay)
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['tasks'], saved)
        self.assertEqual(replay['decision_id'], receipt['decision_id'])
        self.assertEqual(self.call('/planning/blocks/lock', dict(lock, version=3)), (200, saved))

    def test_duplicate_items_accept_date_strings_from_older_workspaces(self):
        original = dict(self.task, title='课程报告', course='软件工程', due='2026-12-18')
        self.put([original, dict(original, id='second', status='completed')])
        item, = self.view('a')['items']
        self.assertEqual((item['due'], item['status']), ('2026-12-18', 'completed'))

    def test_summary_uses_account_version_cache_and_never_calls_model(self):
        from server import event_advice
        url = '/tasks/duplicates/summary'
        left = dict(self.task, title='语音识别实验报告', course='人工智能', due='2027-09-01')
        right = dict(left, id='b', title='提交语音识别实验报告', due=None)
        self.put([left, right, dict(left, id='c', status='cancelled')])
        with patch.object(event_advice, 'annotate', side_effect=AssertionError('no model')):
            code, result = self.call(url)
            self.assertEqual(code, 200)
            self.assertEqual(result['items'], [dict(task_id=key, possible_duplicate=1, change=0)
                                               for key in ('a', 'b')])
            with patch.object(event_store.Registry, 'summary', side_effect=AssertionError('cache miss')):
                self.assertEqual(self.call(url), (200, result))
            self.assertEqual(self.call(url, user='bob')[1]['items'], [])
        self.assertEqual(self.view('b')['items'][0]['due'], '2027-09-01')
        body = dict(owner='alice', generation=0, tasks_version=1, operation_id='exclude', other_id='b')
        code, receipt = self.call('/tasks/a/duplicates/different', body)
        self.assertEqual(code, 200, receipt)
        self.assertEqual(self.call(url)[1]['items'], [])
        self.assertEqual(self.view('b')['decisions'][0]['other_title'], left['title'])
        undo = dict(owner='alice', generation=0, tasks_version=2, operation_id='restore',
                    decision_id=receipt['decision_id'])
        self.assertEqual(self.call('/tasks/a/duplicates/undo', undo)[0], 200)
        self.assertEqual(self.call(url)[1]['items'], result['items'])

    def test_summary_matches_details_for_cross_day_reviews_and_changes(self):
        self.offer('one', title='提交需求报告', course='软件工程')
        self.offer('two', title='需求报告延期', course='软件工程', day='2026-10-01', kind='postpone')
        self.offer('three', title='实验三', course='物理')
        self.offer('four', title='Lab 3', course='物理', day='2026-10-11')
        summary = self.call('/tasks/duplicates/summary')[1]
        self.assertEqual(len(summary['items']), 4)
        for row in summary['items']:
            item, = self.view(row['task_id'])['items']
            self.assertEqual(row[item['relation']], 1)
            self.assertEqual(row['change'] + row['possible_duplicate'], 1)

    def test_batch_reuses_only_unchanged_evidence_and_not_the_match(self):
        # The second source sees a larger group after the first source is added.
        rows = [dict(self.task, id="lab", title="实验三", course="OS", due="2028-05-01")]
        rows += [dict(rows[0], id="another", title="实验二")]
        cache = event_store.PublicationCache()
        with app.connection() as db:
            with patch.object(event_store.same_event, "features", wraps=event_store.same_event.features) as prepare:
                for i, title in enumerate(("Lab 3: Storage", "Lab 3: Process Scheduling"), 1):
                    item = dict(rows[0], id=str(i), title=title)
                    event_store.publish(db, 'alice', rows, item, event_store.projection(item), publication_cache=cache)
            self.assertEqual([r['id'] for r in rows], ['lab', 'another', '2'])
            self.assertEqual(sum(call.args[0]['title'] == '实验二' for call in prepare.call_args_list), 1)

    def test_batch_decodes_unchanged_sources_once_and_picks_up_replaced_facts(self):
        item = dict(self.task, id='report', title='提交实验报告', course='操作系统')
        original = event_store.projection(item)
        with app.connection() as db:
            event_store.remember(db, 'alice', item, original)
            with patch.object(json, 'loads', wraps=json.loads) as decode:
                cache = event_store.PublicationCache()

                def prepared():
                    registry = event_store.Registry(db, 'alice', [item], publication_cache=cache)
                    return registry.prepared('report')[0]

                first = prepared()
                self.assertEqual(prepared(), first)
                self.assertEqual(decode.call_count, 1)
                updated = dict(original, title='提交答辩海报')
                db.execute('UPDATE event_sources SET fact=? WHERE user_id=? AND task_id=?',
                           (json.dumps(updated), 'alice', 'report'))
                fact, action = prepared()
                self.assertEqual(fact, updated)
                self.assertNotEqual(first[1], action)
                self.assertEqual(decode.call_count, 2)

    def test_publication_filter_and_index_agree_with_full_comparison(self):
        rows = [dict(self.task, id=str(i), title=title, course="数算", due=day)
                for i, (title, day) in enumerate((
                    ("实验一", "2030-05-01"), ("Lab 1", "2030-05-01"), ("实验二", "2030-05-01"),
                    ("实验一", "2030-05-02"), ("实验一", None), ("实验一延期", "2030-05-04"),
                    ("实验一 5月1日截止", "2030-05-01"), ("提交实验报告", None)))]
        rows[5].update(notice_type="postpone", relatedTaskId="0")
        registry = event_store.Registry(None, None, rows)
        summary = {row['task_id']: row for row in registry.summary()}
        for row in rows:
            tid = row['id']
            full = list(registry.matches(tid, registry.facts[tid]))
            counts = summary.get(tid, {})
            for key in ('change', 'possible_duplicate'):
                self.assertEqual(counts.get(key, 0), sum(m['relation'] == key for m in full))
            candidates = set(registry.publication_targets(row))
            self.assertTrue(all(m['task_id'] in candidates for m in full if m['decision'] == 'same'))

    def test_advice_is_read_only_and_discarded_when_version_changes(self):
        from server import event_advice
        left = dict(self.task, title='第三次作业', course='离散数学', due=dict(date='2027-05-09', precision='date'))
        right = dict(left, id='b', title='作业三', due=None)
        self.put([left, right])
        answer = dict(decision='same', reason='同一门课作业编号一致')
        with patch.object(event_advice, 'local_prediction', return_value=answer) as predict:
            with patch.dict(os.environ, NIUMA_DEDUP_MODEL=''):
                self.assertNotIn('suggestion', self.view('a')['items'][0])
                predict.assert_not_called()
            with patch.dict(os.environ, NIUMA_DEDUP_MODEL='local-stub'):
                item, = self.view('a')['items']
                self.assertEqual((item['decision'], item['suggestion']), ('review', answer))
                self.assertEqual(self.state(), dict(version=1, value=[left, right]))

                def edit_during_call(*args):
                    # A second connection must be able to commit during the model call.
                    self.put([left, dict(right, title='用户改过')], version=1)
                    return answer

                predict.side_effect = edit_during_call
                result = self.view('a')
                self.assertEqual(result['tasks_version'], 2)
                self.assertNotIn('suggestion', result['items'][0])
                self.assertEqual(result['items'][0]['title'], '用户改过')
                self.assertEqual(predict.call_count, 2)

    def test_competing_requests_publish_once(self):
        def run(i):
            with app.connection() as db:
                task = dict(self.task, id=str(i), title='提交统计分析报告', course='统计学',
                            due=dict(date='2026-11-11', precision='date'))
                with app.task_operations.task_write(db, 'alice', app.ApiError, advance_on_noop=True) as (current, _):
                    event_store.publish(db, 'alice', current['value'], task, event_store.projection(task))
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

    def test_public_start_matches_existing_notice_but_not_registration(self):
        import time
        import public_sources
        from contracts import public_import
        capture = json.loads((CONTRACTS/'examples/public-import-v01.json').read_text())['capture']
        event, = capture['events']
        base = dict(self.task, title=event['title'], content_type='notice',
                    due=dict(date='2099-10-20', time='09:00', precision='datetime'))
        self.put([base, dict(base, title='报名'+base['title'], id='registration', content_type='task')])
        with patch.object(public_sources, 'collect', return_value=capture):
            status, run = self.call('/sources/public/runs', dict(contract_version=public_import.VERSION,
                                    source_id='cs', operation_id='public-merge'))
            self.assertEqual(status, 202, run)
            for _ in range(100):
                if self.call('/sources/public/runs')[1]['runs'][0]['state'] == 'succeeded':
                    break
                time.sleep(.01)
        path = '/sources/public/runs/'+run['run_id']+'/import'
        body = dict(contract_version=public_import.VERSION, event_ids=[event['id']], tasks_version=1)
        self.assertEqual(self.call(path, body), (200, dict(added=[], already_imported=1)))
        self.assertEqual(self.call(path, dict(body, tasks_version=2))[0], 200)
        self.assertEqual(self.state()['version'], 2)
        self.assertEqual(len(self.state()['value']), 2)
        self.assertEqual(self.view('a')['sources'][1]['url'], event['url'])
        self.assertFalse(self.view('registration')['items'])


class TeachingJoinTests(unittest.TestCase):
    import test_teaching as fixtures
    setUp = fixtures.TeachingIntegrationTests.setUp
    tearDown = fixtures.TeachingIntegrationTests.tearDown
    call = fixtures.TeachingIntegrationTests.call
    native_capture = fixtures.TeachingIntegrationTests.native_capture
    sync_native = fixtures.TeachingIntegrationTests.sync_native
    model = fixtures.TeachingIntegrationTests.model
    run_request = fixtures.TeachingIntegrationTests.run_request

    def test_native_homework_matches_manual_without_inheriting_auto_completion(self):
        from urllib.request import Request
        manual = dict(id='my-task', title='作业2', course='测试课程', status='not_started', plans=[], subtasks=[],
                      due=dict(date='2026-10-23', precision='date'))
        request = Request(self.base+'/data/tasks', json.dumps(dict(version=0, value=[manual])).encode(),
                          {'Content-Type':'application/json'}, method='PUT')
        with self.client.open(request) as response:
            self.assertEqual(response.status, 200)
        view, = self.sync_native(self.native_capture('active'))['requests']
        self.run_request(view)
        saved, = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual(saved['id'], 'my-task')
        self.assertEqual(len(saved['recognitionHistory']), 1)
        self.assertEqual([f['source'] for f in self.call('/tasks/my-task/duplicates')[1]['sources']],
                         ['manual','teaching_web'])
        with app.connection() as db:
            fact = json.loads(db.execute("SELECT fact FROM event_sources WHERE json_extract(fact,'$.source')='teaching_web'").fetchone()[0])
            binding = db.execute('SELECT account,input_id FROM teaching_submission_requests WHERE request_id=?',
                                 (fact['request_id'],)).fetchone()
            self.assertEqual(fact['native_id'], event_store.digest(list(binding)))
        self.sync_native(self.native_capture('submitted', '2026-10-10T12:00:00+08:00'))
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], [saved])


class MaterialJoinTests(unittest.TestCase):
    import test_manual_materials as fixtures
    setUp = fixtures.ManualMaterialTests.setUp
    tearDown = fixtures.ManualMaterialTests.tearDown
    call = fixtures.ManualMaterialTests.call
    upload = fixtures.ManualMaterialTests.upload
    send = fixtures.ManualMaterialTests.send

    def import_same_file_twice(self, *, first_undated=False):
        import wechat_media
        _, receipt = self.upload(b'\x89PNG\r\n\x1a\nsynthetic', 'lab.png')
        for i in range(2):
            request = json.loads((CONTRACTS/'source-to-text/text-attachments-v031-request.json').read_text())
            request['request_id'] = str(i)
            record = request['records'][0]
            record['text_quality'] = 'complete'
            record['text'] += f'（第{i+1}封）'
            record['attachments'][0].update({k: receipt[k] for k in (
                'file_name','mime_type','size_bytes','sha256','file_ref')})
            result = json.loads((CONTRACTS/'text-to-app/text-attachments-v031-output.json').read_text())
            result['request_id'] = request['request_id']
            if first_undated:
                task = result['tasks'][0]
                if i == 0:
                    task['deadline'].update(value=None, precision='unknown', kind='unknown',
                                            status='not_provided', raw=None, basis='未识别出日期')
                    task['evidence'][0]['supports'].remove('deadline')
                else:
                    task['deadline']['value'] = '2027-10-05T09:00:00+08:00'
            with patch.object(wechat_media, 'recognize_v03', return_value=result) as model:
                code, accepted = self.call('/materials/imports', request)
                self.assertEqual(code, 202, accepted)
                wechat_media.wait_for_jobs(app.DB)
                self.assertEqual(model.call_count, 1)
        return receipt

    def test_dated_copy_of_undated_file_retains_one_reminder(self):
        import push_schedule
        self.import_same_file_twice(first_undated=True)
        original, dated = self.call('/workspace')[1]['tasks']['value']
        self.assertIsNone(original['due'])
        self.assertEqual(dated['due'], dict(date='2027-10-05', time='09:00', precision='datetime'))
        self.assertEqual([len(push_schedule.windows(t, push_schedule.DEFAULT_SCHEDULE)) for t in (original, dated)], [0, 1])
        items = self.call('/tasks/'+original['id']+'/duplicates')[1]['items']
        self.assertEqual([(i['task_id'], i['relation']) for i in items], [(dated['id'], 'possible_duplicate')])

    def test_forwarded_file_preserves_byte_evidence_even_on_cache_miss(self):
        receipt = self.import_same_file_twice()
        task, = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual(len(task['recognitionHistory']), 2)
        self.assertEqual([s['source'] for s in self.call('/tasks/'+task['id']+'/duplicates')[1]['sources']],
                         ['manual_file','manual_file'])
        with app.connection() as db:
            facts = [json.loads(row[0]) for row in db.execute('SELECT fact FROM event_sources')]
        self.assertEqual([f['attachment_sha256'] for f in facts], [receipt['sha256']]*2)
