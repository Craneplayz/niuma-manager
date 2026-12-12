import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import mail_eval
import mail_profile
from test_mail_import import model_result


def item(title, kind="admin", valid=None, expired=False):
    return dict(title=title, type=kind, due=None, valid_until=valid, expired=expired)


def sample(n, expected, reason="has_items"):
    return dict(id=str(n), sender_name="私有显示名", sender_address="reader@testing.invalid", subject="样本文书",
                received_at="2027-03-01T14:00:00+08:00", body="请查看个人事项。",
                headers=dict(auto_submitted=None, precedence=None, list_unsubscribe=False, to_count=1),
                expected=dict(reason=reason, items=expected))


def dataset(mails, source="synthetic"):
    return dict(format="mail-label/0.1", name="scoring", source=source,
                reference_time="2027-03-02T12:00:00+08:00", profile=mail_profile.empty(), mails=mails)


class DatasetTests(unittest.TestCase):
    def test_R96_every_labelled_sensitive_development_mail_stops_before_model_admission(self):
        data = json.loads((Path(__file__).parent / "mail_eval_data/dev-v1.json").read_text())
        data["mails"] = [m for m in data["mails"] if m["expected"]["reason"] == "sensitive"]
        self.assertGreaterEqual(len(data["mails"]), 20)
        with patch.object(mail_eval.recognition, "recognize") as model:
            result = mail_eval.evaluate(data)
        model.assert_not_called()
        self.assertEqual(result["by_reason"]["sensitive"], len(data["mails"]))
        self.assertEqual((result["model_calls"], result["sensitive_to_ai"], result["by_reason"]["failed"]), (0, 0, 0))

    def test_R81_one_pair_and_greedy_threshold_with_both_indexes_used_once(self):
        left = [item("无关")]
        self.assertEqual(mail_eval.pairs(left, [item("different")]), [(0, 0)])
        left = [item("ＡＢＣＤ"), item("abcde"), item("未配对")]
        right = [item("abcd e"), item("AＢ，C"), item("another")]
        self.assertEqual(mail_eval.pairs(left, right), [(1, 0), (0, 1)])
        self.assertEqual(mail_eval.pairs([item("abc"), item("zz")], [item("abde")]), [(0, 0)])  # Dice = 0.4
        self.assertEqual(mail_eval.pairs([item("abc"), item("zz")], [item("abdef")]), [])

    def test_R64_R82_per_mail_and_per_item_denominators_and_null_expiry_with_source_time(self):
        stamp = "2027-03-08T15:59:00Z"
        mails = [sample(1, [item("abcd"), item("fghi")]), sample(2, [item("jklm", valid=stamp)]),
                 sample(3, [], "no_items"), sample(4, [], "no_items")]
        outputs = [[item("abcd")], [item("jklm", "personal")], [item("多一个")], []]
        def predict(mail, profile, now, admitted):
            found = outputs[int(mail["id"])-1]
            return ("has_items" if found else "no_items"), [dict(i, needs_review=i["title"]=="abcd") for i in found]
        with patch.object(mail_eval, "predict", side_effect=predict):
            summary = mail_eval.evaluate(dataset(mails))
        self.assertEqual([summary[key] for key in ("missed_rate", "false_add_rate", "type_accuracy",
                          "expiration_error_rate", "needs_review_rate", "excess_split_rate")],
                         [1/2, 1/3, 1/2, 1/2, 1/3, 1/4])
        self.assertNotIn("details", summary)
        empty = mail_eval.evaluate(dataset([]))
        for key in ("missed_rate","false_add_rate","type_accuracy","expiration_error_rate","needs_review_rate","excess_split_rate"):
            self.assertIsNone(empty[key])
        self.assertEqual(empty["sensitive_to_ai"], 0)

    def test_R81_R82_only_unmatched_expired_predictions_leave_false_add_and_split_counts(self):
        matched, expired, visible = item("alpha", expired=True), item("bravo", expired=True), item("charlie")
        mails = [sample(0, [item("alpha")]), sample(1, []), sample(2, [])]
        outputs = [[matched, expired], [expired, visible], [expired]]
        def predict(mail, *_):
            return "has_items", [dict(p, needs_review=True) for p in outputs[int(mail["id"])]]
        with patch.object(mail_eval, "predict", side_effect=predict):
            result = mail_eval.evaluate(dataset(mails))
            invisible = mail_eval.evaluate(dataset(mails[2:]))
        self.assertEqual((result["predicted_items"], result["paired_items"], result["false_add_rate"]), (5, 1, 1/2))
        self.assertEqual((result["excess_split_rate"], result["expiration_error_rate"], result["needs_review_rate"]), (1/3, 1, 1))
        self.assertIsNone(invisible["false_add_rate"])
        self.assertEqual(invisible["excess_split_rate"], 0)

    def test_R102_missing_time_uses_evidence_for_the_matched_item(self):
        stamp = "2027-03-08T15:59:00Z"
        expected = dict(item("label", valid=stamp), time_evidence=["3月8日"])
        mails = [sample(n, [expected]) for n in range(5)] + [sample(5, [item("undated")])]
        outputs = [(None, None, "请在3月8日前交回。"), (None, stamp, "活动时间为3月8日。"),
                   (stamp, None, "限3月8日。"), (None, None, "上次截止是2月8日。"),
                   None, (None, None, "上次截止是3月8日。")]
        def predict(mail, *_):
            output = outputs[int(mail["id"])]
            if output is None:
                return "no_items", []
            due, valid, quote = output
            return "has_items", [dict(item("prediction", valid=valid), due=due, evidence=[quote], needs_review=False)]
        with patch.object(mail_eval, "predict", side_effect=predict):
            summary = mail_eval.evaluate(dataset(mails))
        self.assertEqual(summary["explicit_time"], dict(paired=4, both_empty=2, rate=1/2,
                         cited=3, cited_both_empty=1, cited_rate=1/3))
        self.assertNotIn("交回", json.dumps(summary, ensure_ascii=False))
        self.assertIsNone(mail_eval.evaluate(dataset([]))["explicit_time"]["cited_rate"])

    def test_R70_R80_R82_R83_real_filters_synthetic_inputs_reference_time_and_no_storage(self):
        import sqlite3
        import mail_connection
        mails = [sample(i, []) for i in range(5)]
        mails[0]["body"] = "过期练习"
        mails[0]["expected"] = dict(reason="has_items", items=[item("任意标题", "course_work", "2020-01-02T15:59:00Z", False)])
        mails[1].update(subject="一次性密码", expected=dict(reason="sensitive", items=[]))
        mails[2].update(body="OTP: AB984B", expected=dict(reason="sensitive", items=[]))
        mails[3]["headers"]["auto_submitted"] = "auto-replied"
        mails[4]["labelled"] = False
        del mails[4]["expected"]
        data = dataset(mails)
        data["reference_time"] = "2020-01-03T23:59:00+08:00"  # Exactly at the deadline grace boundary.
        data["profile"]["notes"] = "偏好只用来提供识别规则"
        data["profile"]["types"] = {"survey": True}
        with patch.object(sqlite3, "connect", side_effect=AssertionError), patch.object(mail_connection, "session", side_effect=AssertionError), \
             patch.object(mail_eval.recognition, "recognize", side_effect=model_result) as model:
            result = mail_eval.evaluate(data, details=True)
        record = model.call_args.args[0]["records"][0]
        self.assertEqual(model.call_count, 1)
        self.assertEqual(record["mail_profile"]["notes"], data["profile"]["notes"])
        self.assertTrue(record["mail_profile"]["types"]["talk"])
        self.assertTrue(record["mail_profile"]["types"]["survey"])
        self.assertEqual((result["mails"],result["model_calls"],result["sensitive_to_ai"],result["expiration_error_rate"]), (4,1,0,0))
        self.assertEqual(result["by_reason"]["sensitive"], 2)
        self.assertEqual(result["details"][0]["pairs"], [(0,0)])
        self.assertFalse(result["details"][0]["predicted"][0]["expired"])

    def test_R97_failure_summary_counts_only_public_classes_on_real_input(self):
        mails = [sample(n, []) for n in range(3)]
        data = dataset(mails, source="real")
        private = "private-sender-or-model-text"
        failure = dict(status="failed", errors=[dict(message=private, failure={"reason":"draft_schema"},
                       diagnostic=dict(schema_path="properties", instance_path="tasks/0/times/1", rule="type"))])
        unknown = dict(status="failed", errors=[dict(failure={"reason":private})])
        with patch.object(mail_eval.recognition, "recognize", side_effect=[failure, unknown, RuntimeError(private)]), \
             patch.object(mail_eval.recognition, "validate_result", side_effect=lambda _, response: response):
            result = mail_eval.evaluate(data, failure_summary=True)
        self.assertEqual(result["by_reason"]["failed"], 3)
        self.assertEqual(result["failure_summary"], {"draft_schema/times/type":1, "unclassified":2})
        self.assertNotIn(private, json.dumps(result))
        self.assertNotIn("details", result)

    def test_R83_no_content_on_error_and_real_details_refused_before_model(self):
        data = dataset([sample(1, [])], source="real")
        def cli(*flags):
            stream = io.StringIO()
            with redirect_stdout(stream), redirect_stderr(stream):
                status = mail_eval.main(["--dataset", str(path), *flags])
            return status, stream.getvalue()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "set.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            with patch.object(mail_eval.recognition, "recognize", side_effect=RuntimeError("私密异常内容")) as model:
                status, out = cli("--details")
                self.assertGreater(status, 0)
                model.assert_not_called()
                status, out = cli()
                self.assertEqual((status, json.loads(out)["by_reason"]["failed"]), (1, 1))
                for secret in ("私密异常内容", data["mails"][0]["body"], data["mails"][0]["subject"], "testing.invalid"):
                    self.assertNotIn(secret, out)
            with patch.object(mail_eval, "predict") as model:
                with self.assertRaises(ValueError):
                    mail_eval.evaluate(data, details=True)
                model.assert_not_called()

    def test_R80_R84_development_set_is_synthetic_complete_and_uses_all_configurable_types(self):
        from contracts.mail_import import TYPES
        data = json.loads((Path(__file__).parent / "mail_eval_data/dev-v1.json").read_text())
        self.assertEqual((data["source"], data["format"]), ("synthetic", "mail-label/0.1"))
        self.assertGreaterEqual(len(set(m["id"] for m in data["mails"])), 40)
        items = [i for m in data["mails"] for i in m["expected"]["items"]]
        for mail in data["mails"]:
            for item in mail["expected"]["items"]:
                if item["due"] is not None or item["valid_until"] is not None:
                    self.assertTrue(item["time_evidence"])
                    for fragment in item["time_evidence"]:
                        self.assertTrue(fragment and (fragment in mail["body"] or fragment in mail["subject"]))
        self.assertTrue(all(i["type"] in TYPES and i["type"] != "blocked" for i in items))
        self.assertEqual(set(data["profile"]["types"]), set(mail_profile.empty()["types"]))
        self.assertTrue(any(len(m["expected"]["items"]) > 1 for m in data["mails"]))
        self.assertTrue(any(i["expired"] and not i["due"] for i in items))
