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

    def test_conversational_pairs_and_only_numeric_diagnostics(self):
        from server.same_event import compare, MIN_OVERLAP
        cases = [row for row in evaluation.parse(evaluation.DEFAULT.read_text(encoding='utf-8'))
                 if row['id'].startswith('s3-')]
        report = evaluation.score(cases, details=True)
        self.assertGreaterEqual(min(report['positives'], report['negatives']), 50)
        self.assertGreaterEqual(report['auto_matched_rate'], .60)
        self.assertLessEqual(report['missed_rate'], .05)
        self.assertEqual(report['false_merges'], 0)
        for row, result in zip(cases, report['details']):
            evidence = {}
            reverse = compare(row['right'], row['left'], diagnostics=evidence)
            self.assertEqual(reverse, (result['decision'], result['reason']))
            self.assertEqual(evidence, result.get('overlap', {}), row['id'])
            self.assertTrue(all(type(v) in (bool, int) for v in evidence.values()))
            if result['reason'] == 'action_overlap':
                self.assertTrue(evidence['supported'] and evidence['covered'])
                self.assertTrue(MIN_OVERLAP <= evidence['score'] <= 100)

    def test_new_object_and_deadline_confirm_each_other_but_never_override_a_conflict(self):
        from server.same_event import compare, features
        orig = dict(title='香气盲测分组记录', course='嗅觉感知', due='2028-03-23T01:05:00Z')
        nudge = dict(orig, title='各位～香气盲测分组记录记得发呀！', due='2028-03-23T09:05:00+08:00')
        self.assertEqual(compare(orig, nudge), ('same', 'action_overlap'))
        self.assertEqual(compare(orig, dict(nudge, due='2028-03-23'))[0], 'same')
        self.assertEqual(compare(orig, dict(orig, title='香气盲测分组记录 DDL ９：０５'))[0], 'same')
        self.assertEqual(features(dict(orig, title='练习五 / 三角测距')).numbers, (('练习', '5'),))
        for other in (dict(nudge, due=None), dict(nudge, course=None),
                      dict(nudge, due='2028-03-23T09:06:00+08:00'),
                      dict(nudge, course='艺术感知'), dict(nudge, content_type='notice'),
                      dict(nudge, title='香气盲测分组记录 DDL 09:50'),
                      dict(nudge, title='香气盲测分组记录，请另交扫描件哦'),
                      dict(nudge, title='香气盲测分组记录别交了'),
                      dict(nudge, title='香气盲测分组记录（上午场）'),
                      dict(nudge, title='香气盲测分组记录，记得交附件呀')):
            self.assertNotEqual(compare(orig, other)[0], 'same', other)
        for source in ('teaching_web', 'public'):
            self.assertNotEqual(compare(dict(orig, source=source, native_id='x'),
                                        dict(nudge, source=source, native_id='y'))[0], 'same')
        for suffix in ('签字页', '示例图', '补写心得'):
            common = dict(orig, attachment_sha256='0'*64)
            self.assertNotEqual(compare(common, dict(common, title=orig['title']+suffix))[0], 'same')

    def test_abbreviations_require_more_than_generic_numbers_or_date_alone(self):
        from server.same_event import compare
        left = dict(title='露天测绘用地边界图', course='Urban Land Planning', due='2028-03-23T15:35:00Z')
        right = dict(left, course='ULP')
        self.assertEqual(compare(left, right), ('same', 'action_overlap'))
        for other in (dict(right, due='2028-03-23'), dict(right, course='UL'),
                      dict(right, course='UPL'), dict(right, course='Urban Land')):
            self.assertNotEqual(compare(left, other)[0], 'same')
        self.assertNotEqual(compare(dict(left, title='Lab 4'), dict(right, title='实验四'))[0], 'same')

    def test_long_and_nearly_equal_but_distinct_objects_do_not_get_absorbed(self):
        from server.same_event import compare, MAX_OVERLAP_LENGTH
        raw = dict(title='Lab 2 橙色滤光片透射谱', course='光电实践', due='2028-03-23T12:30:00Z')
        self.assertEqual(compare(raw, dict(raw, title='橙色滤光片透射谱 / 实验二'))[0], 'same')
        for obj in ('橙色滤光片反射谱', '蓝色滤光片透射谱', '橙色滤光片透射谱翻译'):
            self.assertNotEqual(compare(raw, dict(raw, title=obj + ' 实验二记得交！'))[0], 'same')
        large = dict(raw, title='长' * MAX_OVERLAP_LENGTH + '测量汇总')
        diagnostics = {}
        self.assertNotEqual(compare(large, dict(large, title=large['title']+'呀'),
                                    diagnostics=diagnostics)[0], 'same')
        self.assertEqual(diagnostics, {})

    def test_spaced_ordinals_do_not_lose_digits_or_swap_subjects(self):
        from server.same_event import compare, features
        base = dict(title='第 十 一 章 随堂反馈', course='材料化学', due='2028-12-01')
        for zh, en in (('第 十 一 章 随堂反馈', 'Chapter 11 随堂反馈'),
                       ('第 十 一 次 作 业', 'HW 11'), ('实验 十 一', 'Lab 11')):
            self.assertEqual(compare(dict(base, title=zh), dict(base, title=en))[0], 'same')
        self.assertEqual(features(dict(base, title='实验八 百叶窗结构')).numbers, (('实验', '8'),))
        a = dict(base, title='实验一 气体扩散，实验二 反应动力学')
        b = dict(base, title='实验二 气体扩散，实验一 反应动力学')
        self.assertNotEqual(compare(a, b)[0], 'same')
        self.assertNotEqual(compare(b, a)[0], 'same')

    def test_json_forms_match_prepared_publication_even_across_utc_midnight(self):
        from itertools import product
        from server import same_event
        # Exactly the same day or instant, including a UTC day and year rollover.
        dates = ['2032-01-01', dict(date='2032-01-01', precision='date')]
        minutes = ['2031-12-31T16:05:00Z', '2032-01-01T00:05:00+08:00',
                   dict(date='2032-01-01', time='00:05', precision='datetime')]
        pairs = []
        fixtures = [
            ('第七章', 'Chapter7', 'same'),
            ('第三次实验', 'Re: LAB 3 提醒', 'same'),
            ('Xyz 2', 'xyz2', 'same'),
            ('实验二', 'Lab3', 'different'),
            ('第七章', '第七次作业', 'different'),
        ]
        for title, alternate, expected in fixtures:
            for a, b in product(dates+minutes, repeat=2):
                left = dict(course='光谱分析', title=title, due=a, source='teaching_web', native_id='r1')
                right = dict(course='光谱分析', title=alternate, due=b, source='email',
                             native_id='r2', thread_id='ref1')
                pairs.append(dict(id=str(len(pairs)), expected=expected, left=left, right=right))
        raw = json.dumps(dict(contract_version='same-event/0.1', cases=pairs))
        data = evaluation.parse(raw)
        rows = evaluation.score(data, details=True)['details']
        for row, pair in zip(rows, data):
            left, right = pair['left'], pair['right']
            a, b = same_event.features(left), same_event.features(right)
            self.assertEqual((a.day, b.day), ('2032-01-01', '2032-01-01'))
            for action, event in ((a, left), (b, right)):
                self.assertEqual(action.clock, '00:05' if event['due'] in minutes else '')
            self.assertEqual((row['decision'], row['reason']), same_event.compare_actions(a, b, left, right))
            self.assertEqual(row['decision'], pair['expected'], pair)

    def test_empty_courses_preserve_reasons_identifiers_and_precision(self):
        from server import same_event
        left = dict(title='第三次实验', source='email', native_id='r1', thread_id='x',
                    course=None, due='2032-01-01T00:05:00+08:00')
        right = dict(left, title='Lab3', native_id='r2', due='2032-01-01', course='')
        # Exercise same thread, distinct records, missing context and a true time conflict.
        variants = [(left, right), (dict(left, source='teaching_web'), dict(right, source='teaching_web')),
                    (dict(left, course='光谱分析'), dict(right, source='manual')),
                    (left, dict(right, due='2031-12-31T16:06:00Z'))]
        for x, y in variants:
            expected = same_event.compare(x, y)
            for a in evaluation.input_forms(x):
                for b in evaluation.input_forms(y):
                    self.assertEqual(same_event.compare(a, b), expected)
                    self.assertEqual(same_event.compare(b, a), expected)
        self.assertEqual(same_event.compare(*variants[1]), ('review', 'distinct_records'))
        self.assertEqual(same_event.compare(*variants[3]), ('review', 'time_conflict'))
        cases = evaluation.parse(evaluation.DEFAULT.read_text(encoding='utf-8'))
        checked = evaluation.check_forms(cases)
        self.assertGreater(checked['variants'], len(cases))
        self.assertEqual(checked['mismatched_ids'], [])

    def test_forwarding_and_number_markers_are_not_delivery_requirements(self):
        from server.same_event import compare
        item = dict(title='第九次实验', course='仪器分析', due='2030-01-07', source='teaching_web', native_id='a')
        for title in ('Lab No. 9', '9th Lab', '实验〇九', 'Lab 9 — 还剩1天到期',
                      '转发：实验九的提交说明', 'Fw: Lab9 instructions', '提醒：第九次实验的截止时间为明晚'):
            other = dict(item, title=title, source='email', native_id='b', due='2030-01-07T11:30:00Z')
            self.assertEqual(compare(item, other)[0], 'same', title)
            self.assertEqual(compare(item, other), compare(other, item))
        for title in ('Fw: Lab 9 原理说明', 'Fwd: 实验九说明书', 'Fw: 提交实验九的说明',
                      '实验九说明', '实验九设计说明', 'Fw: 实验十说明', '实验九答辩说明'):
            self.assertNotEqual(compare(item, dict(item, title=title, source='email'))[0], 'same', title)
        other = dict(item, title='Fw: Lab9 说明', source='email')
        for candidate in (dict(other, due='2030-01-08'), dict(other, course='定量分析'),
                          dict(other, source='teaching_web', native_id='b'), dict(other, content_type='notice')):
            self.assertNotEqual(compare(item, candidate)[0], 'same')

    def test_course_evidence_and_anonymous_numbered_reminders(self):
        from server.same_event import compare
        base = dict(course='医学统计', title='第六次实验', due='2033-04-21T17:45:00+08:00',
                    source='teaching_web', native_id='n')
        nudge = dict(base, course='', title='催交：Lab 6', source='email')
        self.assertEqual(compare(base, nudge), ('same', 'numbered_reminder'))
        for other in (dict(nudge, due='2033-04-21'), dict(nudge, course='药物化学'),
                      dict(nudge, title='Lab 6'), dict(nudge, title='提醒：Lab6 图注'),
                      dict(nudge, title='催交：Lab7'), dict(nudge, due=None)):
            self.assertNotEqual(compare(base, other)[0], 'same')
        bare = dict(base, course=None)
        self.assertNotEqual(compare(bare, nudge)[0], 'same')
        self.assertEqual(compare(base, dict(nudge, title='Lab 6（医学统计）', due='2033-04-21'))[0], 'same')
        self.assertNotEqual(compare(base, dict(nudge, title='Lab 6 医学统计'))[0], 'same')
        for course, short in [('交通地理学', '交地'), ('Environmental Chemistry', 'EC')]:
            full = dict(base, course=course, title='城区土壤采样坐标')
            alt = dict(full, course=short)
            self.assertEqual(compare(full, alt)[0], 'same')
            self.assertNotEqual(compare(full, dict(alt, due='2033-04-21'))[0], 'same')

    def test_missing_date_requires_one_specific_event_and_the_same_role(self):
        from server.same_event import compare
        dated = dict(title='报名青瓷纹饰创意设计展', source='email', due='2034-05-20')
        open_item = dict(title='青瓷纹饰创意设计展报名截止', source='manual', due=None)
        self.assertEqual(compare(dated, open_item), ('same', 'named_event'))
        self.assertEqual(compare(open_item, dated), ('same', 'named_event'))
        for other in (dict(open_item, title='参加青瓷纹饰创意设计展'), dict(open_item, due='2034-05-21'),
                      dict(open_item, content_type='notice'), dict(open_item, title='报名青瓷纹饰创意设计展第二场')):
            self.assertNotEqual(compare(dated, other)[0], 'same', other)
        for title in ('报名技术交流系列讲座', '报名年度优秀志愿者评选', '每周师生交流会报名',
                      '参加会议', '提交青瓷纹饰创意设计展资料', '学校开放日'):
            self.assertNotEqual(compare(dict(dated, title=title), dict(open_item, title=title))[0], 'same', title)
        self.assertNotEqual(compare(dict(dated, due=None), open_item)[0], 'same')

    def test_day_precision_can_verify_an_inline_clock_without_promoting_the_precision(self):
        from server import same_event
        when = '2031-12-31T16:05:00Z'
        precise = dict(title='第二章课后习题', course='实变函数', due=when)
        day = dict(title='Chapter2 Exercises (DDL ００：０５)', course='实变函数',
                   due=dict(date='2032-01-01', precision='date'))
        cached = same_event.features(day)
        for other in (precise, dict(precise, due='2032-01-01T00:05:00+08:00')):
            self.assertEqual(same_event.compare(day, other)[0], 'same')
            self.assertEqual(same_event.compare(day, other), same_event.compare(other, day))
        for other in (dict(precise, due='2032-01-01T00:06:00+08:00'), dict(precise, due='2032-01-02'),
                      dict(precise, due=None), dict(precise, title='第三章课后习题')):
            self.assertNotEqual(same_event.compare_actions(cached, same_event.features(other), day, other)[0], 'same')
        self.assertEqual(cached, same_event.features(day))
        self.assertEqual(cached.clock, '')

    def test_wrapper_combinations_keep_each_different_object(self):
        from server.same_event import compare
        for topic, label in [('第四次实验', 'Lab4'), ('第四章练习', 'Chapter 4 Exercises'),
                             ('第4次测验', 'Quiz #4'), ('第4次作业', 'hw04'), ('Design Sprint4', 'design sprint 4')]:
            old = dict(title=topic, course='信息工程', due='2031-02-23T14:00:00Z')
            for wrapper in ('温馨提示：{}明晚截止', '转发：{}提交说明', '通知：{}', 'Re: {}（只剩一天）',
                            '{} DDL 22:00', '{}的提交截止日期是明天'):
                event = dict(old, title=wrapper.format(label), due='2031-02-23')
                self.assertEqual(compare(old, event)[0], 'same', event)
                for extra in ('图样', '结构说明书', '第三题', '修改稿', '附件', '英文版', '互评表'):
                    changed = dict(event, title=wrapper.format(label + extra))
                    self.assertNotEqual(compare(old, changed)[0], 'same', changed)

    def test_form_audit_catches_a_broken_decoder_without_exposing_subjects(self):
        from unittest.mock import patch
        from server import same_event
        left = dict(title='第四次实验', course='图像处理', due='2030-03-02T02:30:00Z')
        right = dict(title='Lab 4', course=None, due='2030-03-02')
        case = dict(id='pair', left=left, right=right, expected='same')
        report = evaluation.score([case], details=True)
        self.assertEqual(len(report['rule_sha256']), 64)
        signals = report['details'][0]['signals']
        self.assertEqual((signals['course'], signals['day'], signals['minute'], signals['numbers']),
                         ('one_missing', 'equal', 'one_missing', 'equal'))
        self.assertTrue(signals['exact_title'])
        for value in ('第四次实验', 'Lab 4', '图像处理', '2030-03-02'):
            self.assertNotIn(value, json.dumps(report, ensure_ascii=False))
        original = same_event.when
        with patch.object(same_event, 'when', side_effect=lambda d: ('', '') if isinstance(d, dict) else original(d)):
            self.assertEqual(evaluation.check_forms([case]), dict(variants=12, mismatched_ids=['pair']))

    def test_mixed_formats_keep_correct_actions_and_do_not_hide_counterexamples(self):
        rows = [r for r in evaluation.parse(evaluation.DEFAULT.read_text(encoding='utf-8'))
                if r['id'].startswith('s4-')]
        report = evaluation.score(rows)
        self.assertGreaterEqual(min(report['positives'], report['negatives']), 40)
        self.assertGreaterEqual(report['auto_matched_rate'], .80)
        self.assertEqual(report['false_merges'], 0)
        self.assertEqual(report['missed'], 0)

    def test_only_one_side_supplies_a_topic_for_an_identified_action(self):
        from server.same_event import compare
        base = dict(source='teaching_web', course='操作系统', due='2033-08-21')
        for short, long in [
            ('第三次实验', 'Lab 3: Memory Mapping'),
            ('温馨提示：实验三明晚截止', 'Fwd: LAB03 — 进程调度'),
            ('Fw: Quiz #8', '设备中断 第八次测验'),
            ('HW 11', '请大家提交第十一次作业：数据一致性'),
            ('第十次实验', 'Fwd: Lab 10 - Thread Scheduling 提交说明'),
            ('实验二', 'Lab 2：内存分页，明天中午前交'),
            ('练习五', 'Problem Set 5 (Deadlock Detection)'),
        ]:
            a = dict(base, title=short)
            b = dict(base, title=long, source='email', course='OS', due='2033-08-20T16:40:00Z')
            self.assertEqual(compare(a, b), ('same', 'numbered_topic'), long)
            self.assertEqual(compare(b, a), compare(a, b))

    def test_topic_identity_does_not_replace_independent_work_or_a_conflict(self):
        from server.same_event import compare
        a = dict(title='第三次实验', course='操作系统', due='2033-08-21T12:00:00Z', source='email')
        b = dict(a, title='Lab 3: Virtual Memory', course='OS', source='manual')
        for key, value in [('course', None), ('course', '数据库'), ('course', 'OSX'),
                           ('due', None), ('due', '2033-08-22'), ('due', '2033-08-21T12:01:00Z'),
                           ('role', 'registration'), ('role', 'event_start'), ('content_type', 'notice'),
                           ('notice_type', 'cancel')]:
            self.assertNotEqual(compare(a, dict(b, **{key: value}))[0], 'same', key)
        for x, y in [('OS 1班', 'OS 2班'), ('2033春 OS', '2033秋 OS'), ('2032秋 OS', '2033秋 OS')]:
            self.assertEqual(compare(dict(a, course=x), dict(b, course=y))[0], 'different')
        for title in ('实验三 第2次', '实验三第二次提交', '实验三第3题', 'Lab 3B', 'Lab 3 Part II',
                      'Lab 3 (Section B)', '实验三 线上场', '实验三晚场', 'Lab 3 Group A',
                      '实验三预习', '实验三代码', '实验三 配套数据文件', '实验三 调度接线图', 'Lab 3 report',
                      'Lab3 slides', 'Lab 3 peer feedback', 'Lab3 Answer Sheet', 'Lab3 Final Version',
                      'Lab 3 initial draft', 'Lab 3 source files', '实验三附件', '实验三的原理说明',
                      '实验三说明书', '实验三成绩', '实验三 互评表', '实验三 个人提交', '实验三 小组提交',
                      '实验三 请另交截图', '实验三 英文版', '实验三 补充要求', '实验三取消',
                      '实验三下半部分', 'Lab3 second attempt', '第4次实验 内存分页', 'Homework3 进程调度'):
            other = dict(b, title=title)
            self.assertNotEqual(compare(a, other)[0], 'same', title)
            self.assertEqual(compare(a, other), compare(other, a))
        self.assertNotEqual(compare(dict(a, title='实验三 文件调度'), b)[0], 'same')
        self.assertNotEqual(compare(dict(a, title='第三周'), dict(b, title='第三周 存储管理'))[0], 'same')
        self.assertNotEqual(compare(dict(a, source='teaching_web', native_id='r1'),
                                    dict(b, source='teaching_web', native_id='r2'))[0], 'same')

    def test_shared_handout_never_glues_two_numbered_topics_or_attempts(self):
        from server.same_event import compare
        base = dict(title='第四次实验', course='操作系统', due='2035-12-01', attachment_sha256='e'*64)
        a = dict(base, title='Lab 4: Resource Allocation')
        b = dict(base, title='Lab 4: Memory Protection')
        self.assertEqual(compare(base, a), ('same', 'numbered_topic'))
        self.assertEqual(compare(base, b), ('same', 'numbered_topic'))
        self.assertEqual(compare(a, b)[0], 'review')
        for title in ('实验四第二次', '实验四答题卡', 'Lab4 report', 'Lab 4 source files'):
            self.assertNotEqual(compare(base, dict(base, title=title))[0], 'same', title)

    def test_confirmed_inline_date_without_courses_requires_review(self):
        from server import event_advice, same_event
        base = dict(title='归还借用的探测仪', course=None, due='2031-08-17', source='wechat')
        for title in ('归还借用的探测仪 8月17日前交', '温馨提示：归还借用的探测仪（８ 月 １７ 日前提交）',
                      '请于八月十七日之前归还借用的探测仪', '归还借用的探测仪，截止日：2031-08-17',
                      '归还借用的探测仪（截止时间为8月17日 00:15）', 'Fwd: 归还借用的探测仪 8/17 截止'):
            other = dict(base, title=title, course='', due='2031-08-16T16:15:00Z', source='email')
            result = same_event.compare(base, other)
            self.assertEqual(result, ('review', 'dated_reminder'), title)
            self.assertEqual(same_event.compare(other, base), result)
            self.assertFalse(event_advice.eligible(result))
        for title in ('归还借用的探测仪 8月18日前交', '归还借用的探测仪 2030年8月17日前交',
                      '归还借用的探测仪 8月17日和8月18日截止', '8月17日归还借用的探测仪',
                      '归还借用的探测仪附件 8月17日截止', '归还借用的探测仪 8月17日 09:00前提交'):
            other = dict(base, title=title, course='', due='2031-08-16T16:15:00Z')
            result = same_event.compare(base, other)
            self.assertNotEqual(result[0], 'same', title)
            self.assertNotEqual(result[1], 'dated_reminder', title)

    def test_dated_reminders_do_not_invent_a_date_or_turn_a_day_into_a_number(self):
        from server import same_event
        old = dict(title='采样授权书', due=dict(date='2034-12-03', precision='date'))
        new = dict(title='采样授权书，12月3日前交')
        self.assertEqual(same_event.compare(old, new), ('review', 'dated_reminder'))
        self.assertNotEqual(same_event.compare(dict(old, due=None), new)[1], 'dated_reminder')
        self.assertEqual(same_event.features(new).day, '')
        a = dict(title='实验六', course='遥感实习', due='2034-12-03')
        b = dict(a, title='Lab 6: Cloud Masking 12月3日前提交')
        self.assertEqual(same_event.compare(a, b), ('same', 'numbered_topic'))
        self.assertNotEqual(same_event.compare(a, dict(b, title='Lab 6: Cloud Masking 12月2日前提交'))[0], 'same')

    def test_inline_clock_with_only_the_day_verified_still_surfaces_review(self):
        from server import same_event
        old = dict(title='返还桌牌', due='2038-06-07', course=None)
        for suffix in ('6月7日17:00前交', '6月7日上午八点前交', '6月7日下午三点半截止'):
            new = dict(old, title=old['title'] + suffix, course='')
            self.assertEqual(same_event.compare(old, new), ('review', 'dated_reminder'))
            self.assertEqual(same_event.compare(old, new), same_event.compare(new, old))
            self.assertEqual(same_event.features(new).clock, '')
            self.assertNotEqual(same_event.compare(dict(old, course='会务实习'),
                                                    dict(new, course='会务实习'))[0], 'same')
        a = dict(old, title='实验六', course='会务实习', due='2038-06-07T17:00:00+08:00')
        b = dict(old, title='实验六 接待流程 6月7日17:00前交', course='会务实习')
        self.assertEqual(same_event.compare(a, b)[0], 'same')
        self.assertEqual(same_event.compare(dict(a, due='2038-06-07T17:01:00+08:00'), b),
                         ('review', 'time_conflict'))
