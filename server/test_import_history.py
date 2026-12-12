"""Import history persists grouping and archives only the owner's candidates."""
import json
import sqlite3
import time
import unittest
from types import SimpleNamespace

import recognition
import app
import mail_store
import mail_trial
from test_mail_import import MailCase, model_result
from server import mail_history, text_jobs


class ImportHistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        recognition.initialize(self.db)
        text_jobs.initialize(self.db)
        self.db.execute('CREATE TABLE workspace(user_id TEXT,name TEXT,value TEXT,version INTEGER)')
        self.db.execute('INSERT INTO workspace VALUES(?,?,?,?)', ('owner', 'tasks', '[{"id":"existing-task"}]', 1))
        for uid, rid in [('owner', 'first'), ('owner', 'second'), ('other', 'foreign')]:
            self.db.execute('INSERT INTO recognition_batches VALUES(?,?,?,?,?,?,NULL)',
                            (uid, rid, 'fingerprint', json.dumps({'request_id': rid, 'records': []}), '{}', 0))
            self.db.execute('INSERT INTO recognition_candidates(id,user_id,request_id,candidate) VALUES(?,?,?,?)',
                            (rid, uid, rid, '{}'))
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def call(self, path, body):
        def reply(status, value):
            self.result = value
            self.db.commit()
        def error(status, message):
            return ValueError(message)
        with self.db:
            recognition.route(SimpleNamespace(command='POST', reply=reply), self.db, 'owner', path, body, error)

    def test_grouping_persists_and_archive_keeps_tasks_and_deduplication(self):
        self.call('/api/recognition/imports', dict(import_id='one-import', created_at='2026-10-09T13:00:00Z',
                  source='教学网', request_ids=['first', 'second']))
        self.assertEqual({b['importId'] for b in recognition.batches(self.db, 'owner')}, {'one-import'})
        self.call('/api/recognition/imports/archive', {'request_ids': ['first', 'second']})
        self.assertEqual(recognition.batches(self.db, 'owner'), [])
        self.assertEqual(len(recognition.batches(self.db, 'other')), 1)
        self.assertEqual(self.db.execute('SELECT value FROM workspace').fetchone()[0], '[{"id":"existing-task"}]')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM recognition_batches WHERE user_id="owner"').fetchone()[0], 2)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM recognition_candidates WHERE user_id="owner" AND state="pending"').fetchone()[0], 0)

    def test_existing_source_labels_and_unlabelled_batches_have_a_kind(self):
        self.call('/api/recognition/imports', dict(import_id='website',created_at='2026-10-09T13:00:00Z',
                  source='公开活动',request_ids=['second']))
        history = recognition.batches(self.db, 'owner')
        self.assertEqual([b['importKind'] for b in history], ['public', 'text'])
        self.assertTrue(all('importMail' not in b for b in history))

    def test_index_upgrade_keeps_order_and_scopes_candidates_with_shared_request_ids(self):
        self.db.execute('DROP INDEX recognition_candidates_request_owner')
        self.db.executemany('INSERT INTO recognition_candidates(id,user_id,request_id,candidate) VALUES(?,?,?,?)',
                            [('foreign-shared', 'other', 'first', '{}'), ('extra', 'owner', 'first', '{}')])
        recognition.initialize(self.db)
        history = recognition.batches(self.db, 'owner')
        self.assertEqual([batch['importId'] for batch in history], ['second', 'first'])
        self.assertEqual([item['id'] for item in history[1]['items']], ['first', 'extra'])
        columns = self.db.execute("PRAGMA index_info('recognition_candidates_request_owner')")
        self.assertEqual([row['name'] for row in columns], ['request_id', 'user_id'])

    def test_foreign_batch_cannot_be_archived_and_rolls_back_entire_request(self):
        with self.assertRaises(ValueError):
            self.call('/api/recognition/imports/archive', {'request_ids': ['first', 'foreign']})
        self.assertEqual(len(recognition.batches(self.db, 'owner')), 2)
        self.assertEqual(self.db.execute('SELECT state FROM recognition_candidates WHERE id="first"').fetchone()[0], 'pending')


    def test_active_text_job_blocks_archive_and_terminal_job_can_be_archived_without_batch(self):
        created = '2026-10-09T13:00:00Z'
        self.db.execute('INSERT INTO text_import_jobs VALUES(?,?,?,?,?,?,?,?,?,?)',
                        ('owner','job','fingerprint','{}','queued',1,None,created,created,'instance'))
        self.db.commit()
        with self.assertRaisesRegex(ValueError, '完成或停止后再归档'):
            self.call('/api/recognition/imports/archive', {'request_ids':['first','job']})
        self.assertEqual(len(recognition.batches(self.db,'owner')), 2)
        self.db.execute("UPDATE text_import_jobs SET state='stopped' WHERE request_id='job'")
        self.db.commit()
        self.call('/api/recognition/imports/archive', {'request_ids':['job']})
        self.assertEqual(text_jobs.listing(self.db,'owner')['jobs'], [])
        self.assertEqual(self.db.execute("SELECT state FROM text_import_jobs WHERE request_id='job'").fetchone()[0], 'stopped')


