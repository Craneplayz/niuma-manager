import json
import os
import time
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib.request import Request, urlopen

import app
import mail_admin
import mail_tasks
import mail_trial
import push_reminders as push
import usage
from test_mail_import import MailCase, model_result


class FeedbackTests(MailCase):
    def version(self):
        with app.connection() as db:
            return db.execute("SELECT version FROM workspace WHERE user_id='a' AND name='tasks'").fetchone()[0]

    def save(self, tasks):
        status, result = self.api("/data/tasks", dict(value=tasks, version=self.version()), "PUT")
        self.assertEqual(status, 200, result)

    def delete(self, *ids):
        status, result = self.api("/data/tasks", dict(ids=ids, version=self.version()), "DELETE")
        self.assertEqual(status, 200, result)

    def events(self, event):
        with app.connection() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT metadata FROM usage_events WHERE event=? ORDER BY rowid", (event,))]

    def test_R38_R39_task_and_notice_feedback_edits_keep_recycle_and_permanent_delete(self):
        aid, now = self.bind(), time.time()
        for n, title in enumerate(("核对。交报告", "核对讲座通知", "数学核对项目", "排期核对实践", "普通任务"), 100):
            self.box.put(n, now, title, subject="private-subject", sender="Secret Name <Private@dept.edu.cn>")
        self.check(aid)
        tasks = self.tasks()
        self.assertEqual(len(tasks), 5)
        original_ids = [t["id"] for t in tasks]
        added = self.events("mail_item_added")
        self.assertEqual(len(added), 5)
        self.assertEqual(added[1], dict(account_id=aid, flagged=True, sender_domain="dept.edu.cn",
                                        category="talk", content_type="notice"))
        tasks[0].pop("reviewPending")
        tasks[1]["status"] = "completed"
        tasks[2].update(title="另一个私密标题", course="私密课程", due=dict(date="2030-01-01", precision="date"))
        tasks[3]["plans"] = [dict(id="p", title="私密计划", startAt="2030-01-01T08:00:00+08:00",
                                  endAt="2030-01-01T09:00:00+08:00")]
        self.save(tasks)
        self.save(tasks)
        self.assertEqual([m["via"] for m in self.events("mail_item_kept")], ["explicit","complete","edit","schedule"])
        self.assertEqual(self.events("mail_item_edited"), [dict(account_id=aid, sender_domain="dept.edu.cn",
                              category="course_work", fields=["title","due","course"])])
        tasks[2].pop("reviewPending")
        self.save(tasks)
        self.assertEqual(len(self.events("mail_item_kept")), 4)
        tasks[1]["recycleBin"] = {"status": "completed"}
        self.save(tasks)
        self.delete(original_ids[1], original_ids[4])
        deleted = self.events("mail_item_deleted")
        self.assertEqual([m["flagged"] for m in deleted], [True, False])
        with app.connection() as db:
            events = list(db.execute("SELECT * FROM usage_events WHERE event GLOB 'mail_*'"))
            self.assertEqual({r["actor"] for r in events}, {usage.actor("a")})
            allowed = {"account_id","sender_domain","category","reason","flagged","via","fields","content_type"}
            for row in events:
                self.assertLessEqual(set(json.loads(row["metadata"])), allowed)
            data = json.dumps([tuple(r) for r in events], ensure_ascii=False)
        for private in ("private-subject", "Private@", "Secret Name", "私密", "普通任务", *original_ids):
            self.assertNotIn(private, data)

    def test_R38_R39_R42_R43_trial_feedback_rollback_unbind_and_account_reset(self):
        self.box.put(98, time.time(), "已确认试跑内容")
        aid, other = self.bind(), self.bind("b")
        mail_trial.run(self.path, aid, app.ApiError)
        url = f"/mail/accounts/{aid}/trial"
        selected = self.api(url)[1]["items"][0]["item_id"]
        values = dict(add_item_ids=[selected], missed_mail_ids=[])
        with patch.object(mail_trial.PublishPlan, "record_trial_counts", side_effect=RuntimeError("test rollback")):
            self.assertGreaterEqual(self.api(url + "/decision", values)[0], 400)
        self.assertEqual(self.events("mail_item_added"), [])
        for _ in range(2):
            self.assertEqual(self.api(url + "/decision", values)[0], 200)
        self.assertEqual(len(self.events("mail_item_added")), 1)
        self.assertFalse(self.events("mail_item_added")[0]["flagged"])
        self.assertEqual(self.api(f"/mail/accounts/{aid}/remove", {}), (200, {"removed": True, "trashed": 0}))
        self.delete(self.tasks()[0]["id"])
        self.assertEqual(len(self.events("mail_item_deleted")), 1)
        self.box.put(100, time.time(), "他人任务")
        self.check(other)
        with app.connection() as db:
            app.environment_tools().reset(db, "a", self.path, app.ApiError)
            for table, key, owner in (("mail_feedback_items", "user_id", "a"), ("usage_events", "actor", usage.actor("a"))):
                self.assertIsNone(db.execute(f"SELECT 1 FROM {table} WHERE {key}=?", (owner,)).fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM mail_feedback_items WHERE user_id='b'").fetchone()[0], 1)
        self.assertEqual([m["account_id"] for m in self.events("mail_item_added")], [other])

    def test_R19_R40_R41_distinct_flagged_items_exact_sender_keep_resets_and_ignore_affects_future(self):
        aid, now = self.bind(), time.time()
        sender = "Teacher@dept.edu.cn"
        labels = ("甲甲甲", "乙乙乙", "丙丙丙", "丁丁丁", "戊戊戊", "己己己", "庚庚庚", "辛辛辛")
        for n, label in enumerate(labels):
            self.box.put(100+n, now, label + "核对", sender="teacher@dept.edu.cn" if n == 2 else sender)
        self.check(aid)
        tasks = self.tasks()
        self.assertEqual(len(tasks), 8)
        self.delete(tasks[0]["id"], tasks[1]["id"], tasks[2]["id"])
        self.assertFalse(self.api("/mail/ignored-senders")[1]["senders"])
        remaining = self.tasks()
        remaining[0].pop("reviewPending")
        self.save(remaining)
        # Undo and repeat a trash action on one item. Only distinct items can form the streak.
        remaining[1]["recycleBin"] = {"status": "not_started"}
        self.save(remaining)
        remaining[1].pop("recycleBin")
        self.save(remaining)
        self.delete(remaining[1]["id"], remaining[2]["id"])
        self.assertFalse(self.api("/mail/ignored-senders")[1]["senders"])
        self.delete(remaining[3]["id"])
        data = self.api("/mail/ignored-senders")[1]
        self.assertEqual(set(data), {"owner","contract_version","senders"})
        self.assertEqual(len(data["senders"]), 1)
        entry = data["senders"][0]
        self.assertEqual(set(entry), {"account_id","sender_address","source","created_at"})
        self.assertEqual((entry["account_id"], entry["source"], entry["sender_address"]), (aid, "learned", sender))
        addr = dict(account_id=aid, sender_address=sender)
        self.assertEqual(self.api("/mail/ignored-senders", addr)[1]["source"], "manual")
        orig_calls = self.model.call_count
        self.box.put(109, now, "过滤的来信", sender=sender)
        self.check(aid)
        self.assertEqual(self.model.call_count, orig_calls)
        self.assertNotIn(109, self.box.body_reads)
        self.assertEqual(self.api("/mail/ignored-senders/remove", addr), (200, {"removed":True}))
        self.box.put(110, now, "解除后的新消息", sender=sender)
        self.check(aid)
        self.assertEqual(self.model.call_count, orig_calls+1)
        self.assertNotIn(109, self.box.body_reads)
        self.assertFalse(self.api("/mail/ignored-senders")[1]["senders"])

    def test_R6_R41_R42_A9_ignore_contract_validation_cross_account_and_rebind(self):
        aid, other = self.bind(), self.bind("b")
        addr = dict(account_id=aid, sender_address="Lectures@EXAMPLE.edu.cn")
        code, entry = self.api("/mail/ignored-senders", addr)
        self.assertEqual((code, entry["source"], entry["sender_address"]), (200,"manual","Lectures@example.edu.cn"))
        self.assertEqual(self.api("/mail/ignored-senders", addr), (200,entry))
        self.assertEqual(self.api("/mail/ignored-senders", user="b")[1], {"owner":"b","contract_version":"mail-import/0.2","senders":[]})
        for route in ("/mail/ignored-senders","/mail/ignored-senders/remove"):
            self.assertEqual(self.api(route, addr, user="b")[1]["error"],
                             dict(code="not_found", message="邮箱资源不存在", retryable=False))
            self.assertEqual(self.api(route, {"account_id":other, "sender_address":"x@y.z"})[0], 404)
            for invalid in (42, "", "not an address", "multiple@example.org, other@example.org"):
                self.assertEqual(self.api(route, dict(addr, sender_address=invalid))[1]["error"]["code"], "invalid_request")
        self.assertEqual(self.api(f"/mail/accounts/{aid}/remove", {})[0], 200)
        self.bind()
        self.assertFalse(self.api("/mail/ignored-senders")[1]["senders"])

    def test_R45_A9_admin_aggregates_days_and_privacy(self):
        aid, now = self.bind(), time.time()
        self.box.put(100, now, "私密作业核对")
        self.box.put(101, now, "私密作业核对", subject="重复")
        self.box.put(102, now, "原文不得展示", subject="自动回复")
        self.box.put(103, now, "无事项")
        self.check(aid)
        task = self.tasks()[0]
        self.save([dict(task, reviewPending=False)])
        self.delete(task["id"])
        with app.connection() as db:
            usage.record(db, "a", "mail_sender_learned", now=datetime.now(usage.TZ)-timedelta(days=3),
                         metadata={"account_id":aid})
        route = "/admin/mail-stats"
        self.assertEqual(self.api(route, user="a")[0], 403)
        self.assertEqual(self.api(route, user="missing")[0], 401)
        status, result = self.api(route, user="admin")
        self.assertEqual(status, 200, result)
        self.assertEqual(set(result), {"contract_version","range","accounts","mails","items","trials","learned_ignores","model_calls"})
        self.assertEqual(result["contract_version"], "mail-import/0.2")
        self.assertEqual(set(result["range"]), {"from","to"})
        start, end = (datetime.fromisoformat(result["range"][k].replace("Z","+00:00")) for k in ("from","to"))
        self.assertEqual((end-start, start.utcoffset()), (timedelta(days=14), timedelta()))
        self.assertEqual(result["accounts"], dict(bound=1, active=1, paused_auth=0, paused_volume=0))
        self.assertEqual(result["mails"], dict(processed=4, by_reason=dict(dict.fromkeys(mail_admin.REASONS, 0),
                             has_items=2, auto_reply=1, no_items=1)))
        self.assertEqual(result["items"], dict(added=1,flagged=1,kept=1,deleted_flagged=0,deleted_unflagged=1,duplicates_skipped=1))
        self.assertEqual((result["learned_ignores"], result["model_calls"]), (1,3))
        self.assertEqual(self.api(route+"?days=1", user="admin")[1]["learned_ignores"], 0)
        for value in ("0","-1","bad",""):
            self.assertEqual(self.api(route+"?days="+value, user="admin")[1]["error"]["code"], "invalid_request")
        for secret in ("私密", "example", "dept.edu", aid, "@"):
            self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))

    def test_R46_A9_debug_most_recent_200_owner_only_production_404(self):
        aid, end = self.bind(), time.time()
        for n in range(205):
            self.box.put(100+n, end+n, "不读的正文", subject=f"自动回复 {n}")
        self.check(aid)
        path = f"/mail/accounts/{aid}/debug/recent"
        for other in ("b", "admin"):
            self.assertEqual(self.api(path, user=other)[0], 404)
        for env in ("test", "development"):
            with patch.dict(os.environ, NIUMA_ENVIRONMENT=env):
                code, value = self.api(path)
            self.assertEqual((code, set(value)), (200, {"owner","messages"}))
            messages = value["messages"]
            self.assertEqual([m["subject"] for m in messages], [f"自动回复 {n}" for n in range(204,4,-1)])
            for n, msg in enumerate(messages):
                self.assertEqual(msg, dict(subject=f"自动回复 {204-n}", sender_address="Teacher@dept.edu.cn",
                    received_at=mail_admin.timestamp(end+204-n), reason="auto_reply", attempts=0))
        with patch.dict(os.environ, NIUMA_ENVIRONMENT="production"):
            self.assertEqual(self.api(path)[0], 404)
            self.box.put(305, end+205, "生产隐私", subject="自动回复 205")
            self.check(aid)
        with app.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM mail_debug WHERE subject='自动回复 205'").fetchone())

    def test_R38_R40_replayed_delta_and_bulk_dont_duplicate_feedback_and_preexisting_tasks_still_count(self):
        aid = self.bind()
        self.box.put(100, time.time(), "课程实验核对")
        self.box.put(101, time.time(), "社会实践核对")
        self.check(aid)
        first, second = self.tasks()
        with app.connection() as db:
            # Simulate an M1/M2 workspace: original published evidence exists, feedback rows do not.
            db.execute("DELETE FROM mail_feedback_items WHERE user_id='a' AND task_id=?", (first["id"],))
        op = dict(id="mail-edit-delta-001", owner="a", intent=dict(kind="status", id=first["id"]))
        change = dict(first, status="completed")
        delta = dict(version=self.version(), operation=op, changes=[change])
        for _ in range(2):
            self.assertEqual(self.api("/tasks/delta", delta, "PUT")[0], 200)
        self.assertEqual([m["via"] for m in self.events("mail_item_kept")], ["complete"])
        import task_bulk
        intent = dict(kind="bulk", action="trash", tasks=[dict(id=second["id"], expected=task_bulk.snapshot(second))],
                      candidates=[], workspaceGeneration=0, deletedAt="2026-12-09T09:00:00Z")
        body = dict(version=self.version(), operation=dict(id="mail-bulk-trash-001",owner="a",intent=intent))
        for _ in range(2):
            code, result = self.api("/tasks/bulk", body)
            self.assertEqual(code, 200, result)
        self.assertEqual([m["flagged"] for m in self.events("mail_item_deleted")], [True])
        self.assertEqual(self.events("mail_item_edited"), [])

    def test_R1_R6_R7_R8_R9_R16_R17_R24_R35_R36_R41_R45_R46_all_routes_require_session_and_exact_envelopes(self):
        aid, base = self.bind(), "/mail/accounts"
        mine = base + "/" + aid
        self.assertEqual(self.api(base)[1].keys(), {"owner","contract_version","limit","accounts"})
        self.assertEqual(self.api(base)[1]["limit"], 5)
        self.assertEqual(self.api("/mail/providers")[1].keys(), {"owner","contract_version","consent_version","providers"})
        self.assertEqual(self.api("/mail/types")[1].keys(), {"owner","contract_version","types"})
        for route in ("/mail/providers", "/mail/types"):
            self.assertEqual(self.api(route, user="b"), (200, dict(self.api(route)[1], owner="b")))
        ref = self.api(base)[1]["accounts"][0]
        for route, body, method in (("credentials", {"password":"replacement"}, "POST"), ("resume", {}, "POST")):
            self.assertEqual(self.api(mine+"/"+route, body, method), (200,ref))
        self.assertEqual(self.api(base, user="b")[1], dict(owner="b",contract_version="mail-import/0.2",limit=5,accounts=[]))
        routes = [
            ("/mail/providers",None,"GET"), ("/mail/types",None,"GET"), (base,None,"GET"), (base,self.binding(),"POST"),
            (mine+"/credentials",{"password":"new"},"POST"),("/mail/profile",{}, "PUT"),
            ("/mail/profile",None,"GET"),(mine+"/trial/rerun",{},"POST"),
            (mine+"/resume",{},"POST"), (mine+"/remove",{},"POST"), (mine+"/trial",None,"GET"),
            (mine+"/trial/decision",{"add_item_ids":[],"missed_mail_ids":[]},"POST"),
            ("/mail/ignored-senders",None,"GET"), ("/mail/ignored-senders",dict(account_id=aid,sender_address="x@dept.edu"),"POST"),
            ("/mail/ignored-senders/remove",dict(account_id=aid,sender_address="x@dept.edu"),"POST"),
            ("/admin/mail-stats",None,"GET"), (mine+"/debug/recent",None,"GET")]
        self.assertEqual(len(routes), 17)
        for route, body, method in routes:
            with self.subTest(route=route, method=method):
                self.assertEqual(self.api(route+"?owner=b", body, method), (409, {"error":"账号已切换，请刷新页面"}))
                self.assertEqual(self.api(route,body,method,user="no-session"), (401,{"error":"登录已失效，请重新登录"}))
                if method != "GET":
                    self.assertEqual(self.api(route,body,method,origin="https://untrusted.example"), (403,{"error":"不允许的请求来源"}))
                if route.startswith(mine+"/") or route.startswith("/mail/ignored-senders") and body:
                    self.assertEqual(self.api(route,body,method,user="b"),
                                     (404,{"error":dict(code="not_found",message="邮箱资源不存在",retryable=False)}))
        with patch.object(app.mail_api.mail_sync, "session", side_effect=app.mail_store.MailError("imap_unreachable")):
            self.check(aid)
        error = self.api(base)[1]["accounts"][0]["last_error"]
        self.assertEqual(set(error), {"code","message","at","persistent"})
        self.assertEqual((error["code"],error["persistent"]), ("imap_unreachable",False))
        self.assertEqual(datetime.fromisoformat(error["at"].replace("Z","+00:00")).utcoffset(), timedelta())

    def test_R31_one_urgent_summary_per_device_uses_existing_push_tickets(self):
        aid = self.bind()
        now = datetime.now(mail_tasks.BEIJING).replace(second=0, microsecond=0) + timedelta(minutes=1)
        stamp = now.timestamp()
        config = ("private", "public", "subject")
        self.enable(patch.object(push.web_push, "configuration", return_value=config))
        self.enable(patch.object(push.web_push, "allowed", side_effect=lambda uid: uid == "a"))
        with app.connection() as db:
            for name, owner, expires, key in (("one","a",None,"public"), ("two","a",None,"public"),
                    ("expired","a",stamp-1,"public"), ("old","a",None,"wrong"), ("other","b",None,"public")):
                db.execute("""INSERT INTO push_devices(id,user_id,browser_key,endpoint,subscription,vapid_key,label,bound_at,expires)
                    VALUES(?,?,?,?,?,?,?,?,?)""", (name,owner,push.digest(name.ljust(43,"X")),name,"{}",key,name,stamp-3600,expires))

        hours = {"数学报告":2, "实验申请":48, "教务通知":1, "一周期限":49, "已过时间":-1}
        def dated(req, error, **options):
            result = model_result(req, error, **options)
            card = result["tasks"][0]
            if card["title"] in hours:
                value = now + timedelta(hours=hours[card["title"]])
                card["deadline"].update(value=value.isoformat(), precision="datetime", status="explicit", kind="deadline", raw=card["title"])
                card["evidence"][0]["supports"].append("deadline")
            return result
        self.model.side_effect = dated
        for uid, title in enumerate((*hours, "不设期限", "数学报告"), 100):
            self.box.put(uid, stamp, title)
        self.check(aid, stamp)
        self.check(aid, stamp)
        with app.connection() as db:
            queued = db.execute("SELECT id,device_id,due_key FROM push_deliveries ORDER BY device_id").fetchall()
            self.assertEqual([r["device_id"] for r in queued], ["one","two"])
            self.assertEqual([json.loads(r["due_key"]) for r in queued], [dict(count=2, earliest=stamp+7200)] * 2)
            self.assertIsNone(push.settings(db, "a", push.digest("one".ljust(43,"X")), stamp)["test"])
        ticket = queued[0]["id"]
        with patch.object(push.web_push, "send", return_value=201) as send:
            self.assertTrue(push.deliver_one(self.path, config, stamp))
            self.assertIn(send.call_args.args[1], [r["id"] for r in queued])
            self.assertEqual(len(send.call_args.args[1]), 24)
        req = Request(self.base + "/push/receive", json.dumps(dict(id=ticket, stage="show")).encode(),
                      {"Content-Type":"application/json", "Cookie": app.runtime_environment.cookie_name()+"_push="+"one".ljust(43,"X")})
        with urlopen(req) as response:
            content = json.load(response)
        self.assertEqual(content, dict(title="邮件新增 2 项待办", body=f"最早 {now + timedelta(hours=2):%m-%d %H:%M} 截止（北京时间）"))
        with app.connection() as db:
            device = db.execute("SELECT * FROM push_devices WHERE id='one'").fetchone()
            test_id = push.queue(db, device, stamp, stamp+300)
            self.assertEqual(push.settings(db, "a", device["browser_key"], stamp)["test"], dict(id=test_id, state="queued"))
            push.expire_device(db, device, stamp)
            self.assertEqual(db.execute("SELECT ticket FROM push_expirations WHERE user_id='a'").fetchone()[0], test_id)
        # Disallowed user with a device. An eligible deadline must not enqueue a ticket.
        other = self.bind("b")
        self.check(other, stamp)
        with app.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM push_deliveries WHERE user_id='b'").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM mail_feedback_items WHERE urgent_due IS NOT NULL").fetchone())

    def test_R31_no_devices_no_trial_push_and_restart_flushes_committed_tasks_once(self):
        aid = self.bind()
        now = time.time()
        self.enable(patch.object(push.web_push, "configuration", return_value=("private","public","subject")))
        self.enable(patch.object(push.web_push, "allowed", return_value=True))
        def urgent(req, error, **kwargs):
            result = model_result(req, error, **kwargs)
            task = result["tasks"][0]
            task["deadline"].update(value=datetime.fromtimestamp(now+3600, mail_tasks.BEIJING).isoformat(), precision="datetime",
                                    status="explicit", kind="deadline", raw=task["title"])
            task["evidence"][0]["supports"].append("deadline")
            return result
        self.model.side_effect = urgent
        self.box.put(100, now, "没有设备的作业")
        self.check(aid, now)
        with app.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM push_deliveries").fetchone())
            db.execute("""INSERT INTO push_devices(id,user_id,browser_key,endpoint,subscription,vapid_key,label,bound_at)
                VALUES('d','a','key','endpoint','{}','public','synthetic',?)""", (now,))
        self.box.put(99, now, "试跑选中的项目")
        mail_trial.run(self.path, aid, app.ApiError)
        path = f"/mail/accounts/{aid}/trial"
        item = self.api(path)[1]["items"][0]["item_id"]
        self.assertEqual(self.api(path+"/decision", dict(add_item_ids=[item], missed_mail_ids=[]))[0], 200)
        self.box.put(101, now, "进程中断前提交的材料")
        with patch.object(push, "queue_mail_summary", side_effect=RuntimeError("synthetic exit")):
            with self.assertRaises(RuntimeError):
                self.check(aid, now)
        calls = self.model.call_count
        self.check(aid, now+10)
        self.check(aid, now+20)
        self.assertEqual(self.model.call_count, calls)
        with app.connection() as db:
            deliveries = db.execute("SELECT due_key FROM push_deliveries").fetchall()
            self.assertEqual([json.loads(r[0])["count"] for r in deliveries], [1])
