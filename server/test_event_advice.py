"""Second opinions are bounded, offline-testable and can never bypass rule conflicts."""
from collections import deque
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from server import event_advice as advice, eval_same_event as evaluation, model_queue, same_event


LEFT = dict(title='物理实验二', course='物理', source='manual', due='2027-01-08', native_id='sensitive',
            attachment_sha256='ab'*32, description='secret text')
RIGHT = dict(title='第二次实验', course='物理', source='email', thread_id='private-thread')
YES = dict(decision='same', reason='同课程、同编号')


class AdviceTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {'NIUMA_DEDUP_MODEL': 'local-stub'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        window = patch.object(advice, '_calls', deque())
        window.start()
        self.addCleanup(window.stop)

    def batch(self, count=1):
        items = [dict(task_id=i, decision='review', reason='insufficient_context') for i in range(count)]
        advice.annotate(items, {i: (LEFT, RIGHT) for i in range(count)})
        return [item.get('suggestion') for item in items]

    def test_only_eligible_reviews_expose_minimal_fields(self):
        stub = Mock(return_value=YES)
        for other in (LEFT, dict(RIGHT, title='实验三'), dict(RIGHT, course='化学'), dict(RIGHT, due='2027-01-09')):
            rule = same_event.compare(LEFT, other)
            self.assertIsNone(advice.advise(LEFT, other, rule, stub), rule)
        stub.assert_not_called()
        result = advice.advise(LEFT, RIGHT, same_event.compare(LEFT, RIGHT), stub)
        self.assertEqual(result, YES)
        payload = stub.call_args.args[0]
        for key in ('left', 'right'):
            self.assertEqual(set(payload[key]), {'title', 'course', 'role', 'day', 'time', 'change'})
        for secret in ('sensitive', 'secret text', 'private-thread', 'ababab'):
            self.assertNotIn(secret, json.dumps(payload))
        weak = dict(title='作业')
        self.assertEqual(advice.advise(weak, weak, same_event.compare(weak, weak), stub)['decision'], 'review')

    def test_bad_outputs_busy_queue_timeout_and_disabled_return_to_rules(self):
        initial = model_queue.ACTIVE.active
        with patch.object(advice, 'local_prediction') as stub:
            for invalid in (None, {}, dict(YES, reason=''), dict(YES, reason='x'*161),
                            dict(YES, reason='\n文'), dict(YES, override=True), dict(YES, decision='maybe')):
                stub.return_value = invalid
                self.assertEqual(self.batch(), [None])
            stub.side_effect = TimeoutError('late')
            self.assertEqual(self.batch(), [None])
            stub.reset_mock()
            with patch.object(model_queue.ACTIVE, 'acquire', return_value=False):
                self.assertEqual(self.batch(), [None])
            for settings in ({'NIUMA_DEDUP_MODEL_BUDGET': '0'}, {'NIUMA_DEDUP_MODEL_PORT': 'x'},
                             {'NIUMA_DEDUP_MODEL': ''}):
                with patch.dict(os.environ, settings):
                    self.assertEqual(self.batch(), [None])
            stub.assert_not_called()
        self.assertEqual(model_queue.ACTIVE.active, initial)

    def test_budget_caps_and_restores_slots(self):
        with patch.object(advice, 'local_prediction', return_value=YES) as stub:
            with patch.dict(os.environ, NIUMA_DEDUP_MODEL_BUDGET='1'):
                self.assertEqual(self.batch(2), [YES, None])
            with patch.dict(os.environ, NIUMA_DEDUP_MODEL_BUDGET='100'):
                for _ in range(5):
                    self.batch(8)
            self.assertEqual(stub.call_count, 20)
            self.assertTrue(all(0 < c.args[-1] <= 2 for c in stub.call_args_list))
            with patch.object(advice.time, 'monotonic', return_value=advice.time.monotonic()+61):
                self.assertEqual(self.batch(4), [YES, YES, YES, None])

