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
