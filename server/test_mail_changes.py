"""Offline target selection on synthetic mail changes. No inbox or model calls."""
from copy import deepcopy
import time
import unittest

import app
import mail_tasks
import mail_trial
from server import eval_same_event, event_store
from test_mail_import import MailCase, model_result


def task(title, course='操作系统', day='2027-04-02', **extra):
    return dict(title=title, course=course, due=dict(date=day, precision='date') if day else None, **extra)


def change(title, course='OS', kind='postpone', reference=None):
    return dict(task(title, course, day='2027-04-09'), content_type='notice',
                notice_type=kind, target_reference=reference)


LAB = task('第三次实验')
OTHER = task('第三次实验', '数据结构与算法')
NEXT = task('第四次实验')
REPORT = task('提交实验三报告')
PAPER = task('提交课程论文初稿', '写作')
REPEAT = task('提交每周进度报告')
LATER = task('提交每周进度报告', day='2027-04-09')
# Each result is an index into the logical tasks, independent of their IDs.
SCENARIOS = [
    ('course', [LAB, OTHER], change('第三次实验延期'), [], 0),
    ('cross-course alias', [LAB, OTHER], change('Lab III 取消', 'DSA', 'cancel'), [], 1),
    ('ordinal beats thread', [LAB, NEXT], change('实验四更新', kind='update'), [0], 1),
    ('reference', [LAB, NEXT], change('提交方式有变', kind='update', reference='Lab 3'), [], 0),
    ('correlated reply', [REPORT, NEXT], change('安排调整', None, 'update'), [0], 0),
    ('same title thread', [LAB, LAB], change('取消第三次实验', kind='cancel'), [1], 1),
    ('old due', [REPEAT, LATER], change('周报延期', reference='原定于2027年4月2日的每周进度报告'), [], 0),
    ('edited title', [task('我改过的标题')], change('实验延期', None), [0], 0),
    ('previous notice', [LAB, dict(LAB, recognitionHistory=[dict(noticeType='update')])],
     change('取消实验三', kind='cancel'), [0, 1], 0),
    ('ambiguity', [LAB, LAB], change('第三次实验延期'), [], None),
    ('cross-course ambiguity', [LAB, OTHER], change('第三次实验延期', None), [], None),
    ('generic', [task('作业')], change('作业延期'), [], None),
    ('no match', [LAB], change('课程论文延期'), [], None),
    ('wrong course in thread', [OTHER], change('第三次实验延期'), [0], None),
    ('wrong ordinal in thread', [NEXT], change('第三次实验延期'), [0], None),
    ('wrong artifact', [REPORT], change('取消实验三代码', kind='cancel'), [0], None),
    ('wrong phase', [PAPER], change('课程论文终稿延期', '写作'), [0], None),
    ('two replies', [LAB, NEXT], change('安排调整', None, 'update'), [0, 1], None),
    ('no original date', [REPEAT, LATER], change('每周进度报告延期'), [], None),
    ('bad original date', [REPEAT], change('周报延期', reference='原定2027-02-30的每周进度报告'), [0], None),
    ('new date alone', [LATER], change('每周进度报告延期'), [], None),
    ('deleted', [dict(LAB, recycleBin={'at': '2027-04-03'})], change('实验三延期'), [0], None),
    ('cancelled', [dict(LAB, status='cancelled')], change('第三次实验延期'), [0], None),
    ('another section', [task('第三次实验', '操作系统1班')], change('第三次实验延期', 'OS 2班'), [0], None),
    ('missing course and date', [task('报告', None, None)], change('报告延期', None), [], None),
    ('unrelated target despite thread', [LAB], change('活动取消', kind='cancel', reference='软件开发分享会'), [0], None),
]


