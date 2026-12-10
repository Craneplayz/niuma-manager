import io
import json
import os
import time
from contextlib import redirect_stdout
from unittest.mock import patch

import app
import mail_eval
import mail_trial
from test_mail_import import MailCase, model_result


class EvaluationTests(MailCase):
    def decide(self, aid, user, selected, missed=()):
        mail_trial.run(self.path, aid, app.ApiError)
        path = f"/mail/accounts/{aid}/trial"
        result = self.api(path, user=user)[1]
        items = [i["item_id"] for i in result["items"] if i["title"] in selected]
        mails = [m["mail_id"] for m in result["unextracted"] if m["subject"] in missed]
        self.assertEqual((len(items),len(mails)), (len(selected),len(missed)), result)
        self.assertEqual(self.api(path+"/decision", dict(add_item_ids=items, missed_mail_ids=mails), user=user)[0], 200)

    def cli(self, *args, status=0):
        output = io.StringIO()
        with patch.dict(os.environ, NIUMA_DB=str(self.path)), redirect_stdout(output):
            self.assertEqual(mail_eval.main(list(args)), status)
        return json.loads(output.getvalue()), output.getvalue()

    def test_R44_A1_A2_A3_A4_readonly_replay_current_rules_feedback_owner_and_no_content(self):
        now = time.time()
        for n, text, subject, sender in (
                (99, "研究报告。私有取证正文", "报告", "主讲 <A@dept.edu.cn>"),
                (98, "课程作业", "练习", "B@dept.edu.cn"),
                (97, "被过滤的作业", "漏项", "C@github.com"),
                (96, "过期任务", "旧通知", "D@dept.edu.cn"),
                (95, "秘密 887734", "OTP", "hidden@dept.edu.cn"),
                (94, "code: 123456", "普通主题", "hidden2@dept.edu.cn")):
            self.box.put(n, now, text, subject=subject, sender=sender)
        aid = self.bind()
        self.decide(aid, "a", ["研究报告"], ["漏项"])
        self.box.messages.clear()
        self.box.put(99, now, "属于第二个账号")
        other = self.bind("b")
        self.decide(other, "b", ["属于第二个账号"])
        def noisy(req, error, **kw):
            print("模拟供应商意外输出原文", req["records"][0]["text"])
            return model_result(req, error, **kw)
        self.model.side_effect = noisy
        with app.connection() as db:
            before = list(db.iterdump())
        self.model.reset_mock()
        report, output = self.cli("--user", "a")
        with app.connection() as db:
            self.assertEqual(list(db.iterdump()), before)
        self.assertEqual((report["labelled_trials"], report["mails"]), (1,6))
        self.assertEqual((report["positive_mails"], report["missed_mails"], report["missed_rate"]), (2,1,.5))
        self.assertEqual((report["proposed_items"], report["unselected_items"], report["false_add_rate"]), (2,1,.5))
        self.assertEqual((report["sensitive_to_ai"], report["by_reason"]["sensitive"]), (0,2))
        self.assertEqual((report["by_reason"]["category_ignored"], report["by_reason"]["expired"]), (1,1))
        self.assertEqual((report["model_calls"], report["simulated_creates"], report["duplicate_rate"]), (3,2,0))
        self.assertEqual(report["feedback"], {"added":1,"kept":0,"deleted":0,"edited":0})
        self.assertIn("按正例邮件计", report["A1_definition"])
        self.assertIn("Dice ≥ 0.6", report["A1_definition"])
        self.assertIn("都无截止日期", report["A1_definition"])
        self.assertEqual(self.model.call_count, 3)
        calls = str(self.model.call_args_list)
        for hidden in ("123456", "887734", "属于第二个账号"):
            self.assertNotIn(hidden, calls)
        for hidden in ("私有取证正文", "研究报告", "模拟供应商", "主讲", "dept.edu.cn", "123456", "887734", aid):
            self.assertNotIn(hidden, output)
        self.assertEqual(self.cli()[0]["labelled_trials"], 2)
        empty = self.cli("--user", "nonexistent")[0]
        self.assertEqual((empty["mails"], empty["model_calls"], empty["missed_rate"], empty["duplicate_rate"]), (0,0,None,None))
        self.assertEqual(self.api(f"/mail/accounts/{aid}/categories", {"categories":{"code_platform":"recognize"}}, "PUT")[0], 200)
        changed = self.cli("--user", "a")[0]
        self.assertEqual((changed["missed_rate"], changed["model_calls"]), (0,4))

    def test_R29_R44_A1_matches_each_selected_item_by_title_and_date_without_thread_shortcut(self):
        due = {"date":"2032-12-11","precision":"date"}
        labels = [dict(title="ＡＢＣＤ",due=due), dict(title="abcde",due=due)]
        self.assertEqual(mail_eval.matched_count(labels, [dict(title="a B，C D",due=due)]), 1)
        self.assertEqual(mail_eval.matched_count(labels, [dict(title="a B，C D",due=due), dict(title="abcde",due=due)]), 2)
        self.assertEqual(mail_eval.matched_count(labels, [dict(title="abcd",due=None)]), 0)
        now = time.time()
        self.box.put(99, now, "abcdefghij")
        self.box.put(98, now, "同线程不同标题", **{"References":"<m99@example.test>"})
        aid = self.bind()
        self.decide(aid, "a", ["abcdefghij"])
        def inconsistent(req, error, **kw):
            result = model_result(req, error, **kw)
            card = result["tasks"][0]
            if card["title"] == "abcdefghij":
                card["deadline"].update(value="2032-12-11", precision="date", kind="deadline", status="explicit", raw=card["title"])
                card["evidence"][0]["supports"].append("deadline")
            else:
                card["title"] = "abcdefghij"
            return result
        self.model.side_effect = inconsistent
        report = self.cli("--user", "a")[0]
        self.assertEqual((report["positive_mails"], report["missed_mails"]), (1,1))

    def test_R29_R44_A4_skipped_reminders_and_actual_duplicate_creates_are_separate(self):
        now = time.time()
        self.box.put(99, now, "abcdefghij")
        self.box.put(98, now, "另一封非同线程")
        self.box.put(97, now, "原线程提醒", **{"References":"<m99@example.test>"})
        self.box.put(96, now, "第二次提醒", **{"References":"<m97@example.test>"})
        aid = self.bind()
        self.decide(aid, "a", ["abcdefghij"])
        def variants(req, error, **kw):
            result = model_result(req, error, **kw)
            card = result["tasks"][0]
            title = {"abcdefghij":"abcdefg", "另一封非同线程":"defghij"}.get(card["title"])
            if title:
                card["title"] = title
            return result
        self.model.side_effect = variants
        report = self.cli("--user","a")[0]
        self.assertEqual((report["duplicates_skipped"], report["simulated_creates"], report["duplicate_creates"]), (2,2,1))
        self.assertEqual((report["missed_rate"], report["duplicate_rate"]), (0,.5))
        self.assertEqual(len(self.tasks()), 1)

    def test_R44_model_failure_returns_aggregate_and_nonzero_without_exposing_exception(self):
        self.box.put(99, time.time(), "要评测的合成事项")
        aid = self.bind()
        self.decide(aid, "a", ["要评测的合成事项"])
        self.model.side_effect = RuntimeError("private upstream message")
        report, output = self.cli("--user","a",status=1)
        self.assertEqual((report["by_reason"]["failed"], report["missed_rate"]), (1,1))
        self.assertNotIn("private upstream message", output)

    def test_R44_skipped_trials_are_not_labels(self):
        now = time.time()
        self.box.put(99, now, "课程作业", subject="练习", sender="B@dept.edu.cn")
        aid = self.bind()
        mail_trial.run(self.path, aid, app.ApiError)
        path = f"/mail/accounts/{aid}/trial/decision"
        self.assertEqual(self.api(path, dict(add_item_ids=[], missed_mail_ids=[], skipped=True))[0], 200)
        report, _ = self.cli("--user", "a")
        self.assertEqual((report["labelled_trials"], report["skipped_trials"], report["mails"]), (0, 1, 0))
        self.assertIsNone(report["false_add_rate"])
