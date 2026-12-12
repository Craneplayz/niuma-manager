"""Synthetic workspace scoring and adapter invariants, independent of the held-out suites."""
from copy import deepcopy
import json
import unittest

from server import eval_same_event, eval_workspaces


def event(name, title, **fields):
    action = dict(title=title, due='2035-11-20', course='声乐训练')
    action.update(fields)
    return dict(identity=name, action=action)


def scenario(sid, *events, mode='query'):
    return dict(id=sid, events=list(events), mode=mode)


def parse(*rows):
    data = json.dumps(dict(contract_version='same-event-workspace/0.1', scenarios=rows))
    return eval_workspaces.parse(data, eval_same_event.unique_object)


class WorkspaceTests(unittest.TestCase):
    def test_actual_selection_and_visible_reviews(self):
        short = event('a', '第四次作业')
        full = event('a', 'HW4: Breath Control')
        next_task = event('b', '第五次作业')
        alternate = event('c', 'HW4: Vocal Range')
        rows = parse(scenario('one', short, full),
                     scenario('many', next_task, short, full),
                     scenario('many-reversed', short, next_task, full),
                     scenario('ambiguous', full, alternate, short),
                     scenario('different', short, next_task),
                     scenario('absent', short, event('d', '第四次作业附件')),
                     scenario('order', short, next_task, full, mode='arrival'))
        before = deepcopy(rows)
        report = eval_workspaces.score(rows)
        self.assertEqual(rows, before)
        self.assertEqual(report['order_sensitive'], 0)
        groups = report['groups']
        self.assertEqual(groups['single']['auto_matched'], 1)
        self.assertEqual(groups['multiple']['auto_matched'], 2)
        self.assertEqual(groups['multiple']['review_positive'], 1)
        self.assertEqual(groups['no_target']['different'], 1)
        self.assertEqual(groups['no_target']['review_negative'], 1)
        arrival = groups['arrival']
        self.assertEqual((arrival['runs'], arrival['steps'], arrival['auto_matched']), (6, 12, 6))
        for results in groups.values():
            self.assertEqual(results['false_merges'], 0)
            self.assertEqual(results['missed'], 0)
            self.assertEqual(results['steps'], results['positives'] + results['negatives'])

    def test_gold_labels_never_influence_selection_and_wrong_targets_are_not_successes(self):
        # Deliberately contradict a strong input signal to test the scorer.
        one = event('a', '实验八')
        other = event('b', '实验九')
        incoming = event('b', 'Lab 8')
        rows = parse(scenario('wrong', one, other, incoming),
                     scenario('unrelated-review', event('c', '实验八报告'), other, incoming),
                     scenario('no-target', one, incoming),
                     scenario('sensitive', event('e', '作业四'), event('f', '作业四'),
                              event('g', '作业四'), mode='arrival'))
        report = eval_workspaces.score(rows)
        groups = report['groups']
        many = groups['multiple']
        self.assertEqual((many['auto_matched'], many['false_merges'], many['wrong_target']), (0, 1, 1))
        self.assertEqual((many['missed'], many['review']), (1, 0))
        self.assertEqual(groups['no_target']['false_merges'], 1)
        self.assertEqual(groups['single']['auto_matched_rate'], None)
        self.assertEqual(groups['arrival']['false_merges'], 12)

    def test_order_sensitivity_compares_member_sets_not_surviving_ids(self):
        # The bare action can join either topic individually. With both topics
        # present it must remain separate. Their histories must never be bridged.
        rows = parse(scenario('collision', event('x', '实验五'), event('x', '实验五 频率变化'),
                              event('y', '实验五 和声训练'), mode='arrival'))
        result = eval_workspaces.score(rows)
        self.assertEqual(result['order_sensitive'], 1)
        self.assertGreater(result['groups']['arrival']['review'], 0)
        self.assertLess(result['groups']['arrival']['auto_matched'] +
                        result['groups']['arrival']['false_merges'], 6)

    def test_mail_selection_uses_the_shared_publisher_and_real_review_links(self):
        short = event('a', '实验五', source='email', thread_id='same')
        full = event('a', '实验五 频率变化', source='email', thread_id='same')
        other = event('b', '实验五 和声训练', source='email')
        rows = parse(scenario('ambiguous', full, other, short),
                     scenario('collision', short, full, other, mode='arrival'))
        report = eval_workspaces.score(rows, mail=True)
        self.assertEqual(report['engine'], 'mail_tasks')
        self.assertEqual(report['groups']['multiple']['review_positive'], 1)
        self.assertEqual(report['groups']['arrival'], eval_workspaces.score(rows)['groups']['arrival'])
        self.assertEqual(report['order_sensitive'], 1)

    def test_no_course_is_review_even_in_a_workspace_of_one(self):
        rows = parse(scenario('review', event('a', '房卡登记', course=None),
                              event('a', '房卡登记 11月20日前交', course='')))
        group = eval_workspaces.score(rows)['groups']['single']
        self.assertEqual((group['review_positive'], group['auto_matched'], group['missed']), (1, 0, 0))

    def test_external_scenarios_are_strict_and_permutations_are_bounded(self):
        a = event('a', '作业1')
        for row in (scenario('empty'), scenario('one', a), scenario('bad-mode', a, a, mode='compare'),
                    scenario('huge', *([a]*5), mode='arrival'), scenario('missing', a, dict(action=a['action'])),
                    scenario('invalid', a, event('x', 'a', due='2027-09-31')),
                    scenario('change', a, event('x', 'a', notice_type='postpone')),
                    scenario('illegal', a, event('x', 'a', unknown='x'))):
            with self.assertRaises(ValueError):
                parse(row)
        with self.assertRaises(ValueError):
            parse(scenario('dup', a, a), scenario('dup', a, a))
        with self.assertRaises(ValueError):
            eval_workspaces.parse('{"scenarios":[],"scenarios":[]}', eval_same_event.unique_object)

    def test_isolated_suites_use_disjoint_subjects_and_aggregate_results(self):
        from server import event_suites
        self.assertTrue(set(event_suites.PAIR_TOPICS).isdisjoint(event_suites.WORK_TOPICS))
        cases = eval_same_event.parse(json.dumps(event_suites.pairs()))
        totals = eval_same_event.score_groups(cases)
        self.assertEqual(sum(g['total'] for g in totals['groups'].values()), totals['total'])
        self.assertNotIn('details', totals)
        self.assertEqual(totals['false_merges'], 0)
        self.assertEqual(totals['missed'], 0)
        rows = eval_workspaces.parse(json.dumps(event_suites.workspaces()), eval_same_event.unique_object)
        result = eval_workspaces.score(rows)
        self.assertEqual(sum(g['scenarios'] for g in result['groups'].values()), result['total'])
        self.assertTrue(all(g['steps'] and not g['false_merges'] and not g['missed']
                            for g in result['groups'].values()))
        self.assertNotIn('details', result)

    def test_builtin_evaluation_cannot_print_individual_predictions(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from unittest.mock import patch
        for mode in ('--isolated', '--workspace'):
            for extra in (['--details'], ['--id-prefix', 'x'], ['--model', 'stub'], ['--check-forms']):
                with patch('sys.argv', ['score', mode, *extra]), redirect_stderr(StringIO()):
                    with self.assertRaises(SystemExit) as exc:
                        eval_same_event.main()
                    self.assertEqual(exc.exception.code, 2)