class TargetTests(unittest.TestCase):
    def test_short_undated_titles_are_not_proof_of_a_replay(self):
        for title in ("作业", "提交报告", "实验一", "签到"):
            old = dict(task(title, None, day=None), id="old")
            self.assertIsNone(mail_tasks.best_match([old], old, False, set(), preview=True), title)
            self.assertIsNone(mail_tasks.best_match([old], old, False, {"old"}), title)
        # Existing concrete, unique matches are still eligible.
        prior = dict(LAB, id="lab")
        self.assertEqual(mail_tasks.best_match([prior], LAB, False, set()), "lab")

    def test_synthetic_changes_are_invariant_to_order_and_id(self):
        for name, tasks, incoming, thread, expected in SCENARIOS:
            for ids in (('a', 'z'), ('z', 'a')):
                for order in (1, -1):
                    with self.subTest(name=name, ids=ids, order=order):
                        rows = [dict(t, id=ids[i]) for i, t in enumerate(tasks)]
                        before = deepcopy(rows)
                        actual = mail_tasks.best_match(rows[::order], incoming, True, {ids[i] for i in thread})
                        self.assertEqual(actual, None if expected is None else ids[expected])
                        self.assertEqual(rows, before)

    def test_creation_never_uses_an_id_tie_or_a_conflicting_thread(self):
        rows = [dict(LAB, id='a'), dict(LAB, id='b')]
        self.assertIsNone(mail_tasks.best_match(rows, LAB, False, set()))
        self.assertIsNone(mail_tasks.best_match(rows, OTHER, False, {'a'}))
        self.assertIsNone(mail_tasks.best_match(rows, NEXT, False, {'b'}))
        self.assertEqual(mail_tasks.best_match(rows, LAB, False, {'a'}), 'a')
        # The literal title gets a higher Dice score than an equivalent
        # bilingual title. Both are still equally plausible targets.
        rows[1]['title'] = 'Lab III'
        self.assertIsNone(mail_tasks.best_match(rows, LAB, False, set()))

    def test_dated_imports_never_skip_a_distinct_object_even_in_a_shared_thread(self):
        rows = eval_same_event.parse(eval_same_event.DEFAULT.read_text(encoding='utf-8'))
        for row in rows:
            if not row['id'].startswith(('s3-', 's4-')) or row['expected'] != 'different':
                continue
            for prior, new in ((row['left'], row['right']), (row['right'], row['left'])):
                with self.subTest(case=row['id']):
                    old = dict(prior, id='a')
                    self.assertIsNone(mail_tasks.best_match([old], new, False, set()))
                    if prior.get('due') and new.get('due'):
                        self.assertIsNone(mail_tasks.best_match([old], new, False, {'a'}))
        prior = dict(task('校内外树种分布表'), id='a')
        nudge = task('各位！校内外树种分布表记得交呀')
        self.assertEqual(mail_tasks.best_match([prior], nudge, False, set()), 'a')
        self.assertIsNone(mail_tasks.best_match([prior], task('校内外树种分布表签名页'), False, {'a'}))
        self.assertIsNone(mail_tasks.best_match([dict(prior, due=None)],
                          task('校内外树种分布表签名页', day=None), False, {'a'}))

    def test_reply_with_a_distinct_subject_cannot_borrow_the_thread_for_a_change(self):
        prior = dict(task('校内外树种分布表'), id='a')
        for kind, title in (('cancel', '校内外树种分布表签名页取消'),
                            ('postpone', '校内外树种分布表英文版延期'),
                            ('update', '昆虫行为观测结果更新')):
            self.assertIsNone(mail_tasks.best_match([prior], change(title, kind=kind), True, {'a'}))

    def test_one_dated_event_accepts_an_undated_reminder_without_losing_the_only_deadline(self):
        dated = dict(task('报名校园诗歌创作大赛', None), id='dated')
        reminder = dict(task('校园诗歌创作大赛报名截止', None, day=None), id='unknown')
        second = dict(task(dated['title'], None, day='2027-04-15'), id='other')
        self.assertEqual(mail_tasks.best_match([dated], reminder, False, set()), 'dated')
        self.assertIsNone(mail_tasks.best_match([dated, second], reminder, False, set()))
        self.assertIsNone(mail_tasks.best_match([reminder], dated, False, set()))
        self.assertIsNone(mail_tasks.best_match([dated], dict(reminder, title='参加校园诗歌创作大赛'), False, {'dated'}))
        for title in ('现场施工安全专题讲座', '报名创意写作工作坊'):
            undated = dict(reminder, title=title)
            self.assertIsNone(mail_tasks.best_match([undated], dict(undated, id='new'), False, {'unknown'}))

    def test_unknown_labels_and_event_display_times_cannot_supply_deadline_evidence(self):
        draft = dict(title='提醒：Quiz 2', due='2034-05-13T16:05:00Z')
        card = dict(notice_type='create', deadline={}, valid_until=draft['due'], input_id='mail',
                    sources=[dict(platform='email')], evidence=[])
        incoming = event_store.recognized(None, 'alice', draft, card, dict(requestId='one', storageId='two'), None)
        prior = dict(title='测验二', course='建筑史', due='2034-05-14T00:05:00+08:00', id='prior')
        for source, expected in [('微信', 'prior'), ('邮箱', None), ('不明渠道', None), (None, None)]:
            old = dict(event_store.projection(dict(prior, source=source)), id=prior['id'])
            self.assertEqual(mail_tasks.best_match([old], incoming, False, set()), expected)
        self.assertNotIn('source', draft)
        old = dict(prior, title='地方戏曲赏析会', due=None,
                   eventAt=dict(date='2034-05-14', time='00:05', precision='datetime'))
        new = dict(title=old['title'], course=old['course'], due=None, valid_until=draft['due'])
        self.assertEqual(mail_tasks.best_match([old], new, False, set()), 'prior')
        for other in (dict(new, valid_until='2034-05-13T16:06:00Z'), dict(new, valid_until=None),
                      dict(new, due=draft['due'])):
            self.assertIsNone(mail_tasks.best_match([old], other, False, {'prior'}))


