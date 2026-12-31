import json
import os
import sqlite3
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import app
import mail_store
import mail_imap
import mail_sync
import mail_tasks
import mail_trial
import push_schedule
import recognition
from server.model_queue import ModelQueue
from test_mail_import import MailCase, model_failure, model_result
from ddl_text.config import Settings
from ddl_text.extraction import ExtractionAdapter, OfflineDraftClient
from ddl_text.pipeline import process_request


REAL_LAUNCH = mail_sync.launch
REAL_RECOGNIZE = recognition.recognize


class TrialTests(MailCase):
    def run_trial(self, aid):
        mail_trial.run(self.path, aid, app.ApiError)
        code, result = self.api(f"/mail/accounts/{aid}/trial")
        self.assertEqual((code, result["state"]), (200, "ready"), result)
        return result

    def test_raw_sender_bytes_do_not_hide_the_rest_of_the_trial(self):
        now = time.time()
        self.box.messages[99] = now, b"From: " + "校团委".encode() + b" <a@example.org>\r\n\r\n", "无事项"
        self.box.messages[98] = now, b"From: Lab\xff <b@example.org>\r\n\r\n", "交实验报告"
        self.box.put(97, now, "登记选课", sender="教学办 <c@example.org>")
        trial = self.run_trial(self.bind())
        self.assertEqual(trial["unextracted"][0]["sender_name"], "校团委")
        self.assertCountEqual([i["mail"]["sender_name"] for i in trial["items"]], ["Lab\ufffd", "教学办"])
        with app.connection() as db:
            saved = [json.loads(row["header"])["sender_name"]
                     for row in db.execute("SELECT header FROM mail_trial_messages")]
            self.assertCountEqual(saved, ["校团委", "Lab\ufffd", "教学办"])

    def test_damaged_saved_sender_does_not_hide_other_trial_items(self):
        now = time.time()
        self.box.put(99, now, "无事项")
        self.box.put(98, now, "交报告", sender="教学办 <office@example.org>")
        aid = self.bind()
        original = self.run_trial(aid)
        escaped = "实验室".encode().decode("ascii", "surrogateescape")
        with app.connection() as db:
            header = json.loads(db.execute("SELECT header FROM mail_trial_messages WHERE uid=99").fetchone()[0])
        for value, expected in [(None, ""), (123, ""), ("\ud83d", "\ufffd"),
                                (escaped + "\udfff📚", "实验室\ufffd📚")]:
            with self.subTest(value=value):
                with app.connection() as db:
                    db.execute("UPDATE mail_trial_messages SET header=? WHERE uid=99",
                               (json.dumps(dict(header, sender_name=value)),))
                code, trial = self.api(f"/mail/accounts/{aid}/trial")
                self.assertEqual(code, 200)
                self.assertEqual(trial["unextracted"][0]["sender_name"], expected)
                self.assertEqual(trial["items"], original["items"])

    def test_saved_trial_sender_is_recovered_before_preview_rerun_and_confirmation(self):
        self.box.put(99, time.time())
        aid = self.bind()
        self.run_trial(aid)
        # Older snapshots kept the email parser's surrogate-escaped bytes in JSON.
        with app.connection() as db:
            header = json.loads(db.execute("SELECT header FROM mail_trial_messages").fetchone()[0])
            header["sender_name"] = "实验室".encode().decode("ascii", "surrogateescape")
            db.execute("UPDATE mail_trial_messages SET header=?", (json.dumps(header),))
        url = f"/mail/accounts/{aid}/trial"
        code, trial = self.api(url)
        self.assertEqual(code, 200)
        self.assertEqual(trial["items"][0]["mail"]["sender_name"], "实验室")
        self.assertEqual(self.api(url + "/rerun", {})[0], 202)
        second = self.run_trial(aid)
        context = self.model.call_args.args[0]["records"][0]["context"][0]["text"]
        self.assertIn("实验室", context)
        choice = dict(run=second["run"], add_item_ids=[second["items"][0]["item_id"]], missed_mail_ids=[])
        self.assertEqual(self.api(url + "/decision", choice)[0], 200)
        self.assertEqual(self.api("/workspace")[1]["tasks"]["value"][0]["mailOrigin"]["senderName"], "实验室")

    def test_R102_confirm_missed_and_scheduled_tasks_expose_event_time_without_a_deadline_reminder(self):
        samples = [
            ("丝弦赏析将于2038年6月4日15:45—16:30在东厅举行。", "丝弦赏析", "talk",
             [("event_start", "2038-06-04T15:45"), ("event_end", "2038-06-04T16:30")]),
            ("器材室招新说明会在2038年6月6日00:15开始。", "器材室招新说明会", "recruit", [("event_start", "2038-06-06T00:15")]),
            ("约你2038年6月8日09:10一起核对抄本。", "核对抄本", "personal", [("event_start", "2038-06-08T09:10")]),
            ("请在2038年6月9日18:20前归还借用单。", "归还借用单", "admin", [("deadline", "2038-06-09T18:20")]),
            ("你的试音结果已经通过。", "试音通过", "result", []),
        ]
        def model(request, error, *, on_admitted, **options):
            on_admitted()
            record, = request["records"]
            body, title, category, times = next(row for row in samples if row[0] == record["text"])
            ref = dict(input_id=record["input_id"], quote=body)
            draft = dict(title=title, description="", type=category, course=None, prerequisites=[], notice_type="create",
                         target=None, evidence=[ref], review="none", notes_match=False, no_time_reason=None,
                         times=[dict(ref, kind=kind, normalized=dict(value=value+":00+08:00", precision="datetime",
                                    derivation="absolute", anchor=None, basis=body)) for kind, value in times])
            client = OfflineDraftClient([dict(record=record, response=dict(tasks=[draft], excluded_types=[]))])
            return process_request(request, ExtractionAdapter(client), Settings(max_retries=0))

        self.model.side_effect = model
        now = time.time()
        for uid, (body, *_) in enumerate(samples[:2], 98):
            self.box.put(uid, now, body)
        aid = self.bind()
        trial = self.run_trial(aid)
        item, = trial["items"]
        missed, = trial["unextracted"]
        self.assertEqual((item["due"], item["valid_until"]), (None, "2038-06-04T08:30:00Z"))
        self.assertEqual(missed["type"], "recruit")
        selection = dict(add_item_ids=[item["item_id"]], missed_mail_ids=[missed["mail_id"]])
        self.assertEqual(self.api(f"/mail/accounts/{aid}/trial/decision", selection)[0], 200)
        mail_trial.force_missed(self.path, aid, app.ApiError)
        for uid, (body, *_) in enumerate(samples[2:], 100):
            self.box.put(uid, now, body)
        self.check(aid)

        tasks = {task["title"]: task for task in self.api("/workspace")[1]["tasks"]["value"]}
        self.assertEqual(set(tasks), {title for _, title, _, _ in samples})
        for title, day, clock in (("丝弦赏析", "2038-06-04", "16:30"), ("器材室招新说明会", "2038-06-06", "00:15"),
                                  ("核对抄本", "2038-06-08", "09:10")):
            self.assertIsNone(tasks[title]["due"])
            self.assertEqual(tasks[title]["eventAt"], dict(date=day, time=clock, precision="datetime"))
            self.assertEqual(push_schedule.windows(tasks[title], push_schedule.DEFAULT_SCHEDULE), [])
        self.assertEqual(tasks["归还借用单"]["due"], dict(date="2038-06-09", time="18:20", precision="datetime"))
        self.assertTrue(push_schedule.windows(tasks["归还借用单"], push_schedule.DEFAULT_SCHEDULE))
        self.assertIsNone(tasks["试音通过"]["due"])
        for title in ("归还借用单", "试音通过"):
            self.assertNotIn("eventAt", tasks[title])

    def test_R99_one_failed_mail_keeps_twenty_items_visible_and_selectable(self):
        now = time.time()
        for uid in range(70, 100):
            body = chr(0x4e00 + uid) * 5 if uid < 90 else "无事项" if uid < 99 else "临时故障"
            self.box.put(uid, now, body, subject=f"来信 {uid}")
        def sometimes(request, error, **options):
            if request["records"][0]["text"] == "临时故障":
                return model_failure(request, "agent_unavailable", **options)
            return model_result(request, error, **options)
        self.model.side_effect = sometimes
        aid = self.bind(address="synthetic@stu.pku.edu.cn")
        url = f"/mail/accounts/{aid}/trial"
        result = self.run_trial(aid)
        self.assertEqual(result["progress"], {"done":30, "total":30})
        self.assertEqual((len(result["items"]), self.model.call_count), (20, 32))
        self.assertEqual(Counter(m["reason"] for m in result["unextracted"]), {"no_items":9, "failed":1})
        failed, = [m for m in result["unextracted"] if m["reason"] == "failed"]
        self.assertEqual(failed["subject"], "来信 99")
        self.assertNotIn("type", failed)
        with app.connection() as db:
            db.execute("UPDATE mail_trials SET state='failed'")  # Receipt saved by the preceding backend.
            db.execute("ALTER TABLE mail_trials DROP COLUMN snapshot_validity")
            db.execute("ALTER TABLE mail_trials DROP COLUMN snapshot_uid")
        app.initialize(recover=False)
        self.assertEqual(self.api(url)[1], result)
        choice = dict(add_item_ids=[i["item_id"] for i in result["items"]], missed_mail_ids=[])
        self.assertEqual(self.api(url + "/decision", choice)[0], 200)
        self.assertEqual(len(self.tasks()), 20)

    def test_R99_failed_threshold_counts_filtered_mail_and_reruns_share_the_daily_limit(self):
        for uid in range(95, 100):
            self.box.put(uid, time.time(), str(uid), subject="Verification code" if uid == 99 else "来信")
        aid = self.bind()
        url = f"/mail/accounts/{aid}/trial"
        failures = {"95", "96", "97", "98"}
        def model(request, error, **options):
            if request["records"][0]["text"] in failures:
                return model_failure(request, "agent_unavailable", retryable=False, **options)
            return model_result(request, error, **options)
        self.model.side_effect = model
        for run in range(1, 5):
            mail_trial.run(self.path, aid, app.ApiError)
            result = self.api(url)[1]
            self.assertEqual(self.model.call_count, 4 * run)  # Permanent failures are not retried immediately.
            self.assertEqual((result["summary"]["sensitive"], result["progress"]["done"]), (1, 5))
            self.assertEqual((result["state"], result["reruns_left"]), ("failed" if len(failures) == 4 else "ready", 4-run))
            self.assertEqual(len([m for m in result["unextracted"] if m["reason"] == "failed"]), len(failures))
            if run < 4:
                code, running = self.api(url + "/rerun", {})
                self.assertEqual((code, running["state"], running["run"], running["reruns_left"]), (202, "running", run+1, 3-run))
                self.assertEqual(self.api(url + "/rerun", {})[1]["error"]["code"], "trial_not_ready")
            failures = {"95", "96", "97"} if run == 1 else {"95", "96", "97", "98"}
        code, error = self.api(url + "/rerun", {})
        self.assertEqual((code, error["error"]["code"]), (429, "rerun_limited"))
        self.assertEqual(self.box.body_reads, [98,97,96,95])

    def test_R99_another_mail_uses_the_model_slot_during_backoff(self):
        self.box.put(99, time.time(), "校对图表")
        self.box.put(98, time.time(), "确认场地")
        waiting, other_done = threading.Event(), threading.Event()
        read = self.box.text
        def read_body(uid):
            if uid == 98:
                self.assertTrue(waiting.wait(3))
            return read(uid)
        calls = []
        def infer(request, adapter, settings, *, budget_seconds, diagnostic_event):
            text = request["records"][0]["text"]
            calls.append(text)
            self.assertTrue(0 < budget_seconds <= 60)
            if calls == ["校对图表"]:
                return model_failure(request, "agent_timeout", on_admitted=lambda: None)
            if text == "确认场地":
                other_done.set()
            return model_result(request, app.ApiError)
        queue = ModelQueue(limit=1)
        def backoff(delay):
            self.assertEqual((delay, queue.snapshot()["running"]), (.5, 0))
            waiting.set()
            self.assertTrue(other_done.wait(3))
        self.model.side_effect = REAL_RECOGNIZE
        options = dict(provider="qiniu", model="synthetic", endpoint="https://example.invalid", key="synthetic")
        with (patch.object(self.box, "text", side_effect=read_body),
              patch.object(recognition, "_ACTIVE", queue), patch.object(recognition, "live_options", return_value=options),
              patch.object(recognition, "process_request", side_effect=infer), patch.object(mail_sync, "time", wraps=time) as clock):
            clock.sleep.side_effect = backoff
            result = self.run_trial(self.bind())
        self.assertEqual(calls, ["校对图表", "确认场地", "校对图表"])
        self.assertEqual((result["summary"]["recognized"], len(result["items"]), result["unextracted"]), (2, 2, []))
        self.assertEqual(queue.snapshot()["running"], 0)

    def test_R99_failed_initial_read_recovers_only_the_original_uid_range(self):
        self.box.put(99, time.time(), "交排班表")
        aid = self.bind()
        url = f"/mail/accounts/{aid}/trial"
        with patch.object(mail_sync, "session", side_effect=mail_store.MailError("imap_unreachable")):
            mail_trial.run(self.path, aid, app.ApiError)
        self.assertEqual(self.api(url)[1]["state"], "failed")
        self.box.put(100, time.time(), "后来才收到的邮件")
        self.assertEqual(self.api(url + "/rerun", {})[0], 202)
        ready = self.run_trial(aid)
        self.assertEqual((ready["summary"]["scanned"], ready["reruns_left"], self.box.body_reads), (1, 2, [99]))
        self.assertEqual(ready["items"][0]["title"], "交排班表")

    def test_R99_interrupted_read_reuses_cached_mail_without_reading_a_reassigned_uid(self):
        for uid, body in [(97, "登记书单"), (98, "回复会议时间"), (99, "提交成果")]:
            self.box.put(uid, time.time(), body)
        aid = self.bind()
        url = f"/mail/accounts/{aid}/trial"
        read = self.box.text
        def interrupt(uid):
            if uid == 98:
                raise mail_store.MailError("imap_unreachable")
            return read(uid)
        with patch.object(self.box, "text", side_effect=interrupt):
            first = self.run_trial(aid)
        self.assertEqual(([i["title"] for i in first["items"]], len(first["unextracted"])), (["提交成果"], 2))
        self.assertEqual(self.api(url + "/rerun", {})[0], 202)
        self.box.validity += 1
        replay = self.run_trial(aid)
        self.assertEqual([i["title"] for i in replay["items"]], ["提交成果"])
        self.assertEqual(self.box.body_reads, [99])
        self.box.validity -= 1
        self.assertEqual(self.api(url + "/rerun", {})[0], 202)
        recovered = self.run_trial(aid)
        self.assertEqual((len(recovered["items"]), recovered["unextracted"], self.box.body_reads), (3, [], [99,98,97]))

    def test_R99_unreadable_original_stays_private_and_later_missed_can_recover(self):
        for uid, text in [(97, "填写轮值表"), (98, "Your access token has expired."), (99, "保存练习记录")]:
            self.box.put(uid, time.time(), text, subject=f"标题 {uid}")
        read = self.box.text
        def unreadable(uid):
            if uid != 97:
                raise mail_imap.InvalidMime()
            return read(uid)
        aid = self.bind()
        url = f"/mail/accounts/{aid}/trial"
        with patch.object(self.box, "text", side_effect=unreadable):
            result = self.run_trial(aid)
        rows = result["unextracted"]
        self.assertEqual([(m["reason"],m["subject"],m["sender_address"]) for m in rows], [("failed","","")] * 2)
        self.assertEqual((result["summary"]["filtered"], self.model.call_count), (0, 1))
        self.assertEqual(self.api(url + "/decision", dict(add_item_ids=[], missed_mail_ids=[m["mail_id"] for m in rows]))[0], 200)
        mail_trial.force_missed(self.path, aid, app.ApiError)
        self.assertEqual((self.api(url)[1]["summary"]["sensitive"], self.model.call_count), (1, 2))
        self.assertEqual([t["title"] for t in self.tasks()], ["保存练习记录"])

    def test_R98_trial_reports_the_actual_filter_and_refreshes_it_on_rerun(self):
        self.enable(patch.dict(os.environ, NIUMA_MAIL_IMPORT_PROVIDERS="qq"))
        now = time.time()
        for uid in range(70, 76):
            self.box.put(uid, now, "保密内容", subject="Your API key has expired")
        for uid in range(76, 91):
            self.box.put(uid, now, "仓库操作通知", sender="robot@github.com")
        for uid in range(91, 100):
            self.box.put(uid, now, "有两份独立的签收回执和一份意见调查。")

        def recognize(request, error, *, on_admitted, deadline):
            on_admitted()
            # Replay a model proposal through the normal compiler and result validation.
            response = dict(tasks=[], excluded_types=["survey", "receipt", "receipt"])
            client = OfflineDraftClient([dict(record=request["records"][0], response=response)])
            return process_request(request, ExtractionAdapter(client), Settings(max_retries=0))

        self.model.side_effect = recognize
        aid = self.bind(address="trial-fixture@qq.com")
        url = f"/mail/accounts/{aid}/trial"
        first = self.run_trial(aid)
        self.assertEqual(first["summary"], dict(scanned=30, filtered=15, sensitive=6, recognized=9, items=0, expired_items=0))
        self.assertEqual(self.model.call_count, 9)
        self.assertEqual(Counter((m["reason"], m["type"]) for m in first["unextracted"]),
                         {("category_ignored", "code_platform"):15, ("category_ignored", "receipt"):9})
        self.assertEqual(self.api(url)[1]["unextracted"], first["unextracted"])

        # Pre-R98 results have a durable header classification but no model classification.
        with app.connection() as db:
            db.execute("ALTER TABLE mail_trial_messages DROP COLUMN model_ignored_type")
        app.initialize()
        old = self.api(url)[1]["unextracted"]
        self.assertEqual(Counter(m.get("type") for m in old), {"code_platform":15, None:9})
        self.assertTrue(all(m["reason"] == "category_ignored" for m in old))
        self.assertEqual(self.api("/mail/profile", dict(types={"receipt":True}, consent_version="mail-2026-12b"), "PUT")[0], 200)
        self.assertEqual(self.api(url + "/rerun", {})[0], 202)
        after = self.run_trial(aid)
        self.assertEqual(Counter((m["reason"], m.get("type")) for m in after["unextracted"]),
                         {("category_ignored", "code_platform"):15, ("no_items", None):9})
        self.assertTrue(all("type" not in m for m in after["unextracted"] if m["reason"] == "no_items"))

    def test_R20_trial_keeps_programming_mail_and_filters_another_code_in_the_same_body(self):
        now = time.time()
        self.box.put(99, now, "Review your code before class.")
        self.box.put(98, now, "Review your code before class. Code: LEMON")
        self.box.put(97, now, "Upload your code by noon.", subject="Your verification code")
        trial = self.run_trial(self.bind())
        self.assertEqual(trial["summary"]["sensitive"], 2)
        self.assertEqual(self.box.body_reads, [99, 98])
        self.model.assert_called_once()
        self.assertEqual(self.model.call_args.args[0]["records"][0]["text"], "Review your code before class.")
        with app.connection() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT uid FROM mail_trial_messages")], [99])

    def test_trial_filters_login_codes_before_fetching_bodies_and_keeps_course_mail(self):
        now = time.time()
        self.box.put(99, now, "Expires soon.", subject="624813 is your log-in code")
        self.box.put(98, now, "提交实验报告", subject="Security code review workshop")
        self.box.messages[97] = now, b"Subject: Code review workshop\r\nMessage-ID: <>\r\n\r\n", "领取讲义"
        trial = self.run_trial(self.bind())
        self.assertEqual((trial["summary"]["sensitive"], self.box.body_reads), (1, [98, 97]))
        self.assertEqual({call.args[0]["records"][0]["text"] for call in self.model.call_args_list},
                         {"提交实验报告", "领取讲义"})
        self.assertNotIn("624813", json.dumps(trial))
        with app.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM mail_trial_messages WHERE uid=99").fetchone())

    def test_R96_cached_security_messages_cannot_reenter_model_through_rerun_or_missed(self):
        now = time.time()
        for uid in (96, 97, 98):
            self.box.put(uid, now, "无事项")
        self.box.put(99, now, "刚刚从陌生设备登录了您的账户。")
        aid = self.bind()
        first = self.run_trial(aid)
        self.assertEqual((first["summary"]["sensitive"], self.model.call_count), (1, 3))
        self.model.reset_mock()
        with app.connection() as db:
            db.execute("UPDATE mail_trial_messages SET body='Your access token has expired.' WHERE uid=98")
            db.execute("UPDATE mail_trial_messages SET l1='blocked' WHERE uid=97")
        self.assertEqual(self.api(f"/mail/accounts/{aid}/trial/rerun", {})[0], 202)
        second = self.run_trial(aid)
        self.assertEqual((second["summary"]["sensitive"], self.model.call_count), (3, 1))
        self.model.reset_mock()
        mid = second["unextracted"][0]["mail_id"]
        with app.connection() as db:
            db.execute("UPDATE mail_trial_messages SET body='已为您的账号创建了新的 API 密钥。' WHERE mail_id=?", (mid,))
        choice = dict(run=second["run"], add_item_ids=[], missed_mail_ids=[mid])
        self.assertEqual(self.api(f"/mail/accounts/{aid}/trial/decision", choice)[0], 200)
        mail_trial.force_missed(self.path, aid, app.ApiError)
        self.model.assert_not_called()
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM mail_trial_messages").fetchone()[0], 0)

    def test_R35_R37_R70_R71_poll_decide_and_start_rerun_do_not_read_original_bodies(self):
        self.box.put(99, time.time(), "交一份轮值表")
        aid = self.bind()
        ready = self.run_trial(aid)
        def deny_original(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and (table, column) == ("mail_trial_messages", "body"):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        with app.connection() as db:
            acc = mail_store.account(db, "a", aid)
            db.set_authorizer(deny_original)
            self.assertEqual(mail_trial.view(db, acc), ready)
            db.rollback()
            running = mail_trial.rerun(db, acc, {}, self.path, app.ApiError)
            self.assertEqual((running["state"], running["run"]), ("running", 2))
        second = self.run_trial(aid)
        self.assertEqual(second["items"][0]["title"], ready["items"][0]["title"])
        with app.connection() as db:
            db.set_authorizer(deny_original)
            choice = dict(run=second["run"], add_item_ids=[second["items"][0]["item_id"]], missed_mail_ids=[])
            receipt = mail_trial.decide(db, acc, choice, self.path, app.ApiError)
            self.assertEqual(len(receipt["added_task_ids"]), 1)

    def test_R15_R32_R35_resume_only_fetches_missing_headers_in_original_order(self):
        for uid in (97, 98, 99):
            self.box.put(uid, time.time(), str(uid))
        aid = self.bind()
        with app.connection() as db:
            acc = mail_store.account(db, "a", aid)
            trial = mail_store.trial(db, acc)
            pending = mail_trial.read_mail(db, acc, trial, self.box)
            self.assertEqual(next(pending)["uid"], 99)
            pending.close()
            with patch.object(self.box, "read_headers", wraps=self.box.read_headers) as fetch:
                replay = list(mail_trial.read_mail(db, acc, mail_store.trial(db, acc), self.box))
            self.assertEqual(fetch.call_args.args[0], [98, 97])
            self.assertEqual([(r["uid"], r["body"]) for r in replay], [(99,"99"), (98,"98"), (97,"97")])
            self.assertEqual(self.box.body_reads, [99, 98, 97])

    def test_R70_R71_R72_rerun_uses_saved_originals_new_profile_and_fresh_decision_ids(self):
        now = time.time()
        self.box.put(99, now, "交练习本")
        self.box.put(98, now, "新的评注明细", sender="bot@github.com")
        self.box.put(97, now, "验证码是 662015", subject="保护隐私")
        aid = self.bind()
        url = f"/mail/accounts/{aid}/trial"
        first = self.run_trial(aid)
        self.assertEqual((first["run"], first["reruns_left"], first["summary"]["sensitive"]), (1, 3, 1))
        self.assertEqual([i["title"] for i in first["items"]], ["交练习本"])
        self.assertEqual(self.api("/mail/profile", dict(types={"code_platform":True},
                                                       consent_version="mail-2026-12b"), "PUT")[0], 200)
        with ThreadPoolExecutor(2) as callers:
            replies = list(callers.map(lambda _: self.api(url + "/rerun", {}), range(2)))
        self.assertEqual(sorted(r[0] for r in replies), [202,409])
        started = next(r[1] for r in replies if r[0] == 202)
        self.assertEqual((started["state"],started["run"],started["reruns_left"],started["items"]), ("running",2,2,[]))
        self.assertEqual(next(r[1] for r in replies if r[0] == 409)["error"]["code"], "trial_not_ready")
        # Change the live profile again before the worker recovers. This round keeps its original snapshot.
        self.api("/mail/profile", dict(types={"course_work":False}, consent_version="mail-2026-12b"), "PUT")
        self.box.messages.clear()
        with patch.object(mail_sync, "session", side_effect=AssertionError), patch.object(mail_trial, "header_filter", side_effect=AssertionError):
            second = self.run_trial(aid)
        self.assertEqual({i["title"] for i in second["items"]}, {"交练习本","新的评注明细"})
        self.assertEqual(second["summary"]["sensitive"], 1)
        self.assertEqual(self.tasks(), [])
        old_id = first["items"][0]["item_id"]
        self.assertNotIn(old_id, [i["item_id"] for i in second["items"]])
        invalid = dict(run=second["run"], add_item_ids=[old_id], missed_mail_ids=[])
        self.assertEqual(self.api(url+"/decision", invalid)[0], 400)
        choice = dict(run=second["run"], add_item_ids=[second["items"][0]["item_id"]], missed_mail_ids=[])
        code, receipt = self.api(url+"/decision", choice)
        self.assertEqual(code, 200, receipt)
        self.assertEqual([t["title"] for t in self.tasks()], [second["items"][0]["title"]])
        self.assertEqual(self.api(url+"/decision", choice), (200, receipt))
        self.assertTrue(receipt["decision"]["selection_changed"])
        self.assertEqual(self.api(url)[1]["reruns_left"], 0)
        self.assertEqual(self.api(url+"/rerun", {})[1]["error"]["code"], "decision_conflict")
        self.assertEqual(self.api("/admin/mail-stats",user="admin")[1]["trials"]["reruns"], 1)

    def test_R72_a_stale_skip_or_selection_cannot_consume_a_rerun(self):
        self.box.put(99, time.time(), "交练习本")
        self.box.put(98, time.time(), "无事项")
        aid = self.bind()
        url = f"/mail/accounts/{aid}/trial"
        first = self.run_trial(aid)
        empty = dict(add_item_ids=[], missed_mail_ids=[])
        for bad in (True, 0, -1, 1.0, "1", None):
            with self.subTest(run=bad):
                self.assertEqual(self.api(url+"/decision", dict(empty, run=bad))[0], 400)
        self.assertEqual(self.api(url+"/rerun", {})[0], 202)
        second = self.run_trial(aid)
        # The original mail ID survives a rerun. Item membership alone cannot protect it.
        mid = first["unextracted"][0]["mail_id"]
        self.assertEqual(second["unextracted"][0]["mail_id"], mid)
        self.model.reset_mock()
        self.launch.reset_mock()
        stale = dict(empty, run=first["run"])
        for body in (dict(stale, skipped=True), dict(empty, skipped=True), stale, dict(stale, missed_mail_ids=[mid])):
            with self.subTest(body=body):
                status, result = self.api(url+"/decision", body)
                self.assertEqual(status, 409, result)
                self.assertEqual(result["error"]["code"], "trial_changed")
                self.assertFalse(result["error"]["retryable"])
        self.assertEqual(self.api(url)[1], second)
        self.assertEqual(self.tasks(), [])
        with app.connection() as db:
            self.assertIsNone(db.execute("SELECT receipt FROM mail_trials").fetchone()[0])
            self.assertEqual(db.execute("SELECT count(*) FROM usage_events WHERE event='mail_trial_decided'").fetchone()[0], 0)
        choice = dict(run=second["run"], add_item_ids=[second["items"][0]["item_id"]], missed_mail_ids=[])
        saved = self.api(url+"/decision", choice)
        self.assertEqual(saved[0], 200)
        self.assertEqual(self.api(url+"/decision", choice), saved)
        self.assertEqual(self.api(url+"/decision", dict(choice, run=first["run"]))[1]["error"]["code"], "trial_changed")
        self.assertEqual(len(self.tasks()), 1)
        self.model.assert_not_called()
        self.launch.assert_not_called()

    def test_R56_R70_R72_legacy_preview_and_receipt_survive_contract_upgrade(self):
        self.box.put(99, time.time(), "要完成的旧事务")
        aid = self.bind()
        self.run_trial(aid)
        with app.connection() as db:
            row = db.execute("SELECT mail_id,items FROM mail_trial_messages").fetchone()
            items = json.loads(row["items"])
            item = items[0]
            del item["type"], item["valid_until"]
            item["content_type"] = "notice"
            db.execute("UPDATE mail_trial_messages SET category='school_admin',items=?", (json.dumps(items),))
            candidate = json.loads(db.execute("SELECT candidate FROM recognition_candidates WHERE id=?",
                                              (item["storage_id"],)).fetchone()[0])
            del candidate["type"], candidate["valid_until"]
            candidate["content_type"] = "notice"
            db.execute("UPDATE recognition_candidates SET candidate=? WHERE id=?", (json.dumps(candidate),item["storage_id"]))
        url = f"/mail/accounts/{aid}/trial"
        old = self.api(url)[1]["items"][0]
        self.assertEqual((old["item_id"],old["type"],old["content_type"],old["valid_until"]),
                         (item["item_id"],"admin","task",None))
        decision = dict(add_item_ids=[old["item_id"]],missed_mail_ids=[])
        receipt = self.api(url+"/decision", decision)
        self.assertEqual(receipt[0], 200)
        self.assertEqual(self.tasks()[0]["content_type"], old["content_type"])
        self.assertEqual(self.tasks()[0]["mailOrigin"]["type"], old["type"])
        self.assertEqual(self.api(url+"/decision", decision), receipt)

    def test_R71_three_per_beijing_day_per_mailbox_survive_restart(self):
        aid = self.bind()
        self.run_trial(aid)
        url = f"/mail/accounts/{aid}/trial"
        for n in range(3):
            code, result = self.api(url+"/rerun", {})
            self.assertEqual((code,result["run"],result["reruns_left"]), (202,n+2,2-n))
            self.run_trial(aid)
        code, error = self.api(url+"/rerun", {})
        self.assertEqual((code,error["error"]["code"],error["error"]["retryable"]), (429,"rerun_limited",False))
        with app.connection() as db:
            tr = mail_store.trial(db, mail_store.account(db, "a", aid))
            start = mail_trial.datetime.now(mail_tasks.BEIJING).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
            self.assertEqual(mail_trial.remaining(db,tr,start+86399), 0)
            self.assertEqual(mail_trial.remaining(db,tr,start+86400), 3)
        other = self.bind(address="Other@pku.edu.cn")
        self.run_trial(other)
        self.assertEqual(self.api(f"/mail/accounts/{other}/trial/rerun", {})[0], 202)
        self.run_trial(other)
        app.initialize(recover=False)
        self.assertEqual(self.api(url+"/rerun", {})[0], 429)

    def test_R32_R34_R35_R37_latest_thirty_partial_fields_originals_and_sensitive_counts(self):
        now = time.time()
        for n in range(60, 102):
            self.box.put(n, now, f"原文{n}", subject="自动回复")
        self.box.put(99, now, "敏感主题的正文不应读取", subject="Verification code")
        self.box.put(98, now, "验证码：A5BF29", subject="保密的主题", sender="private@github.com")
        self.box.put(97, now, "不可显示的code为123456", sender="hidden@example.test")
        self.box.put(96, now, "未入选的原文与签名\n-- \n落款", sender="noreply@github.com")
        self.box.put(95, now, "提交作业核对")
        self.box.put(94, now, "过期事项")
        self.box.put(93, now, "无事项")
        self.box.put(92, now, "推广活动")
        self.box.put(91, now, "广播通知")
        self.box.put(90, now, "提交作业核对。另一封提醒", **{"References":"<m95@example.test>"})
        aid = self.bind()
        with app.connection() as db:
            db.execute("INSERT INTO mail_ignored VALUES(?,?,?,?,?)", ("a", aid, "hidden@example.test", "manual", now))
            today = mail_tasks.datetime.fromtimestamp(now, mail_tasks.BEIJING).date().isoformat()
            db.executemany("INSERT INTO mail_admissions VALUES('a',?,?,?,1,1)", ((aid, str(i), today) for i in range(100)))
        def dated(request, error, **options):
            result = model_result(request, error, **options)
            card = next(iter(result["tasks"]), None)
            if card and card["title"] == "广播通知":
                card["deadline"].update(value="2039-04-16", precision="date", status="explicit", kind="deadline", raw="广播通知")
                card["evidence"][0]["supports"].append("deadline")
                card["valid_until"] = "2039-04-16T15:59:00Z"
            return result
        self.model.side_effect = dated
        trial = self.run_trial(aid)
        self.assertEqual(set(trial), {"contract_version","account_id","state","progress","summary","items","unextracted","decision","run","reruns_left"})
        self.assertEqual(trial["contract_version"], "mail-import/0.2")
        self.assertEqual(trial["progress"], {"total":30, "done":30})
        self.assertEqual(trial["summary"], dict(scanned=30, filtered=21, sensitive=3, recognized=6, items=3, expired_items=1))
        self.assertEqual(self.box.body_reads, list(range(98, 69, -1)))
        self.assertEqual([i["title"] for i in trial["items"]], ["广播通知", "提交作业核对", "过期事项"])
        for item in trial["items"]:
            self.assertEqual(set(item), {"item_id","content_type","title","description","due","course","expired",
                                         "needs_review","evidence","mail","type","valid_until"})
            self.assertTrue(item["item_id"].startswith("ti_"))
            self.assertTrue(all(isinstance(q, str) for q in item["evidence"]))
            self.assertEqual(set(item["mail"]), {"mail_id","subject","sender_name","sender_address","received_at"})
        self.assertEqual({m["reason"] for m in trial["unextracted"]}, {"auto_reply","category_ignored","expired","no_items"})
        for m in trial["unextracted"]:
            fields = {"mail_id","subject","sender_name","sender_address","received_at","reason"}
            if m["reason"] == "category_ignored":
                self.assertIn(m["type"], ("blocked", "code_platform"))
                fields.add("type")
            self.assertEqual(set(m), fields)
        self.assertFalse(self.tasks())
        self.assertIsNone(trial["decision"])
        self.assertEqual(self.api("/mail/accounts")[1]["accounts"][0]["counts"]["recognized"], 0)
        self.assertEqual(self.api("/mail/accounts")[1]["accounts"][0]["state"], "active")
        with app.connection() as db:
            retained = json.dumps([tuple(r) for r in db.execute("SELECT * FROM mail_trial_messages")], ensure_ascii=False)
            for secret in ("保密的主题", "A5BF29", "123456", "hidden@example.test", "敏感主题的正文"):
                self.assertNotIn(secret, retained)
            self.assertIn("未入选的原文与签名", retained)
            self.assertEqual(db.execute("SELECT count(*) FROM recognition_batches").fetchone()[0], 6)
        self.assertEqual(self.model.call_count, 6)
        self.assertEqual(self.run_trial(aid), trial)
        self.assertEqual(self.model.call_count, 6)

    def test_R33_R36_once_per_owner_address_and_idempotent_selected_and_missed_decisions(self):
        now = time.time()
        self.box.put(98, now, "选中的核对项")
        self.box.put(97, now, "过期事项")
        self.box.put(96, now, "应当调课", subject="调课", sender="bot@github.com")
        self.box.put(95, now, "无事项", subject="无事", sender="bot@github.com")
        a = self.bind()
        path = f"/mail/accounts/{a}/trial"
        self.assertEqual(self.api(path+"/decision", dict(add_item_ids=[], missed_mail_ids=[]))[1]["error"]["code"], "trial_not_ready")
        result = self.run_trial(a)
        for method, body in (("GET", None), ("POST", {"add_item_ids":[], "missed_mail_ids":[]})):
            suffix = "/decision" if body is not None else ""
            self.assertEqual(self.api(path+suffix, body, method, "b")[1]["error"]["code"], "not_found")
        ids = [i["item_id"] for i in result["items"]]
        mids = [m["mail_id"] for m in result["unextracted"] if m["reason"] == "category_ignored"]
        for bad in ({}, {"add_item_ids": ["foreign"], "missed_mail_ids": []},
                    {"add_item_ids": [], "missed_mail_ids": ids}, {"add_item_ids": "string", "missed_mail_ids": []}):
            self.assertEqual(self.api(path+"/decision", bad)[1]["error"]["code"], "invalid_request")
        body = dict(add_item_ids=ids, missed_mail_ids=mids)
        before = self.model.call_count
        code, receipt = self.api(path+"/decision", body)
        self.assertEqual(code, 200, receipt)
        self.assertEqual(set(receipt), {"decision","added_task_ids","tasks_version"})
        self.assertEqual(set(receipt["decision"]), {"added_item_ids","missed_mail_ids","skipped","selection_changed","decided_at"})
        self.assertEqual((receipt["decision"]["skipped"], receipt["decision"]["selection_changed"]), (False, True))
        self.assertEqual(set(receipt["added_task_ids"]), {t["id"] for t in self.tasks()})
        self.assertEqual(len(self.tasks()), 2)
        self.assertEqual(self.model.call_count, before)
        self.assertFalse(any("reviewPending" in t for t in self.tasks()))
        self.assertEqual(self.api(path+"/decision", dict(add_item_ids=ids[::-1], missed_mail_ids=mids[::-1])), (200,receipt))
        self.assertEqual(self.api(path+"/decision", dict(add_item_ids=[], missed_mail_ids=[]))[1]["error"]["code"], "decision_conflict")
        mail_trial.force_missed(self.path, a, app.ApiError)
        mail_trial.force_missed(self.path, a, app.ApiError)
        self.assertEqual(self.model.call_count, before+2)
        self.assertEqual([t["title"] for t in self.tasks() if t.get("reviewPending")], ["应当调课"])
        self.assertEqual(self.api("/mail/accounts")[1]["accounts"][0]["counts"]["added_tasks"], 3)
        self.assertEqual(self.api(path)[1]["decision"], receipt["decision"])
        self.assertEqual(self.api(f"/mail/accounts/{a}/remove", {})[0], 200)
        self.verify.return_value = (15, 888)
        new = self.bind(address="Student@pku.edu.cn")
        rebound = self.api(f"/mail/accounts/{new}/trial")[1]
        self.assertEqual(rebound, result | {"account_id":new, "decision":receipt["decision"], "reruns_left":0})
        self.assertEqual(self.api(path)[0], 404)
        other = self.bind(user="b")
        self.assertEqual(self.api(f"/mail/accounts/{other}/trial", user="b")[1]["state"], "running")
        with app.connection() as db:
            self.assertEqual(mail_store.account(db,"a",new)["bound_uid"], 888)
            self.assertEqual(db.execute("SELECT count(*) FROM mail_trials").fetchone()[0], 2)

    def test_R34_R35_binding_returns_while_model_runs_and_poll_shows_completed_part(self):
        waiting, release = threading.Event(), threading.Event()
        self.box.put(99, time.time(), "自动应答", subject="自动回复")
        self.box.put(98, time.time(), "等待模型")
        def blocked(req, error, **kwargs):
            waiting.set()
            release.wait(5)
            return model_result(req, error, **kwargs)
        self.model.side_effect = blocked
        self.launch.side_effect = REAL_LAUNCH
        start = time.monotonic()
        try:
            aid = self.bind()
            self.assertLess(time.monotonic()-start, 2)
            self.assertTrue(waiting.wait(3))
            current = self.api(f"/mail/accounts/{aid}/trial")[1]
            self.assertEqual((current["state"], current["progress"]), ("running", {"done":1, "total":2}))
            self.assertEqual(current["unextracted"][0]["reason"], "auto_reply")
            self.assertFalse(self.tasks())
        finally:
            release.set()
        while time.monotonic()-start < 5:
            current = self.api(f"/mail/accounts/{aid}/trial")[1]
            if current["state"] == "ready":
                break
            time.sleep(.02)
        self.assertEqual((current["state"], current["progress"]["done"]), ("ready", 2))

    def test_R36_R37_concurrent_decisions_share_one_receipt_and_rollback_is_complete(self):
        self.box.put(99, time.time(), "选中的任务")
        aid = self.bind()
        result = self.run_trial(aid)
        path = f"/mail/accounts/{aid}/trial/decision"
        body = {"add_item_ids":[result["items"][0]["item_id"]], "missed_mail_ids":[]}
        with patch.object(mail_tasks.PublishPlan, "link", side_effect=RuntimeError("synthetic rollback")):
            self.assertGreaterEqual(self.api(path, body)[0], 400)
        self.assertFalse(self.tasks())
        self.assertIsNone(self.api(f"/mail/accounts/{aid}/trial")[1]["decision"])
        with ThreadPoolExecutor(2) as callers:
            receipts = list(callers.map(lambda _: self.api(path, body), range(2)))
        self.assertEqual(receipts[0], receipts[1])
        self.assertEqual(receipts[0][0], 200)
        self.assertEqual(len(self.tasks()), 1)
        second = self.bind(address="empty@pku.edu.cn")
        self.run_trial(second)
        self.assertEqual(self.api(f"/mail/accounts/{second}/trial/decision",
                                 {"add_item_ids":[], "missed_mail_ids":[]})[1]["added_task_ids"], [])

    def test_R33_R34_R37_R43_interrupted_trial_keeps_completed_results_and_reset_erases_originals(self):
        self.box.put(99, time.time(), "已完成的试跑")
        self.box.put(98, time.time(), "仍待处理的信")
        aid = self.bind()
        # Simulate a process exit after one completed result and one local read.
        with app.connection() as db:
            acc = mail_store.account(db, "a", aid)
            rows = list(mail_trial.read_mail(db, acc, mail_store.trial(db, acc), self.box))
        mail_trial.recognize(self.path, acc, rows[0], app.ApiError)
        result = self.run_trial(aid)
        self.assertEqual((result["progress"]["done"], self.model.call_count), (2, 2))
        self.assertEqual(self.box.body_reads, [99,98])
        with app.connection() as db:
            app.environment_tools().reset(db, "a", self.path, app.ApiError)
            for table in ("mail_trials","mail_trial_messages","recognition_batches","recognition_candidates"):
                self.assertIsNone(db.execute(f"SELECT 1 FROM {table} WHERE user_id='a'").fetchone())

    def test_R36_R37_skip_adds_nothing_and_default_selection_is_recorded(self):
        now = time.time()
        self.box.put(98, now, "选中的核对项")
        self.box.put(97, now, "过期事项")
        a = self.bind()
        result = self.run_trial(a)
        path = f"/mail/accounts/{a}/trial/decision"
        ids = [i["item_id"] for i in result["items"]]
        for bad in ({"add_item_ids": ids, "missed_mail_ids": [], "skipped": True},
                    {"add_item_ids": [], "missed_mail_ids": [], "skipped": "yes"},
                    {"add_item_ids": [], "missed_mail_ids": [], "extra": 1}):
            self.assertEqual(self.api(path, bad)[1]["error"]["code"], "invalid_request")
        code, receipt = self.api(path, dict(add_item_ids=[], missed_mail_ids=[], skipped=True))
        self.assertEqual(code, 200, receipt)
        self.assertEqual((receipt["decision"]["skipped"], receipt["decision"]["selection_changed"], receipt["added_task_ids"]),
                         (True, False, []))
        self.assertEqual(self.tasks(), [])
        self.assertEqual(self.api(path, dict(add_item_ids=[], missed_mail_ids=[], skipped=True)), (200, receipt))
        self.assertEqual(self.api(path, dict(add_item_ids=[], missed_mail_ids=[]))[1]["error"]["code"], "decision_conflict")
        self.box.messages.clear()
        self.box.put(98, now, "选中的核对项")
        self.box.put(97, now, "过期事项")
        b = self.bind(user="b")
        mail_trial.run(self.path, b, app.ApiError)
        result = self.api(f"/mail/accounts/{b}/trial", user="b")[1]
        default = [i["item_id"] for i in result["items"] if not i["expired"]]
        receipt = self.api(f"/mail/accounts/{b}/trial/decision", dict(add_item_ids=default, missed_mail_ids=[]), user="b")[1]
        self.assertEqual((receipt["decision"]["skipped"], receipt["decision"]["selection_changed"]), (False, False))
        stats = self.api("/admin/mail-stats?days=1", user="admin")[1]
        self.assertEqual(stats["trials"], {"decided": 2, "skipped": 1, "default_accepted": 1, "reruns": 0})