class TaskEvidenceTests(ImportHistoryTests):
    def test_no_history_returns_no_evidence_and_history_order_needs_one_join(self):
        self.call('/api/recognition/task-evidence', {'task_id': 'existing-task'})
        self.assertEqual(self.result, {'evidence': []})
        history = [dict(storageId=rid, action=action) for rid, action in (
            ('second', 'create'), ('foreign', 'ignore'), ('first', 'postpone'))]
        task = dict(id='task', recognitionHistory=history)
        self.db.execute('UPDATE workspace SET value=? WHERE user_id="owner"', (json.dumps([task]),))
        statements = []
        self.db.set_trace_callback(statements.append)
        self.call('/api/recognition/task-evidence', {'task_id': 'task'})
        self.assertEqual([e['action'] for e in self.result['evidence']], ['create', 'postpone'])
        self.assertTrue(all('sourceEvidence' not in e for e in self.result['evidence']))
        self.assertEqual(sum('recognition_candidates' in sql for sql in statements), 1)
        self.assertEqual(sum('recognition_batches' in sql for sql in statements), 1)

    def test_archived_evidence_remains_available_and_owned(self):
        task={'id':'task','recognitionHistory':[{'storageId':'first','action':'create'},{'storageId':'foreign','action':'create'}]}
        candidate={'input_id':'notice','evidence':[{'quote':'周五提交报告'}],'deadline':{'basis':'通知明确日期'},'sources':[]}
        record={'input_id':'notice','text':'请在周五提交报告。','source_url':'https://course.pku.edu.cn/notice/1','platform':'teaching_web'}
        self.db.execute('UPDATE workspace SET value=? WHERE user_id="owner"',(json.dumps([task]),))
        self.db.execute('UPDATE recognition_candidates SET candidate=? WHERE id="first"',(json.dumps(candidate),))
        self.db.execute('UPDATE recognition_batches SET request=? WHERE user_id="owner" AND request_id="first"',(json.dumps({'records':[record]}),))
        self.db.commit()
        self.call('/api/recognition/imports/archive',{'request_ids':['first']})
        self.call('/api/recognition/task-evidence',{'task_id':'task'})
        self.assertEqual(len(self.result['evidence']),1)
        self.assertEqual(self.result['evidence'][0]['original'],record['text'])
        self.assertEqual(self.result['evidence'][0]['sourceUrl'],record['source_url'])
        with self.assertRaises(ValueError):
            self.call('/api/recognition/task-evidence',{'task_id':'foreign-task'})