class MailChangePublicationTests(MailCase):
    def test_thread_alone_cannot_swallow_another_undated_action(self):
        aid = self.bind()
        now = time.time()
        for pair, titles in enumerate((('提交课程论文', '准备社团招新材料'), ('确认参会', '领取纪念品'))):
            uid = 100 + pair * 2
            self.box.put(uid, now, titles[0])
            self.check(aid, now)
            self.box.put(uid + 1, now, titles[1], References=f'<m{uid}@example.test>')
            self.check(aid, now)
            self.assertEqual([t['title'] for t in self.tasks()[-2:]], list(titles))


    def test_scheduled_import_uses_the_channel_without_treating_mail_as_a_second_source(self):
        aid = self.bind()
        now = time.time()
        due = dict(date='2038-01-04', precision='datetime', time='19:55')
        original = dict(id='a', source='教学网', title='第六次实验', course='医学统计', due=due,
                        plans=[], subtasks=[], status='not_started')
        other = dict(original, id='b', source='邮箱', title='第七次实验')
        self.assertEqual(self.api('/data/tasks', dict(value=[original, other], version=0), 'PUT')[0], 200)

        def fake(request, error, **kwargs):
            result = model_result(request, error, **kwargs)
            card, = result['tasks']
            card['deadline'].update(value='2038-01-04T19:55:00+08:00', precision='datetime',
                                    kind='deadline', status='explicit', raw=card['description'])
            card['evidence'][0]['supports'].append('deadline')
            card['valid_until'] = '2038-01-04T11:55:00Z'
            return result

        self.model.side_effect = fake
        for uid, title in enumerate(('催交：Lab 6', '催交：Lab 7'), 100):
            self.box.put(uid, now, title)
        self.check(aid, now)
        saved = self.tasks()
        self.assertEqual([t['title'] for t in saved], ['第六次实验', '第七次实验', '催交：Lab 7'])
        self.assertEqual(len(saved[0]['recognitionHistory']), 1)
        self.assertEqual(saved[1], other)

    def test_activity_time_stays_separate_from_deadlines_in_preview_and_publication(self):
        def fake(request, error, **kwargs):
            result = model_result(request, error, **kwargs)
            card, = result['tasks']
            card.update(title='校史馆开放日', type='activity', content_type='notice',
                        valid_until='2038-06-0' + card['description'][-1] + 'T08:30:00Z')
            return result

        self.model.side_effect = fake
        now = time.time()
        self.box.put(98, now, '校史馆开放日 6月1')
        self.box.put(99, now, '校史馆开放日 6月2')
        aid = self.bind()
        mail_trial.run(self.path, aid, app.ApiError)
        code, trial = self.api(f'/mail/accounts/{aid}/trial')
        self.assertEqual(code, 200)
        self.assertEqual(len(trial['items']), 2)
        selection = dict(add_item_ids=[i['item_id'] for i in trial['items']], missed_mail_ids=[])
        self.assertEqual(self.api(f'/mail/accounts/{aid}/trial/decision', selection)[0], 200)
        self.box.put(100, now, '校史馆开放日 6月1')
        self.box.put(101, now, '校史馆开放日 6月3')
        self.check(aid, now)
        tasks = self.tasks()
        self.assertEqual(sorted(t['eventAt']['date'] for t in tasks), ['2038-06-01', '2038-06-02', '2038-06-03'])
        self.assertTrue(all(t['due'] is None for t in tasks))
        # The list and drawer must not suggest that different sessions be merged.
        self.assertEqual(self.api('/tasks/duplicates/summary')[1]['items'], [])
        for task in tasks:
            self.assertEqual(self.api(f"/tasks/{task['id']}/duplicates")[1]['items'], [])

    def test_trial_or_sync_plan_passes_target_and_course_without_overwriting_work(self):
        aid = self.bind()
        now = time.time()
        seeds = [dict(t, id=key, plans=[], subtasks=[], status='completed') for t, key in ((LAB, 'a'), (OTHER, 'z'))]
        self.assertEqual(self.api('/data/tasks', dict(value=seeds, version=0), 'PUT')[0], 200)
        before = self.tasks()

        def fake(request, error, **kwargs):
            result = model_result(request, error, **kwargs)
            card, = result['tasks']
            card.update(notice_type='cancel', course_or_project='OS', course_basis='inferred',
                        target_reference='Lab 3', title='课程安排有变')
            card['evidence'][0]['supports'].extend(['course_or_project', 'target_reference'])
            return result

        self.model.side_effect = fake
        self.box.put(100, now, 'OS 课程安排有变。Lab 3 取消，未延期')
        self.check(aid, now)
        after = self.tasks()
        self.assertEqual(after[:2], before)
        self.assertEqual(len(after), 3)
        self.assertEqual((after[-1]['content_type'], after[-1].get('relatedTaskId')), ('notice', 'a'))
        self.assertEqual(after[-1]['recognitionHistory'][0]['noticeType'], 'cancel')

    def test_unrelated_mailbox_cannot_borrow_thread_authority(self):
        first = self.bind()
        second = self.bind(address='second@pku.edu.cn')
        now = time.time()
        self.box.put(100, now, '提交课程报告')
        self.check(first, now)
        original, = self.tasks()
        self.box.messages.clear()
        self.box.put(101, now, '调整实验延期', **{'References': '<m100@example.test>'})
        self.check(second, now)
        kept, notification = self.tasks()
        self.assertEqual(kept, original)
        self.assertEqual(notification['content_type'], 'notice')
        self.assertNotIn('relatedTaskId', notification)

    def test_topics_need_an_unambiguous_target_even_with_a_thread(self):
        a = dict(task('Lab 3: File Systems'), id='a')
        b = dict(task('Lab 3: Page Tables'), id='b')
        for candidates in ([a, b], [b, a]):
            self.assertIsNone(mail_tasks.best_match(candidates, LAB, False, {'a'}))
        self.assertEqual(mail_tasks.best_match([a], LAB, False, set(), preview=True), 'a')
        self.assertIsNone(mail_tasks.best_match([dict(LAB, id='c')], a, False, set(), preview=True))
        self.assertIsNone(mail_tasks.best_match([a], LAB, False, set(), history=lambda _: None))

    def test_confirmed_date_phrase_does_not_trigger_legacy_replay(self):
        old = dict(id='work', course='', due='2031-05-01T00:30:00+08:00', title='换领调研工作证')
        draft = dict(old, title='换领调研工作证（5月1日前交）', due='2031-04-30T16:30:00Z')
        self.assertEqual(mail_tasks.same_event.compare(old, draft), ('review', 'dated_reminder'))
        self.assertIsNone(mail_tasks.best_match([old], draft, False, {'work'}))


