"""Mailbox removal and later publication of stored synthetic recognition results."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import app
import mail_filters
import mail_reuse
import mail_sync
import mail_trial
import task_bulk
import task_operations
from test_mail_import import MailCase, model_result


class MailReuseTests(MailCase):
    def test_linked_sources_batch_reads_only_this_users_linked_mail(self):
        tasks = []
        with app.connection() as db:
            for i in range(12):
                rid, mid = f"batch-{i}", f"mid-{i}"
                for user in ("a", "b"):
                    source = dict(origin=dict(accountId=user, mailId=mid), threads=[mid])
                    request = dict(mail_source=source, records=[dict(text="合成正文")])
                    db.execute("""INSERT INTO recognition_batches(user_id,request_id,fingerprint,request,result,demo)
                                  VALUES(?,?,'',?,'{}',0)""", (user, rid, json.dumps(request)))
                for suffix in ("first", "second"):
                    cid = f"candidate-{i}-{suffix}"
                    candidate = dict(sources=[dict(platform="email")], type="course_work", input_id="mail:" + mid)
                    db.execute("""INSERT INTO recognition_candidates(id,user_id,request_id,candidate,state)
                                  VALUES(?,'a',?,?,'applied')""", (cid, rid, json.dumps(candidate)))
                    tasks.append(dict(recognitionHistory=[dict(storageId=cid)]))
            queries = []
            db.set_trace_callback(lambda sql: queries.append(sql.split()[0]))
            linked = mail_reuse.linked_sources(db, "a", tasks)
            db.set_trace_callback(None)
            self.assertEqual(len(linked), 24)
            self.assertEqual({info["origin"]["accountId"] for info in linked.values()}, {"a"})
            self.assertLessEqual(queries.count("SELECT"), 2)
            self.assertEqual(mail_reuse.linked_sources(db, "b", tasks), {})

    def test_R103_unbind_trashes_only_exclusive_items_and_can_restore_completed_items(self):
        now = time.time()
        a = self.bind()
        b = self.bind(address="second@pku.edu.cn")
        other = self.bind("b")
        # One previously hand-created task has no explicit source field.
        seeds = [dict(id="manual-seed", title="编好颜色索引", status="not_started", plans=[], subtasks=[], due=None),
                 dict(id="course-seed", title="校对访谈提纲", source="教学网", status="not_started", plans=[], subtasks=[], due=None)]
        self.assertEqual(self.api("/data/tasks", dict(value=seeds, version=0), "PUT")[0], 200)
        titles = ["完成折纸", "春季通知", "日期确认", "编好颜色索引", "校对访谈提纲", "搭建戏台"]
        for i, title in enumerate(titles, 100):
            self.box.put(i, now, title)
        self.check(a)
        self.check(other)
        self.box.messages.clear()
        self.box.put(150, now, "日期确认", sender="Helper <ink@sample.invalid>")
        self.box.put(151, now, "整理地图")
        self.check(b)
        before = self.api("/workspace")[1]["tasks"]
        by_title = {t["title"]: t for t in before["value"]}
        by_title["完成折纸"].update(status="completed", completedAt="2026-12-09")
        self.assertEqual(by_title["春季通知"]["content_type"], "notice")
        by_title["春季通知"].update(status="completed", completedAt="2026-12-08")
        by_title["搭建戏台"].update(task_bulk.trash_fields(by_title["搭建戏台"], "2026-12-01T10:00:00Z"))
        self.assertEqual(self.api("/data/tasks", before, "PUT")[0], 200)
        other_tasks = self.tasks("b")
        url = f"/mail/accounts/{a}/remove"
        for bad in (None, 1, "true", []):
            self.assertEqual(self.api(url, dict(delete_tasks=bad))[0], 400)
        self.assertEqual(self.api(url, dict(delete_tasks=True), user="b")[0], 404)
        # Also exercise pre-upgrade histories with no saved source snapshot.
        with app.connection() as db:
            db.execute("UPDATE recognition_batches SET request=json_remove(request,'$.mail_source') WHERE user_id='a'")
        version = self.api("/workspace")[1]["tasks"]["version"]
        self.assertEqual(self.api(url, dict(delete_tasks=True)), (200, dict(removed=True, trashed=2)))
        ws = self.api("/workspace")[1]["tasks"]
        after = {t["title"]: t for t in ws["value"]}
        self.assertEqual(ws["version"], version + 1)
        self.assertEqual({t["title"] for t in ws["value"] if t.get("recycleBin")}, {"完成折纸", "春季通知", "搭建戏台"})
        self.assertEqual(after["搭建戏台"], by_title["搭建戏台"])
        self.assertEqual(after["整理地图"], by_title["整理地图"])
        self.assertEqual(after["日期确认"]["mailOrigin"]["accountId"], b)
        self.assertEqual(after["日期确认"]["mailOrigin"]["senderAddress"], "ink@sample.invalid")
        self.assertEqual(len(after["日期确认"]["recognitionHistory"]), 1)
        for title in ("编好颜色索引", "校对访谈提纲"):
            self.assertEqual(after[title]["recognitionHistory"], [])
            self.assertNotIn("mailOrigin", after[title])
            self.assertNotIn("recycleBin", after[title])
        self.assertEqual(self.tasks("b"), other_tasks)
        self.assertEqual(self.api(url, dict(delete_tasks=True))[0], 404)
        with app.connection() as db:
            # One earlier manual trash plus the two newly recycled items.
            self.assertEqual(db.execute("SELECT count(*) FROM usage_events WHERE event='mail_item_deleted'").fetchone()[0], 3)
        to_restore = [after["完成折纸"], after["春季通知"]]
        intent = dict(kind="bulk", action="restore", workspaceGeneration=0, candidates=[],
                      tasks=[dict(id=t["id"], expected=task_bulk.snapshot(t)) for t in to_restore])
        status, restored = self.api("/tasks/bulk", dict(version=ws["version"], operation=dict(
            id="restore-mail-removal-01", owner="a", intent=intent)))
        self.assertEqual(status, 200, restored)
        restored = {t["title"]:t for t in restored["value"]}
        for t in to_restore:
            self.assertEqual(restored[t["title"]], by_title[t["title"]])
        self.assertEqual(self.api(f"/mail/accounts/{b}/remove", dict(delete_tasks=False)),
                         (200, dict(removed=True, trashed=0)))
        self.assertEqual(self.api("/workspace")[1]["tasks"]["version"], ws["version"] + 1)

    def test_R103_primary_mail_with_text_history_detaches_only_the_mail_and_rolls_back_on_error(self):
        aid = self.bind()
        self.box.put(100, time.time(), "校订色图")
        self.check(aid)
        task, = self.tasks()
        # A later manual import linked an independent source to this existing task.
        mail_entry, = task["recognitionHistory"]
        text_entry = dict(storageId="text-candidate", requestId="text-batch", action="update")
        with app.connection() as db:
            candidate = dict(input_id="text:1", sources=[dict(platform="manual", label="手写笔记")])
            db.execute("""INSERT INTO recognition_candidates(id,user_id,request_id,candidate,state)
                VALUES('text-candidate','a','text-batch',?,'applied')""", (json.dumps(candidate),))
            task["recognitionHistory"].append(text_entry)
            current = task_operations.workspace(db, "a")
            task_operations.write_tasks(db, "a", [task], current["version"] + 1)
        url = f"/mail/accounts/{aid}/remove"
        with patch.object(task_operations, "write_tasks", side_effect=RuntimeError("synthetic rollback")):
            self.assertGreaterEqual(self.api(url, dict(delete_tasks=True))[0], 400)
        self.assertEqual(self.tasks(), [task])
        self.assertEqual(len(self.api("/mail/accounts")[1]["accounts"]), 1)
        self.assertEqual(self.api(url, dict(delete_tasks=True)), (200, dict(removed=True, trashed=0)))
        kept, = self.tasks()
        self.assertEqual((kept["id"],kept["source"],kept["recognitionHistory"]), (task["id"], "一句话添加", [text_entry]))
        self.assertNotIn("mailOrigin", kept)
        self.assertNotIn("recycleBin", kept)
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM recognition_candidates WHERE id=?", (mail_entry["storageId"],)).fetchone()[0], "ignored")
            self.assertEqual(db.execute("SELECT count(*) FROM mail_threads WHERE user_id='a'").fetchone()[0], 0)

    def test_R106_unchecked_trial_keeps_original_fields_without_mailbox_model_or_rerun(self):
        now = time.time()
        def event_model(request, error, **kwargs):
            result = model_result(request, error, **kwargs)
            result["tasks"][0]["valid_until"] = "2020-02-29T09:40:00Z"
            return result
        self.model.side_effect = event_model
        self.box.put(95, now, "冷光汇演通知", sender="Host <lamp@sample.invalid>")
        aid = self.bind()
        mail_trial.run(self.path, aid, app.ApiError)
        url = f"/mail/accounts/{aid}/trial"
        trial = self.api(url)[1]
        self.assertTrue(trial["items"][0]["expired"])
        decision = dict(add_item_ids=[], missed_mail_ids=[])
        self.assertEqual(self.api(url+"/decision", decision)[0], 200)
        batch, = self.api("/recognition/batches")[1]
        item, = batch["items"]
        self.assertEqual(item["state"], "ignored")
        self.assertNotIn("mail_source", batch["request"])
        self.assertEqual(self.api(f"/mail/accounts/{aid}/remove", {})[1]["trashed"], 0)
        # Replay a pre-upgrade trial after unbinding. The cache still has the full header.
        with app.connection() as db:
            db.execute("UPDATE recognition_batches SET request=json_remove(request,'$.mail_source')")
        target = f"/recognition/candidates/{item['id']}/resolve"
        body = dict(action="reopen", version=item["version"])
        self.assertEqual(self.api(target, body, user="b")[0], 404)
        self.assertEqual(self.api(target, dict(body, version=item["version"]-1))[0], 409)
        self.model.reset_mock()
        with patch.object(mail_sync, "session", side_effect=AssertionError("unexpected IMAP")):
            with ThreadPoolExecutor(max_workers=2) as pool:
                replies = list(pool.map(lambda _: self.api(target, body), range(2)))
        self.assertEqual(sorted(status for status, _ in replies), [200,409])
        added = next(reply for status, reply in replies if status == 200)["batches"][0]["items"][0]
        self.assertEqual(added["state"], "applied")
        task, = self.tasks()
        self.assertEqual((task["title"], task["due"], task["content_type"]), ("冷光汇演通知", None, "notice"))
        self.assertEqual(task["eventAt"], dict(date="2020-02-29", time="17:40", precision="datetime"))
        self.assertEqual((task["mailOrigin"]["accountId"],task["mailOrigin"]["senderAddress"],task["mailOrigin"]["type"]),
                         (aid, "lamp@sample.invalid", "talk"))
        evidence, = self.api("/recognition/task-evidence", dict(task_id=task["id"]))[1]["evidence"]
        self.assertEqual((evidence["quotes"], evidence["original"]), (item["candidate"]["evidence"], "冷光汇演通知"))
        self.model.assert_not_called()
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM mail_reruns").fetchone()[0], 0)

    def test_R103_rebinding_same_address_and_opt_in_cleans_older_mail_tasks(self):
        first = self.bind(address="bind-again@pku.edu.cn")
        self.box.put(100, time.time(), "核图通知")
        self.check(first)
        self.assertEqual(self.api(f"/mail/accounts/{first}/remove", {})[1]["trashed"], 0)
        original, = self.tasks()
        self.assertNotIn("recycleBin", original)
        second = self.bind(address="bind-again@pku.edu.cn")
        self.assertNotEqual(first, second)
        self.assertEqual(self.api(f"/mail/accounts/{second}/remove", {"delete_tasks": True})[1]["trashed"], 1)
        restored, = self.tasks()
        self.assertEqual(restored["id"], original["id"])
        self.assertEqual(restored["recycleBin"]["status"], original["status"])

    def test_R106_separate_items_from_one_trial_and_replayed_operation(self):
        def two_items(request, error, **kwargs):
            result = model_result(request, error, **kwargs)
            one, = result["tasks"]
            one["title"] = "洗净墨盒"
            two = dict(one, title="送回标尺", candidate_id=one["input_id"] + ":2")
            result["tasks"].append(two)
            result["record_results"][0]["task_ids"].append(two["candidate_id"])
            return result
        self.model.side_effect = two_items
        self.box.put(95, time.time(), "洗净墨盒。送回标尺。")
        aid = self.bind()
        mail_trial.run(self.path, aid, app.ApiError)
        url = f"/mail/accounts/{aid}/trial"
        selected = next(i for i in self.api(url)[1]["items"] if i["title"] == "洗净墨盒")
        self.assertEqual(self.api(url + "/decision", dict(add_item_ids=[selected["item_id"]], missed_mail_ids=[]))[0], 200)
        batch, = self.api("/recognition/batches")[1]
        candidate, = [i for i in batch["items"] if i["state"] == "ignored"]
        cid, version = candidate["id"], candidate["version"]
        intent = dict(kind="review", action="reopen", candidateId=cid, expectedCandidateVersion=version,
                      workspaceGeneration=0)
        body = dict(action="reopen", version=version, operation=dict(id="later-mail-action-001", owner="a", intent=intent))
        path = f"/recognition/candidates/{cid}/resolve"
        for replayed in (False, True):
            status, result = self.api(path, body)
            self.assertEqual(status, 200, result)
            self.assertIs(result["replayed"], replayed)
            tasks = result["tasks"]["value"]
            self.assertEqual({t["title"] for t in tasks}, {"洗净墨盒", "送回标尺"})
            added = next(t for t in tasks if t["title"] == "送回标尺")
            self.assertEqual(result["candidates"][0]["taskId"], added["id"])
        self.assertEqual(self.model.call_count, 1)

    def test_R106_old_scheduled_result_keeps_expiry_and_only_known_sender_fields(self):
        self.box.put(105, time.time(), "过期事项", subject="装订截止", sender="Archives <pen@sample.invalid>")
        aid = self.bind()
        self.check(aid)
        with app.connection() as db:
            db.execute("UPDATE recognition_batches SET request=json_remove(request,'$.mail_source')")
            db.execute("DELETE FROM mail_debug")
            row = db.execute("SELECT id,version FROM recognition_candidates").fetchone()
        with patch.object(mail_filters, "Address", side_effect=IndexError("empty addr_spec")) as parser:
            code, _ = self.api(f"/recognition/candidates/{row['id']}/resolve", dict(action="reopen", version=row["version"]))
        parser.assert_not_called()
        self.assertEqual(code, 200)
        task, = self.tasks()
        self.assertEqual((task["mailOrigin"]["senderName"], task["mailOrigin"]["senderAddress"],
                          task["mailOrigin"]["subject"]), ("Archives", "", "装订截止"))
        self.assertEqual((task["mailOrigin"]["accountId"], task["due"]["date"]), (aid, "2020-01-02"))

    def test_R106_skipped_trial_and_quiet_check_can_be_recovered_without_an_import_receipt(self):
        now = time.time()
        aid = self.bind()
        self.box.put(99, now, "装订舞台图纸")
        url = f"/mail/accounts/{aid}/trial"
        lookup = "/mail/ignored-items"
        mail_trial.run(self.path, aid, app.ApiError)
        self.assertEqual(self.api(url + "/rerun", {})[0], 202)
        mail_trial.run(self.path, aid, app.ApiError)
        trial = self.api(url)[1]
        skip = dict(add_item_ids=[], missed_mail_ids=[], skipped=True)
        self.assertEqual(self.api(url + "/decision", skip)[0], 409)
        self.assertEqual(self.api(lookup), (200, {"items": []}))
        self.assertEqual(self.api(url + "/decision", dict(skip, run=trial["run"]))[0], 200)
        self.box.put(100, now, "过期报名")
        self.check(aid, now + 3600)
        self.assertEqual(self.api(f"/mail/accounts/{aid}/remove", {})[0], 200)
        self.assertEqual(self.api("/recognition/batches"), (200, []))
        self.assertEqual(self.api(lookup, user="b"), (200, {"items": []}))
        code, results = self.api(lookup)
        self.assertEqual(code, 200, results)
        self.assertCountEqual([i["candidate"]["title"] for i in results["items"]], ["装订舞台图纸", "过期报名"])
        self.model.reset_mock()
        for item in results["items"]:
            self.assertEqual(item["state"], "ignored")
            self.assertEqual(item["importMail"], {"accountId": aid, "address": "Student@pku.edu.cn"})
            status, _ = self.api(f"/recognition/candidates/{item['id']}/resolve", dict(action="reopen", version=item["version"]))
            self.assertEqual(status, 200)
        self.assertEqual(self.api(lookup), (200, {"items": []}))
        self.assertEqual({t["title"] for t in self.tasks()}, {"装订舞台图纸", "过期报名"})
        self.model.assert_not_called()

    def test_unbound_check_keeps_its_group_and_can_add_an_ignored_item_until_archived(self):
        aid, now = self.bind(), time.time()
        for uid, title in enumerate(("提交录音笔记", "过期借阅申请", "过期入场券"), 100):
            self.box.put(uid, now, title)
        self.check(aid)
        before = self.api("/recognition/batches")[1]
        group, = {batch["importId"] for batch in before}
        self.assertEqual(self.api(f"/mail/accounts/{aid}/remove", {"delete_tasks": True}),
                         (200, {"removed": True, "trashed": 1}))
        history = self.api("/recognition/batches")[1]
        self.assertEqual(len(history), 3)
        for batch in history:
            self.assertEqual(batch["importId"], group)
            self.assertEqual(batch["importMail"], dict(accountId=aid, address="Student@pku.edu.cn", run="check", unbound=True))
        ignored = [i for b in history for i in b["items"] if i["state"] == "ignored"]
        listed = self.api("/mail/ignored-items")[1]["items"]
        self.assertCountEqual([i["id"] for i in listed], [i["id"] for i in ignored])
        item = next(i for i in ignored if i["candidate"]["title"] == "过期借阅申请")
        self.model.reset_mock()
        status, _ = self.api(f"/recognition/candidates/{item['id']}/resolve", dict(action="reopen", version=item["version"]))
        self.assertEqual(status, 200)
        added, = [task for task in self.tasks() if not task.get("recycleBin")]
        self.assertEqual((added["title"], added["due"]["date"]), ("过期借阅申请", "2020-01-02"))
        self.assertEqual(self.api("/recognition/imports/archive", dict(request_ids=[group])), (200, []))
        self.assertEqual(self.api("/mail/ignored-items"), (200, {"items": []}))
        stale = next(i for i in ignored if i["candidate"]["title"] == "过期入场券")
        before = self.tasks()
        status, _ = self.api(f"/recognition/candidates/{stale['id']}/resolve", dict(action="reopen", version=stale["version"]))
        self.assertEqual(status, 409)
        self.assertEqual(self.tasks(), before)
        self.model.assert_not_called()

    def test_R106_pre_upgrade_history_add_followed_by_trial_confirmation_counts_once(self):
        self.box.put(94, time.time(), "核对装帧页码")
        aid = self.bind()
        # The previous server exposed preview candidates before it had grouped import records.
        with patch.object(mail_trial.mail_history, "attach"):
            mail_trial.run(self.path, aid, app.ApiError)
        trial_url = f"/mail/accounts/{aid}/trial"
        trial_item, = self.api(trial_url)[1]["items"]
        batch, = self.api("/recognition/batches")[1]
        item, = batch["items"]
        with app.connection() as db:
            db.execute("DELETE FROM import_history_migrations WHERE version=1")
        app.initialize(recover=False)
        self.assertEqual(self.api("/recognition/batches"), (200, []))
        target = f"/recognition/candidates/{item['id']}/resolve"
        self.assertEqual(self.api(target, dict(action="reopen", version=item["version"]))[0], 200)
        created, = self.tasks()
        status, receipt = self.api(trial_url + "/decision", dict(add_item_ids=[trial_item["item_id"]], missed_mail_ids=[]))
        self.assertEqual(status, 200, receipt)
        self.assertEqual(receipt["added_task_ids"], [])
        self.assertEqual(self.tasks(), [created])
        confirmed, = self.api("/recognition/batches")[1]
        applied, = confirmed["items"]
        self.assertEqual((confirmed["importMail"]["run"], applied["id"], applied["state"]), ("trial", item["id"], "applied"))
        account, = self.api("/mail/accounts")[1]["accounts"]
        self.assertEqual(account["counts"]["added_tasks"], 1)
        self.assertEqual(self.model.call_count, 1)
