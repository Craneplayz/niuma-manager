"""Offline target selection on synthetic mail changes. No inbox or model calls."""
from copy import deepcopy
import time
import unittest

import mail_tasks
from server import eval_same_event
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


class MailChangePublicationTests(MailCase):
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