class MailDecisionTests(MailCase):
    """Exercise actual mail ingestion, the shared decision API and account removal."""

    def test_two_unthreaded_messages_with_different_delivery_times_stay_separate(self):
        aid, now = self.bind(), time.time()
        header = b"From: example@dept.edu.cn\r\nSubject: coursework\r\n\r\n"
        for uid in (100, 101):
            self.box.messages[uid] = now + uid - 100, header, "提交实验报告"
            self.check(aid, now + uid - 100)
        self.assertEqual(len(self.tasks()), 2)
        self.assertEqual(len(self.view(self.tasks()[0]["id"])["items"]), 1)

    def test_trial_keeps_both_generic_titles_for_confirmation(self):
        now = time.time()
        for uid, text in enumerate(("提交报告。采购", "提交报告。文献综述"), 95):
            self.box.put(uid, now, text)
        aid = self.bind()
        mail_trial.run(self.path, aid, app.ApiError)
        items = self.api(f"/mail/accounts/{aid}/trial")[1]["items"]
        self.assertEqual([item["title"] for item in items], ["提交报告", "提交报告"])

    def test_undated_generic_mail_in_another_check_is_kept_and_flagged(self):
        aid, now = self.bind(), time.time()
        for uid, text in enumerate(("提交报告。数学建模", "提交报告。软件工程"), 100):
            self.box.put(uid, now, text)
            self.check(aid, now)
        self.assertEqual(len(self.tasks()), 2)
        flags = self.api("/tasks/duplicates/summary")[1]["items"]
        self.assertEqual([flag["possible_duplicate"] for flag in flags], [1, 1])
        for task in self.tasks():
            item, = self.view(task["id"])["items"]
            self.assertEqual(item["decision"], "review")


    def view(self, tid):
        status, result = self.api(f'/tasks/{tid}/duplicates')
        self.assertEqual(status, 200, result)
        return result

    def decide(self, tid, action, **selection):
        view = self.view(tid)
        body = {k: view[k] for k in ('owner', 'generation', 'tasks_version')}
        body.update(selection, operation_id=f"mail-{action}-{view['tasks_version']}")
        status, receipt = self.api(f'/tasks/{tid}/duplicates/{action}', body)
        self.assertEqual(status, 200, receipt)
        return receipt['decision_id']

    def seed(self, title):
        item = dict(id='seed', title=title, due=None, status='not_started', plans=[], subtasks=[])
        self.assertEqual(self.api('/data/tasks', dict(value=[item], version=0), 'PUT')[0], 200)

    def use_lab_model(self):
        def fake(request, error, **kwargs):
            out = model_result(request, error, **kwargs)
            card, = out['tasks']
            card.update(course_or_project='OS', course_basis='inferred', valid_until='2038-04-09T15:59:00Z')
            card['deadline'].update(value='2038-04-09', precision='date', kind='deadline',
                                    status='explicit', raw=card['description'])
            card['evidence'][0]['supports'].extend(['course_or_project', 'deadline'])
            return out

        self.model.side_effect = fake

    def test_trial_keeps_the_subject_and_confirmation_can_be_undone(self):
        self.use_lab_model()
        self.box.put(96, time.time(), 'Lab 8: Scheduling')
        aid = self.bind()
        original = dict(task('实验八', day='2038-04-09'), id='seed', status='not_started', plans=[], subtasks=[])
        status, _ = self.api('/data/tasks', dict(value=[original], version=0), 'PUT')
        self.assertEqual(status, 200)
        mail_trial.run(self.path, aid, app.ApiError)
        url = f'/mail/accounts/{aid}/trial'
        item, = self.api(url)[1]['items']
        self.assertEqual(item['title'], 'Lab 8: Scheduling')
        self.assertEqual(self.view('seed')['decisions'], [])
        status, receipt = self.api(url + '/decision', dict(add_item_ids=[item['item_id']], missed_mail_ids=[]))
        self.assertEqual(status, 200, receipt)
        self.assertEqual(receipt['added_task_ids'], [])
        decision, = self.view('seed')['decisions']
        self.assertEqual(decision['action'], 'auto')
        self.decide('seed', 'undo', decision_id=decision['decision_id'])
        restored, mail = self.tasks()
        self.assertEqual(restored, original)
        self.assertEqual((mail['id'], mail['title']), (decision['other_id'], item['title']))
        self.assertEqual(mail['mailOrigin']['accountId'], aid)

    def test_previous_subject_blocks_a_second_topic_even_after_the_mail_is_imported(self):
        self.use_lab_model()
        aid = self.bind()
        now = time.time()
        for uid, title in enumerate(('实验五', 'Fwd: Lab 5: Process Isolation', 'Lab 5: Paging'), 100):
            self.box.put(uid, now, title)
            self.check(aid, now)
        a, b = self.tasks()
        self.assertEqual((a['title'], len(a['recognitionHistory'])), ('实验五', 2))
        self.assertEqual(b['title'], 'Lab 5: Paging')
        view = self.view(a['id'])
        decision, = view['decisions']
        self.assertEqual((decision['action'], decision['other_title']), ('auto', 'Fwd: Lab 5: Process Isolation'))
        self.assertEqual([s['storage_id'] for s in view['sources']],
                         [entry['storageId'] for entry in a['recognitionHistory']])
        body = {k: view[k] for k in ('owner', 'generation', 'tasks_version')}
        body.update(operation_id='undo-numbered-mail', decision_id=decision['decision_id'])
        for retry in (False, True):
            code, result = self.api(f"/tasks/{a['id']}/duplicates/undo", body)
            self.assertEqual(code, 200, result)
            self.assertEqual(result['replayed'], retry)
            bare, restored, untouched = self.tasks()
            self.assertEqual(bare, dict(a, recognitionHistory=a['recognitionHistory'][:1]))
            self.assertEqual((restored['id'], restored['title']), (decision['other_id'], decision['other_title']))
            self.assertEqual(restored['recognitionHistory'], a['recognitionHistory'][1:])
            self.assertEqual(untouched, b)
            self.assertEqual(self.view(bare['id'])['sources'] + self.view(restored['id'])['sources'], view['sources'])
            self.assertEqual(self.view(bare['id'])['decisions'], [])
        self.decide(bare['id'], 'different', other_id=restored['id'])
        self.box.put(103, now, restored['title'])
        self.check(aid, now)
        bare_again, replayed, untouched = self.tasks()
        self.assertEqual((bare_again, untouched), (bare, b))
        self.assertEqual((replayed['id'], len(replayed['recognitionHistory'])), (restored['id'], 2))

    def test_undo_different_and_replayed_mail_follow_the_original_source(self):
        aid = self.bind()
        self.seed('整理期末表格')
        now = time.time()
        self.box.put(100, now, '整理期末表格')
        self.check(aid)
        prior, = self.tasks()
        view = self.view(prior['id'])
        self.assertEqual([s['source'] for s in view['sources']], ['manual', 'email'])
        self.assertNotIn('mailOrigin', prior)
        decision, = view['decisions']
        self.assertEqual(decision['other_title'], '整理期末表格')
        self.decide('seed', 'undo', decision_id=decision['decision_id'])
        other = decision['other_id']
        self.decide('seed', 'different', other_id=other)
        self.box.put(101, now, '整理期末表格')
        self.check(aid)
        self.assertEqual(len(self.tasks()), 2)
        self.assertEqual([s['source'] for s in self.view(other)['sources']], ['email', 'email'])
        self.assertEqual(self.view('seed')['items'], [])
        self.assertEqual(self.api('/tasks/duplicates/summary')[1]['items'], [])
        self.box.put(102, now, '实验延期', **{'References': '<m100@example.test>'})
        self.check(aid)
        notice = self.tasks()[-1]
        self.assertEqual(notice['relatedTaskId'], other)
        self.assertEqual(self.view(other)['items'][0]['relation'], 'change')
        did = self.decide(other, 'different', other_id=notice['id'])
        self.assertNotIn('relatedTaskId', self.tasks()[-1])
        self.decide(other, 'undo', decision_id=did)
        self.assertEqual(self.tasks()[-1]['relatedTaskId'], other)

    def test_detach_drops_only_the_auto_source_even_inside_another_merge(self):
        aid = self.bind()
        self.seed('整理课程设计报告')
        self.box.put(100, time.time(), '整理课程设计报告')
        self.check(aid)
        decision, = self.view('seed')['decisions']
        second = dict(id='second', title='整理课程设计报告', due=None, status='not_started', plans=[], subtasks=[])
        snapshot = self.api('/workspace')[1]['tasks']
        snapshot['value'].append(second)
        self.assertEqual(self.api('/data/tasks', snapshot, 'PUT')[0], 200)
        manual = self.decide('second', 'merge', other_id='seed')
        self.assertEqual(self.api(f'/mail/accounts/{aid}/remove', dict(delete_tasks=True))[1]['trashed'], 0)
        self.decide('second', 'undo', decision_id=manual)
        self.assertEqual({t['id'] for t in self.tasks()}, {'seed', 'second'})
        view = self.view('seed')
        self.assertEqual(view['decisions'], [])
        self.assertEqual([s['source'] for s in view['sources']], ['manual'])
        self.assertFalse(any(t.get('recognitionHistory') for t in self.tasks()))
        with app.connection() as db:
            self.assertFalse(db.execute("SELECT 1 FROM mail_threads WHERE user_id='a' AND task_id=?",
                                        (decision['other_id'],)).fetchone())

    def test_merging_a_flagged_item_never_teaches_the_sender_as_deleted(self):
        aid = self.bind()
        self.box.put(100, time.time(), '核对课程实习证明')
        self.check(aid)
        snapshot = self.api('/workspace')[1]['tasks']
        original, = snapshot['value']
        self.assertTrue(original['reviewPending'])
        snapshot['value'].append(dict(id='manual', title=original['title'], due=None, plans=[],
                                      subtasks=[], status='not_started'))
        self.assertEqual(self.api('/data/tasks', snapshot, 'PUT')[0], 200)
        choice = self.decide('manual', 'merge', other_id=original['id'])
        self.decide('manual', 'undo', decision_id=choice)
        self.assertIn(original, self.tasks())
        with app.connection() as db:
            self.assertFalse(db.execute("SELECT 1 FROM usage_events WHERE event='mail_item_deleted'").fetchone())

    def test_trial_rechecks_new_manual_sources_but_explicit_history_reopen_stays_separate(self):
        self.box.put(95, time.time(), '整理课程设计报告')
        aid = self.bind()
        mail_trial.run(self.path, aid, app.ApiError)
        url = f'/mail/accounts/{aid}/trial'
        item, = self.api(url)[1]['items']
        self.seed(item['title'])
        code, receipt = self.api(url + '/decision', dict(add_item_ids=[item['item_id']], missed_mail_ids=[]))
        self.assertEqual(code, 200, receipt)
        self.assertEqual(receipt['added_task_ids'], [])
        self.assertEqual(len(self.view('seed')['sources']), 2)
        self.assertEqual(self.api(f'/mail/accounts/{aid}/remove', dict(delete_tasks=True))[1]['trashed'], 0)
        batch, = self.api('/recognition/batches')[1]
        candidate, = batch['items']
        self.assertEqual(candidate['state'], 'ignored')
        code, _ = self.api(f"/recognition/candidates/{candidate['id']}/resolve",
                           dict(action='reopen', version=candidate['version']))
        self.assertEqual(code, 200)
        self.assertEqual(len(self.tasks()), 2)
        self.assertEqual(self.view('seed')['decisions'], [])