class MailHistoryTests(MailCase):
    def history(self, user="a"):
        status, batches = self.api("/recognition/batches", user=user)
        self.assertEqual(status, 200, batches)
        return batches

    def test_check_groups_all_batches_and_omits_quiet_and_duplicate_only_checks(self):
        aid, now = self.bind(), time.time()
        for uid, text in [(100, "填写学籍表"), (101, "天文讲座通知"), (102, "无事项")]:
            self.box.put(uid, now, text)
        started = now + 3600
        self.check(aid, started)
        first = self.history()
        self.assertEqual(len(first), 3)
        self.assertEqual(len({b["importId"] for b in first}), 1)
        self.assertEqual({b["importedAt"] for b in first}, {mail_store.timestamp(started)})
        for batch in first:
            self.assertEqual(batch["importKind"], "mail")
            self.assertEqual(batch["importMail"], dict(accountId=aid, address="Student@pku.edu.cn", run="check", unbound=False))
        self.assertCountEqual([t["content_type"] for t in self.tasks()], ["task", "notice"])
        for uid, text in [(103, "无事项"), (104, "过期申请"), (105, "填写学籍表")]:
            self.box.put(uid, started, text)
        self.check(aid, started + 3600)
        self.assertEqual(self.history(), first)
        self.box.put(106, started, "游泳课延期")
        self.check(aid, started + 7200)
        latest = [b for b in self.history() if b["importId"] != first[0]["importId"]]
        self.assertEqual(len(latest), 1)
        self.assertEqual(latest[0]["importedAt"], mail_store.timestamp(started + 7200))
        self.assertEqual(self.history("b"), [])

    def test_confirmed_rerun_and_late_missed_batches_share_one_archivable_trial(self):
        now = time.time()
        self.box.put(99, now, "填写课题申请")
        self.box.put(98, now, "期末考试安排通知")
        self.box.put(97, now, "参加机器人社见面会", sender="bot@github.com")
        aid = self.bind()
        url = f"/mail/accounts/{aid}/trial"
        mail_trial.run(self.path, aid, app.ApiError)
        self.assertEqual(self.history(), [])
        self.assertEqual(self.api(url + "/rerun", {})[0], 202)
        mail_trial.run(self.path, aid, app.ApiError)
        trial = self.api(url)[1]
        self.assertEqual(trial["run"], 2)
        body = dict(add_item_ids=[item["item_id"] for item in trial["items"]],
                    missed_mail_ids=[item["mail_id"] for item in trial["unextracted"]])
        status, decision = self.api(url + "/decision", body)
        self.assertEqual(status, 200, decision)
        self.assertEqual(self.api(url + "/decision", body), (200, decision))
        first = self.history()
        self.assertEqual(len(first), 2)
        self.assertTrue(all(b["request"]["request_id"].endswith(":trial:2") for b in first))
        self.assertEqual(len({b["importId"] for b in first}), 1)
        self.assertTrue(all(b["importedAt"] == decision["decision"]["decided_at"] for b in first))
        self.assertTrue(all(b["importMail"]["run"] == "trial" for b in first))
        archive = "/recognition/imports/archive"
        member = first[0]["request"]["request_id"]
        self.assertEqual(self.api(archive, dict(request_ids=[member]), user="b")[0], 404)
        self.assertEqual(self.api(archive, dict(request_ids=[member, "missing"]))[0], 404)
        self.assertEqual(self.history(), first)
        self.assertEqual(self.api(archive, dict(request_ids=[member])), (200, []))
        mail_trial.force_missed(self.path, aid, app.ApiError)
        self.assertEqual(self.history(), [])
        self.assertEqual(len(self.tasks()), 3)
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM mail_import_members WHERE import_id=?",
                                        (first[0]["importId"],)).fetchone()[0], 3)
        self.assertTrue(self.api("/recognition/task-evidence", {"task_id": decision["added_task_ids"][0]})[1]["evidence"])

    def test_skip_then_unbind_and_rebind_do_not_publish_the_preview_or_reassign_history(self):
        aid, now = self.bind(), time.time()
        self.box.put(99, now, "迎新试跑")
        self.box.put(100, now, "上交实验报告")
        mail_trial.run(self.path, aid, app.ApiError)
        self.assertEqual(self.api(f"/mail/accounts/{aid}/trial/decision",
                                  dict(add_item_ids=[], missed_mail_ids=[], skipped=True))[0], 200)
        self.assertEqual(self.history(), [])
        self.check(aid, now + 3600)
        first = self.history()[0]
        self.assertEqual(self.api(f"/mail/accounts/{aid}/remove", {})[0], 200)
        self.box.messages.clear()
        new = self.bind()
        self.box.put(101, now, "校运会通知")
        self.check(new, now + 7200)
        app.initialize(recover=False)
        rows = {b["importMail"]["accountId"]: b for b in self.history()}
        self.assertEqual(set(rows), {aid, new})
        self.assertEqual(rows[aid], dict(first, importMail=dict(first["importMail"], unbound=True)))
        self.assertEqual(rows[new]["importMail"], dict(accountId=new, address="Student@pku.edu.cn", run="check", unbound=False))

    def test_error_only_check_survives_a_later_success_for_the_same_message(self):
        aid, now = self.bind(), time.time()
        self.box.put(100, now, "提交证明")
        self.model.side_effect = app.ApiError(502, "synthetic provider detail")
        self.check(aid, now)
        error, = self.history()
        self.assertEqual(error["result"]["status"], "failed")
        self.assertTrue(error["result"]["errors"])
        self.assertNotIn("synthetic provider detail", json.dumps(error))
        recognition.validate_result(error["request"], error["result"])
        self.assertEqual(self.api("/recognition/retry", error["request"])[0], 409)
        self.model.side_effect = model_result
        self.check(aid, now + 3600)
        groups = {b["importId"]: b for b in self.history()}
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[error["importId"]], error)
        self.assertEqual(self.api("/recognition/imports/archive", dict(request_ids=[error["request"]["request_id"]]))[0], 200)
        self.assertEqual([b["result"]["status"] for b in self.history()], ["success"])
        self.assertEqual(len(self.tasks()), 1)

    def test_partial_trial_groups_a_model_exception_and_recovers_the_event_in_the_same_run(self):
        now = time.time()
        self.box.put(99, now, "归还录音设备")
        self.box.put(98, now, "展厅开放通知")
        aid = self.bind()
        url = f"/mail/accounts/{aid}/trial"

        def offline(request, error, **options):
            if request["records"][0]["text"] == "展厅开放通知":
                raise error(503, "private provider response")
            return model_result(request, error, **options)

        self.model.side_effect = offline
        mail_trial.run(self.path, aid, app.ApiError)
        trial = self.api(url)[1]
        item, = trial["items"]
        failed, = trial["unextracted"]
        self.assertEqual((trial["state"], failed["reason"]), ("ready", "failed"))
        self.assertEqual(self.history(), [])
        status, receipt = self.api(url + "/decision", dict(add_item_ids=[item["item_id"]], missed_mail_ids=[failed["mail_id"]]))
        self.assertEqual(status, 200, receipt)
        before = self.history()
        self.assertCountEqual([b["result"]["status"] for b in before], ["success", "failed"])
        self.assertNotIn("private provider response", json.dumps(before))
        group, = {b["importId"] for b in before}

        def recovered(request, error, **options):
            result = model_result(request, error, **options)
            result["tasks"][0]["valid_until"] = "2038-06-18T07:45:00Z"
            return result

        self.model.side_effect = recovered
        mail_trial.force_missed(self.path, aid, app.ApiError)
        after = self.history()
        self.assertEqual([b["result"]["status"] for b in after], ["success", "success"])
        self.assertEqual({(b["importId"], b["importedAt"]) for b in after}, {(group, receipt["decision"]["decided_at"])})
        notice = next(t for t in self.tasks() if t["title"] == "展厅开放通知")
        self.assertIsNone(notice["due"])
        self.assertEqual(notice["eventAt"], dict(date="2038-06-18", time="15:45", precision="datetime"))
        self.assertEqual(notice["mailOrigin"]["accountId"], aid)

    def test_confirmation_with_only_a_missed_message_keeps_its_time_through_recovery(self):
        self.box.put(99, time.time(), "填写回执", sender="bot@github.com")
        aid = self.bind()
        url = f"/mail/accounts/{aid}/trial"
        mail_trial.run(self.path, aid, app.ApiError)
        mid = self.api(url)[1]["unextracted"][0]["mail_id"]
        _, receipt = self.api(url+"/decision", dict(add_item_ids=[], missed_mail_ids=[mid]))
        initial, = self.history()
        self.assertEqual(initial["importedAt"], receipt["decision"]["decided_at"])
        self.model.side_effect = app.ApiError(503, "合成模型不可用")
        mail_trial.force_missed(self.path, aid, app.ApiError)
        failure, = self.history()
        self.assertEqual(failure["result"]["status"], "failed")
        self.model.side_effect = model_result
        with app.connection() as db:
            db.execute("UPDATE mail_trial_messages SET retry_at=0 WHERE mail_id=?", (mid,))
        mail_trial.force_missed(self.path, aid, app.ApiError)
        success, = self.history()
        self.assertEqual(success["result"]["status"], "success")
        for batch in (failure, success):
            self.assertEqual((batch["importId"], batch["importedAt"]), (initial["importId"], initial["importedAt"]))

    def test_large_legacy_group_archives_in_one_call(self):
        user, group = "a", "mail:legacy:old"
        ids = [f"mail:old-{i}" for i in range(1001)]
        with app.connection() as db:
            mail_history.save_run(db, dict(user_id=user, account_id="old", address="old@example.test"),
                                  group, "legacy", "2026-12-10T06:00:00Z", unbound=True)
            db.executemany("INSERT INTO mail_import_members(user_id,request_id,import_id) VALUES(?,?,?)",
                           ((user, rid, group) for rid in ids))
        path = "/recognition/imports/archive"
        self.assertEqual(self.api(path, dict(request_ids=ids + ["foreign"]))[0], 400)
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT archived FROM mail_import_runs").fetchone()[0], 0)
        self.assertEqual(self.api(path, dict(request_ids=ids)), (200, []))
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT archived FROM mail_import_runs").fetchone()[0], 1)

    def test_upgrade_recovers_known_check_and_trial_and_groups_remaining_batches_by_binding(self):
        aid, now = self.bind(), time.time()
        self.box.put(99, now, "试跑作业")
        mail_trial.run(self.path, aid, app.ApiError)
        url = f"/mail/accounts/{aid}/trial"
        item = self.api(url)[1]["items"][0]
        _, decision = self.api(url + "/decision", dict(add_item_ids=[item["item_id"]], missed_mail_ids=[]))
        for uid, text in [(100, "图书归还"), (101, "周末参观")]:
            self.box.put(uid, now, text)
        self.check(aid, now + 3600)
        for uid, text in [(102, "足球联赛"), (103, "北极科考通知")]:
            self.box.put(uid, now, text)
        self.check(aid, now + 7200)
        other = self.bind(address="Other@pku.edu.cn")
        self.box.messages.clear()
        for uid, text in enumerate(["领取证件", "报名篮球赛", "教室变更通知", "参加读书会"], start=100):
            self.box.put(uid, now, text, mid=f"<other-{uid}@example.test>")
        self.check(other, now + 4000)
        self.assertEqual(self.api(f"/mail/accounts/{other}/remove", {})[0], 200)
        # Reproduce an on-disk pre-upgrade database, retaining all original
        # mail, task and recognition tables. One old receipt was already archived.
        with app.connection() as db:
            db.execute("DROP TABLE mail_import_runs")
            db.execute("DROP TABLE mail_import_members")
            db.execute("DROP TABLE import_history_migrations")
            # The latest check has no new tasks. One batch really updated a
            # task, which alone makes this check worth retaining.
            db.execute("UPDATE mail_messages SET tasks=0,notices=0 WHERE account_id=? AND uid IN (102,103)", (aid,))
            db.execute("""UPDATE recognition_candidates SET resolution=? WHERE user_id='a' AND request_id=(
                SELECT 'mail:' || mail_id || ':v2' FROM mail_messages WHERE account_id=? AND uid=102)""",
                (json.dumps(dict(action="update")), aid))
            db.execute("""UPDATE recognition_import_records SET archived=1 WHERE request_id=(
                SELECT 'mail:' || mail_id || ':v2' FROM mail_messages WHERE account_id=? AND uid=103)""", (other,))
        app.initialize(recover=False)
        history = self.history()
        grouped = {}
        for batch in history:
            key = batch["importMail"]["accountId"], batch["importMail"]["run"]
            grouped.setdefault(key, []).append(batch)
        self.assertEqual({k: len(v) for k, v in grouped.items()},
                         {(aid, "trial"): 1, (aid, "check"): 2, (aid, "legacy"): 2, (other, "legacy"): 3})
        self.assertTrue(all(len({b["importId"] for b in rows}) == 1 for rows in grouped.values()))
        self.assertEqual(grouped[aid, "trial"][0]["importedAt"], decision["decision"]["decided_at"])
        self.assertEqual(grouped[aid, "check"][0]["importedAt"], mail_store.timestamp(now + 7200))
        self.assertTrue(all(b["importMail"]["unbound"] for b in grouped[other, "legacy"]))
        self.assertEqual(grouped[other, "legacy"][0]["importMail"]["address"], "Other@pku.edu.cn")
        app.initialize(recover=False)
        self.assertEqual(self.history(), history)
