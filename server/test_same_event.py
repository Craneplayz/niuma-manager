"""Offline pair contract and safety checks."""
import json
import unittest
from server import eval_same_event as evaluation


class EventContractTests(unittest.TestCase):
    def test_invalid_cases_are_rejected_before_inference(self):
        row = dict(id='x', left=dict(title='a'), right=dict(title='b'), expected='same')
        for cases in ([], [row, row], [dict(row, expected='review')], [dict(row, other=True)],
                      [dict(row, left=dict(title=' '))], [dict(row, left=dict(title='a', due='2026-02-30'))],
                      [dict(row, left=dict(title='a', native_id='no-scope'))],
                      [dict(row, left=dict(title='a', due=dict(date='2026-09-09', precision='datetime')))]):
            with self.subTest(cases=cases), self.assertRaises(ValueError):
                evaluation.parse(json.dumps(dict(contract_version='same-event/0.1', cases=cases)))
        with self.assertRaisesRegex(ValueError, 'duplicate JSON key'):
            evaluation.parse('{"id":1,"id":2}')

    def test_metrics(self):
        case = dict(id='one', left=dict(title='周报'), right=dict(title='周报'), expected='same')
        result = evaluation.score([case])
        self.assertEqual(result['review_rate'], 1)
        self.assertEqual(result['missed_rate'], 0)
        self.assertEqual(result['not_auto_matched_rate'], 1)
        self.assertIsNone(result['false_merge_rate'])

    def test_dev_set_keeps_counterexamples_and_matches_reminders(self):
        cases = evaluation.parse(evaluation.DEFAULT.read_text(encoding='utf-8'))
        report = evaluation.score(cases, details=True)
        self.assertEqual(report['false_merges'], 0, [r for r in report['details']
                         if r['decision'] == 'same' and r['expected'] == 'different'])
        self.assertGreaterEqual(report['confusion']['same']['same'], 20)
        self.assertGreaterEqual(report['confusion']['different']['different'], 22)
        self.assertEqual(report['review'] + report['missed'] + report['false_merges']
                         + sum(report['confusion'][s][s] for s in ('same', 'different')), len(cases))

    def test_new_variants_recall_and_pair_symmetry(self):
        from server.same_event import compare
        cases = evaluation.parse(evaluation.DEFAULT.read_text(encoding='utf-8'))
        for row in cases:
            with self.subTest(row=row['id']):
                self.assertEqual(compare(row['left'], row['right']), compare(row['right'], row['left']))
        new = evaluation.score([row for row in cases if row['id'].startswith('s2-')])
        self.assertGreaterEqual(min(new['positives'], new['negatives']), 50)
        self.assertLessEqual(new['missed_rate'], .05)
        self.assertGreaterEqual(new['auto_matched_rate'], .75)
        self.assertEqual(new['false_merges'], 0)

    def test_reminder_object_needs_compatible_clock_and_artifact(self):
        from server.same_event import compare
        left = dict(title='提交小组调研方案', course='社会实践', due='2027-03-16T18:30:00+08:00')
        right = dict(left, title='温馨提示：请各组按要求提交调研方案，今天下午截止', due='2027-03-16T10:30:00Z')
        self.assertEqual(compare(left, right), ('same', 'reminder_object'))
        for other in (dict(right, due='2027-03-16'), dict(right, due='2027-03-16T11:30:00Z'),
                      dict(right, title='提醒：交个人调研方案'), dict(right, title='提醒：交小组调研方案初稿')):
            self.assertNotEqual(compare(left, other)[0], 'same')

    def test_explicit_conflicts_outweigh_verified_evidence(self):
        from server.same_event import compare
        origin = dict(title='第三次实验代码', course='2027春 OS 1班', due='2027-05-07',
                      source='teaching_web', native_id='item', attachment_sha256='a'*64)
        for other in (dict(origin, title='Lab 4 code'), dict(origin, title='Lab 3 report'),
                      dict(origin, course='2027秋 OS'), dict(origin, course='操作系统 2班'),
                      dict(origin, course='DSA'), dict(origin, content_type='notice')):
            self.assertEqual(compare(origin, other)[0], 'different', other)
        self.assertEqual(compare(origin, dict(origin, course='Systems Foundations'))[0], 'review')

    def test_typed_ordinals_keep_units_and_literal_topic(self):
        from server.same_event import compare, features
        event = dict(title='课程作业第九题', course='海洋学', due='2027-03-16')
        self.assertEqual(features(event).numbers, (('题', '9'),))
        self.assertEqual(compare(event, dict(event, title='第九次作业'))[0], 'different')
        for chinese, english in [('第十二章第三题', 'Chapter XII Question Three'),
                                 ('第八次实验', 'Eighth Lab'), ('网络代理大作业', 'Project: 网络代理')]:
            self.assertEqual(compare(dict(event, title=chinese), dict(event, title=english))[0], 'same')

    def test_class_labels_in_title_and_distinct_named_projects_remain_separate(self):
        from server.same_event import compare
        evidence = dict(due='2027-11-06T08:50:00+08:00', attachment_sha256='c'*64)
        for a, b in [('OS 2班 第五次实验', 'OS 3班 第五次实验'),
                     ('A班交第2次作业', 'B班交第2次作业'), ('Project: Parser', 'Crawler 大作业')]:
            self.assertEqual(compare(dict(evidence, title=a, course='OS'),
                                     dict(evidence, title=b, course='OS'))[0], 'different')
        for x, y in [('第三次课堂小测', 'Quiz 3'), ('提交检索系统说明书', '转发：检索系统说明书今天上午8:50前交')]:
            self.assertEqual(compare(dict(title=x, course='量子信息', due=evidence['due']),
                                     dict(title=y, course='量子信息', due=evidence['due']))[0], 'same')