    def test_loopback_adapter_parses_only_structured_answers(self):
        with patch.object(advice.http.client, 'HTTPConnection') as connection:
            client = connection.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(dict(choices=[dict(message=dict(content=json.dumps(YES)))])).encode()
            self.assertEqual(self.batch(), [YES])
            self.assertEqual(connection.call_args.args, ('127.0.0.1', 11434))
            self.assertEqual(client.request.call_args.args[:2], ('POST', '/v1/chat/completions'))
            client.close.assert_called_once()
            for bad in (b'wrong', b'{}', b'x'*16385):
                response.read.return_value = bad
                self.assertEqual(self.batch(), [None])

    def test_replay_and_stub_share_guards_and_do_not_consult_runtime(self):
        cases = [dict(id=k, left=LEFT, right=RIGHT, expected='same') for k in 'abcd']
        cases.append(dict(id='deny', left=LEFT, right=dict(RIGHT, title='实验三'), expected='different'))
        with tempfile.TemporaryDirectory() as tmp, patch.object(advice, 'local_prediction') as runtime:
            path = Path(tmp)/'predictions.json'
            for invalid in ({'a': {'decision': 'same'}}, {'not-in-set': YES}, {'a': dict(YES, reason=1)}):
                path.write_text(json.dumps(invalid))
                with self.assertRaises(ValueError):
                    evaluation.load_model(path, cases)
            path.write_text(json.dumps(dict(a=YES, b=dict(YES, decision='different'),
                                            c=dict(YES, decision='review'), deny=YES)))
            report = evaluation.score(cases, details=True, model=evaluation.load_model(path, cases))
            self.assertEqual(report['assisted'], 3)
            self.assertEqual(report['confusion']['same'], dict(same=1, review=2, different=1))
            self.assertEqual(report['false_merges'], 0)
            self.assertEqual(evaluation.score(cases, model=evaluation.load_model('stub', cases))['auto_matched'], 4)
            runtime.assert_not_called()

    def test_slow_response_is_interrupted_even_if_it_is_sending_bytes(self):
        import threading
        interrupted = threading.Event()
        with patch.object(advice.http.client, 'HTTPConnection') as connection:
            client = connection.return_value
            client.sock.shutdown.side_effect = lambda mode: interrupted.set()
            response = client.getresponse.return_value
            response.status = 200
            def read(_limit):
                if interrupted.wait(1):
                    raise TimeoutError()
                return b'{}'
            response.read.side_effect = read
            with self.assertRaises(TimeoutError):
                advice.local_prediction({}, 'stub', 1234, .03)
            client.close.assert_called_once()
            response.close.assert_called_once()

    def test_same_suggestion_cannot_erase_an_unexplained_qualifier_or_distinct_record(self):
        cases = evaluation.parse(evaluation.DEFAULT.read_text(encoding='utf-8'))
        report = evaluation.score(cases, model=evaluation.load_model('stub', cases), details=True)
        self.assertGreater(report['assisted'], 0)
        self.assertEqual(report['false_merges'], 0, [r for r in report['details']
                         if r['decision'] == 'same' and r['expected'] == 'different'])
        original = dict(title='城市地貌勘探清单', course='城市科学', due='2029-04-09')
        other = dict(original, title='城市地貌勘探清单的译文')
        rule = same_event.compare(original, other)
        self.assertEqual(rule, ('review', 'similar_title'))
        stub = Mock(return_value=YES)
        self.assertEqual(advice.advise(original, other, rule, stub)['decision'], 'review')
        for value in ('different', 'review'):
            stub.return_value = dict(YES, decision=value)
            self.assertEqual(advice.advise(original, other, rule, stub), stub.return_value)
        one = dict(original, source='teaching_web', native_id='1')
        two = dict(other, source='teaching_web', native_id='2')
        stub.reset_mock()
        self.assertIsNone(advice.advise(one, two, same_event.compare(one, two), stub))
        stub.assert_not_called()
