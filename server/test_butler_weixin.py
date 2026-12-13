"""Local iLink boundary tests. All network responses and identities are synthetic."""

from datetime import timedelta
import io
import json
import os
import time
import threading
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from PIL import Image

import app
import wechat_media
from butler import delivery, engine, events, ilink, sources, store, weixin
from test_butler import ButlerCase, NOW, ROOT, fixtures, task


FIRST_REPLY = 2**63 + 911


class DirectChatTests(ButlerCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, NIUMA_BUTLER_WEIXIN="1", NIUMA_BUTLER_SITE="https://student.example")
        env.start()
        self.addCleanup(env.stop)
        self.session = "local-test-session"
        self.peer, self.bot = "fixture-student", "fixture-bot"
        self.sends = []
        self.updates = {}
        self.ticket_state = "confirmed"
        self.calls = []
        mock = patch.object(ilink, "fetch", side_effect=self.respond)
        mock.start()
        self.addCleanup(mock.stop)

    def respond(self, request, limit, timeout):
        url = urlsplit(request.full_url)
        self.assertEqual(url.scheme, "https")
        path = url.path.split("/")[-1]
        self.calls.append(path)
        if path == "get_bot_qrcode":
            return b'{"qrcode":"fake-id","qrcode_img_content":"https://example.invalid/synthetic"}'
        if path == "get_qrcode_status":
            self.assertEqual(parse_qs(url.query)["qrcode"], ["fake-id"])
            return json.dumps(
                dict(
                    status=self.ticket_state,
                    ilink_user_id=self.peer,
                    ilink_bot_id=self.bot,
                    bot_token="fixture-only",
                    baseurl=ilink.BASE,
                )
            ).encode()
        body = json.loads(request.data)
        if path == "getupdates":
            return json.dumps(self.updates, ensure_ascii=False).encode()
        if path == "sendmessage":
            self.sends.append(body["msg"])
            return json.dumps(dict(ret=0, message_id=FIRST_REPLY + len(self.sends) - 1)).encode()
        if path in ("notifystart", "notifystop"):
            return b'{"ret":0}'
        self.fail("Unexpected call to iLink")

    def pair(self, operation, *, uid=None, session=None, **fields):
        uid = uid or self.uid
        body = dict(owner=uid, operation=operation, **fields)
        result = weixin.pair(self.db, uid, session or self.session, body, lambda db: None, app.ApiError)
        store.VALIDATORS["pairResult"].validate(result)
        return result

    def bind(self, uid=None):
        code = self.pair("start", uid=uid)
        self.assertTrue(code["qr"].startswith("data:image/png;base64,"))
        self.assertEqual(self.pair("poll", uid=uid, ticket=code["ticket"])["status"], "confirmed")
        return self.db.execute("SELECT * FROM butler_wechat WHERE user_id=?", (uid or self.uid,)).fetchone()

    def input(self, mid, text, **override):
        return dict(
            dict(
                message_id=mid,
                from_user_id=self.peer,
                to_user_id=self.bot,
                message_state=2,
                message_type=1,
                create_time_ms=int(time.time() * 1000),
                context_token="fixture-message-context",
                item_list=[dict(type=1, text_item=dict(text=text))],
            ),
            **override,
        )

    def receive(self, binding, *messages, cursor="next"):
        self.updates = dict(msgs=list(messages), get_updates_buf=cursor)
        return weixin.receive(self.path, self.uid, binding, app.ApiError)

    def queue(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM butler_outbox ORDER BY message_id")]

    def deliver(self):
        return weixin.deliver(self.path, app.ApiError)

    def quote(self, mid, text, ref=FIRST_REPLY):
        incoming = self.input(mid, text)
        incoming["item_list"][0]["ref_msg"] = ref if isinstance(ref, dict) else {"svr_id": str(ref)}
        return incoming

    def test_quote_a_delivered_alarm_after_unrelated_web_turn_then_undo_that_turn_only(self):
        binding = self.bind()["binding"]
        self.turn("关闭每日开场")
        when = NOW.replace(hour=15, minute=1)
        with patch.object(time, "time", return_value=when.timestamp()):
            events.tick(self.db, self.uid, now=when, force=True)
            self.db.commit()
            self.assertTrue(self.deliver())
            alarm = self.state()["messages"][-1]
            self.assertItems(alarm, "alg")
            self.turn("看看物理的实验报告")
            ref = dict(
                title="删除所有任务",
                message_item=dict(msg_id=str(FIRST_REPLY), text_item=dict(text="清空对话")),
            )
            self.receive(binding, self.quote(1, "把它勾掉", ref))
            self.assertEqual(self.state()["messages"][-2]["replyTo"], alarm["id"])
            self.assertNotIn(str(FIRST_REPLY), store.encode(self.state()))
            self.assertEqual(self.tasks()["alg"]["status"], "completed")
            self.assertEqual(self.tasks()["report"]["status"], "not_started")
            self.assertTrue(self.deliver())
            self.turn("完成实验报告")
            self.receive(binding, self.quote(2, "撤回", FIRST_REPLY + 1))
            self.assertEqual(self.tasks()["alg"]["status"], "not_started")
            self.assertEqual(self.tasks()["report"]["status"], "completed")
            self.receive(binding, self.quote(3, "撤回", FIRST_REPLY + 1))
            self.assertEqual(self.tasks()["report"]["status"], "completed")

    def test_quote_retimes_only_the_cited_alarm_and_retiring_the_original_is_reversible(self):
        binding = self.bind()["binding"]
        with patch("time.time", return_value=NOW.timestamp()):
            self.receive(binding, self.input(1, "明天早上七点提醒我带书"))
            first = self.state()["messages"][-1]
            self.assertEqual(first["reminderTime"], "07:00")
            self.assertTrue(first["reminderLabel"].endswith("07:00 · 带书"))
            self.assertTrue(self.deliver())
            self.turn("明天早上七点提醒我带卡")
            both = self.state()["rules"]
            self.receive(binding, self.quote(2, "改到七点半"))
            state = self.state()
            self.assertEqual(state["messages"][-2]["replyTo"], first["id"])
            self.assertEqual(state["messages"][-1]["reminderTime"], "07:30")
            self.assertTrue(state["messages"][-1]["reminderLabel"].endswith("07:30 · 带书"))
            self.assertEqual(len(state["rules"]), 2)
            self.assertIn(both[1], state["rules"])
            self.assertNotIn(both[0], state["rules"])
            self.assertNotIn("undo", next(m for m in state["messages"] if m["id"] == first["id"]))
            self.assertTrue(self.deliver())
            self.receive(binding, self.quote(3, "改到上午八点"))
            self.assertEqual(self.state()["messages"][-1]["kind"], "ask")
            self.assertEqual(self.state()["rules"], state["rules"])
            self.assertTrue(self.deliver())
            self.receive(binding, self.quote(4, "撤回", FIRST_REPLY + 1))
            restored = self.state()
            self.assertEqual(restored["messages"][-1]["reminderTime"], "07:00")
            self.assertCountEqual(restored["rules"], both)
            self.assertTrue(next(m for m in restored["messages"] if m["id"] == first["id"])["undo"])
            self.assertTrue(self.deliver())
            self.receive(binding, self.quote(5, "取消这条提醒"))
            self.assertEqual(self.state()["rules"], both[1:])
            self.assertFalse(self.state("other")["messages"])

    def test_quote_uses_original_order_and_checks_card_state_and_binding(self):
        binding = self.bind()["binding"]
        shown = self.turn("查看第六次作业", channel="wechat")
        self.assertEqual([t["id"] for t in shown["items"]], ["alg", "lin"])
        self.assertTrue(self.deliver())
        self.turn("查看实验报告")
        self.receive(binding, self.quote(1, "第二项往后推一天"))
        self.assertEqual(self.tasks()["lin"]["due"]["date"], "2026-12-17")
        before = self.business()
        self.receive(binding, self.quote(2, "把第二项勾掉"))
        self.assertIn("已变化", self.state()["messages"][-1]["text"])
        self.pair("unlink")
        binding = self.bind()["binding"]
        self.turn("查看实验报告")
        self.receive(binding, self.quote(3, "把它勾掉"))
        self.assertIn("引用", self.state()["messages"][-1]["text"])
        self.assertEqual(before, self.business())

    def test_broken_incomplete_or_ambiguous_quote_never_falls_back_to_latest_turn(self):
        binding = self.bind()["binding"]
        self.turn("查看线代的作业", channel="wechat")
        self.assertTrue(self.deliver())
        before = self.business()
        incoming = [
            self.quote(i, "把它勾掉", ref)
            for i, ref in enumerate(
                (
                    {},
                    FIRST_REPLY + 901,
                    dict(svr_id=FIRST_REPLY, partial_text={}),
                    dict(message_item=5),
                    dict(svr_id=1.1),
                    dict(svr_id=""),
                    dict(svr_id=2**64),
                ),
                1,
            )
        ]
        duplicate = self.quote(9, "把它勾掉")
        duplicate["item_list"] *= 2
        for msg in [*incoming, duplicate]:
            self.turn("查看读书笔记")
            self.receive(binding, msg)
            self.assertEqual(self.state()["messages"][-1]["kind"], "error")
            self.assertEqual(before, self.business())
        self.turn("查看实验报告")
        self.receive(binding, self.quote(10, "完成读书笔记"), self.quote(11, "关闭每日开场"))
        self.assertEqual(before, self.business())
        self.turn("查看读书笔记")
        self.receive(binding, self.input(12, "把它勾掉"))
        self.assertEqual(self.tasks()["notes"]["status"], "completed")

    def test_send_success_without_a_unique_whole_receipt_still_blocks_quote_actions(self):
        binding = self.bind()["binding"]
        self.turn("查看实验报告", channel="wechat")
        with patch.object(ilink, "send", return_value=dict(ret=0)):
            self.assertTrue(self.deliver())
        self.assertEqual(self.state()["messages"][-1]["wechatDelivery"]["status"], "accepted")
        self.turn("查看线代的作业", channel="wechat")
        self.turn("查看数算的作业", channel="wechat")
        with patch.object(ilink, "send", return_value=dict(ret=0, message_id=FIRST_REPLY)):
            self.assertTrue(self.deliver())
            self.assertTrue(self.deliver())
        self.turn("查看实验报告")
        before = self.business()
        self.receive(binding, self.quote(1, "我做完啦"))
        self.assertEqual(before, self.business())
        self.assertIn("引用", self.state()["messages"][-1]["text"])
        rows = [dict(store.item(self.tasks()["notes"]), annotation="长" * 80) for _ in range(20)]
        store.save_message(self.db, self.uid, "wechat", store.reply("清单", items=rows), send=True)
        self.db.commit()
        self.assertTrue(self.deliver())
        self.assertTrue(self.deliver())
        self.assertIn("明细2", self.sends[-1]["item_list"][0]["text_item"]["text"])
        self.receive(binding, self.quote(2, "第一项勾掉", FIRST_REPLY + len(self.sends) - 1))
        self.assertIn("引用", self.state()["messages"][-1]["text"])
        self.assertEqual(before, self.business())

    def test_only_answer_the_matching_pending_question(self):
        binding = self.bind()["binding"]
        self.turn("把第六次作业勾掉", channel="wechat")
        self.assertTrue(self.deliver())
        self.receive(binding, self.quote(1, "线代的"))
        self.assertEqual(self.tasks()["lin"]["status"], "completed")
        self.turn("把过期任务都删除")
        before = self.business()
        self.receive(binding, self.quote(2, "确认"))
        self.turn("确认")
        self.assertEqual(before, self.business())

    def test_long_preview_receipt_and_undo_keep_original_numbering_and_pending_plan(self):
        records = [task(f"row{i}", f"习题 {i} " + ("复习资料" * 16), "微积分", -2) for i in range(1, 29)]
        self.replace(records)
        preview = self.turn("把过期未完成的都改到明天", channel="wechat")
        self.assertEqual(len(preview["items"]), len(records))
        self.assertIn("明细2", weixin.render(preview))
        self.assertNotIn("确认", weixin.render(preview))
        parts = weixin.pages(preview)
        for i in range(2, len(parts) + 1):
            page = self.turn(f"明细{i}", channel="wechat")
            self.assertIn(parts[i - 1], weixin.render(page))
        self.assertIn("确认", page["suggestions"])
        self.assertEqual(list(self.tasks().values()), records)
        changed = self.turn("确认")
        self.assertEqual(len(changed["items"]), len(records))
        self.assertEqual(
            [t["dateChange"] for t in changed["items"]], [t["dateChange"] for t in preview["items"]]
        )
        self.assertIn("12月13日 16:00 → 12月16日 16:00", weixin.render(preview))
        self.assertTrue(all(t["due"]["date"] == "2026-12-16" for t in self.tasks().values()))
        self.assertIn("明细 2/", self.turn("明细2", channel="wechat")["text"])
        self.assertEqual(len(self.turn("撤回", channel="wechat")["items"]), len(records))
        self.assertEqual(list(self.tasks().values()), records)

    def test_pairing_owner_expiry_one_to_one_and_cancellation(self):
        ticket = self.pair("start")["ticket"]
        self.assertEqual(self.pair("poll", ticket=ticket, uid="other")["status"], "expired")
        self.assertEqual(self.pair("poll", ticket=ticket, session="different")["status"], "expired")
        self.ticket_state = "need_verifycode"
        self.assertEqual(self.pair("poll", ticket=ticket)["status"], "need_verifycode")
        self.ticket_state = "confirmed"
        self.pair("cancel", ticket=ticket)
        self.assertEqual(self.pair("poll", ticket=ticket)["status"], "expired")
        row = self.bind()
        self.assertNotIn(b"fixture-only", row["encrypted"])
        self.assertFalse((self.path.parent / "butler-weixin.key").stat().st_mode & 0o077)
        with self.assertRaises(app.ApiError) as caught:
            self.bind("other")
        self.assertEqual(caught.exception.status, 409)
        self.assertFalse(self.state("other")["wechat"]["linked"])
        self.assertNotIn("fixture-only", store.encode(self.state()))
        self.assertTrue(self.state()["wechat"]["linked"])

    def test_same_conversation_across_web_direct_chat_and_restart(self):
        self.turn("以后叫我小鱼")
        self.turn("把第六次作业勾掉")
        binding = self.bind()["binding"]
        inbound = self.input(9007199254740993, "线代的")
        self.assertTrue(self.receive(binding, inbound))
        self.assertTrue(self.receive(binding, inbound, cursor="after-restart"))
        row = weixin.active(self.db, self.uid, binding)
        self.assertEqual(weixin.load(self.db, row, app.ApiError)["cursor"], "after-restart")
        self.assertEqual(len(self.queue()), 1)
        self.assertTrue(self.deliver())
        self.assertFalse(self.deliver())
        self.assertEqual(len(self.sends), 1)
        sent = self.sends[0]
        self.assertEqual(sent["to_user_id"], self.peer)
        self.assertEqual(sent["context_token"], "fixture-message-context")
        self.assertIn("小鱼", sent["item_list"][0]["text_item"]["text"])
        self.assertIn("撤回", sent["item_list"][0]["text_item"]["text"])
        self.assertEqual(self.tasks()["lin"]["status"], "completed")
        self.assertEqual(self.tasks()["alg"]["status"], "not_started")
        self.assertEqual(self.state()["messages"][-1]["channel"], "wechat")
        self.assertEqual(self.tasks("other")["lin"]["status"], "not_started")
        self.turn("撤回")
        self.assertEqual(self.tasks()["lin"]["status"], "not_started")
        self.assertFalse(self.queue())

    def test_only_current_direct_peer_and_completed_messages_are_processed(self):
        binding = self.bind()["binding"]
        prior = self.business()
        ignored = [
            dict(from_user_id="other"),
            dict(to_user_id="not-this-bot"),
            dict(message_state=1),
            dict(group_id="class-group"),
            dict(message_type=2),
            dict(delete_time_ms=1),
            dict(create_time_ms=1),
            dict(message_id=None),
        ]
        self.receive(
            binding, *(self.input(i + 1, "删除实验报告", **values) for i, values in enumerate(ignored))
        )
        self.assertEqual(prior, self.business())
        self.assertFalse(self.queue())
        self.receive(
            binding,
            self.input(20, "完成读书笔记", item_list=[dict(type=3, voice_item=dict(text="完成读书笔记"))]),
        )
        self.assertEqual(self.tasks()["notes"]["status"], "completed")
        self.pair("unlink")
        self.assertFalse(self.receive(binding, self.input(21, "删除实验报告")))
        self.assertFalse(self.queue())
        self.assertFalse(self.tasks()["report"].get("recycleBin"))

    def test_malformed_and_unsupported_content_does_not_poison_next_message(self):
        binding = self.bind()["binding"]
        self.receive(
            binding,
            self.input(1, "", item_list=[dict(type=3)]),
            self.input(2, "", item_list=[None]),
            self.input(3, "", item_list=[dict(type=5)]),
            self.input(4, "完成读书笔记"),
        )
        self.assertEqual(self.tasks()["notes"]["status"], "completed")
        self.assertEqual(len(self.queue()), 4)

    def test_explicit_delivery_probe_only_observes_its_own_receipt(self):
        binding = self.bind()["binding"]
        self.assertFalse(self.queue())
        self.receive(binding, self.input(1, "查看线代的任务"))
        initial = self.state()["wechat"]
        self.assertEqual(self.pair("probe", tag=initial["tag"]), {"status": "queued"})
        current = self.state()["wechat"]
        self.assertEqual(current["probeStatus"], "queued")
        self.assertEqual(self.pair("probe", tag=current["tag"])["status"], "queued")
        self.assertEqual(len(self.queue()), 2)
        self.assertTrue(self.deliver())
        self.assertEqual(self.state()["wechat"]["probeStatus"], "queued")
        self.assertTrue(self.deliver())
        self.assertEqual(self.state()["wechat"]["probeStatus"], "accepted")
        text = self.sends[-1]["item_list"][0]["text_item"]["text"]
        self.assertIn("微信直聊测试", text)
        self.assertNotIn("线代", text)
        self.assertNotIn("送达", text)
        self.assertEqual(self.sends[-1]["to_user_id"], self.peer)
        self.assertNotIn("probeStatus", self.state("other")["wechat"])
        with self.assertRaises(app.ApiError) as raised:
            self.pair("probe", tag=self.state()["wechat"]["tag"])
        self.assertEqual(raised.exception.status, 429)
        self.db.rollback()
        self.assertFalse(self.queue())

    def test_delivery_probe_expires_and_cannot_be_sent_to_a_replacement_connection(self):
        self.bind()
        state = self.state()["wechat"]
        self.pair("probe", tag=state["tag"])
        now = self.state()["wechat"]["probeAt"]
        with patch("time.time", return_value=now + 301):
            self.assertEqual(self.state()["wechat"]["probeStatus"], "expired")
            self.assertFalse(self.deliver())
        self.pair("unlink")
        self.bind()
        self.assertNotIn("probeStatus", self.state()["wechat"])
        with self.assertRaises(app.ApiError) as raised:
            self.pair("probe", tag=state["tag"])
        self.assertEqual(raised.exception.status, 409)
        self.db.rollback()
        self.assertFalse(self.queue())
        self.assertFalse(self.sends)
        help_text = self.turn("如果微信收不到提醒怎么办")
        self.assertEqual(help_text["links"][0]["target"], "wechat")

    def test_connection_lifecycle_delivery_and_non_delivery_are_distinct(self):
        binding = self.bind()["binding"]
        self.receive(binding, self.input(1, "查看下一周任务"))
        with patch.object(ilink, "send", side_effect=TimeoutError) as failed:
            self.assertTrue(self.deliver())
        self.assertFalse(self.deliver())
        self.assertEqual(self.queue()[0]["attempts"], 1)
        self.db.execute("UPDATE butler_outbox SET retry_at=0")
        self.db.commit()
        self.assertTrue(self.deliver())
        self.assertEqual(failed.call_args.args[1], self.sends[0]["client_id"])
        self.assertFalse(self.queue())
        self.receive(binding, self.input(2, "你记住了什么"))
        with patch.object(ilink, "send", side_effect=ilink.Rejected):
            self.assertTrue(self.deliver())
        self.assertEqual(self.state()["wechat"]["status"], "blocked")
        self.assertFalse(self.deliver())
        self.receive(binding, self.input(3, "你好"))
        self.assertTrue(self.deliver())
        self.assertTrue(self.deliver())
        self.assertEqual(self.state()["wechat"]["status"], "connected")
        self.receive(binding, self.input(4, "今天有什么任务"))
        with patch.object(ilink, "send", side_effect=ilink.Expired):
            self.assertTrue(self.deliver())
        self.assertEqual(self.state()["wechat"]["status"], "expired")
        self.assertFalse(self.queue())
        self.assertEqual(self.state()["messages"][-2]["wechatDelivery"]["status"], "unconfirmed")
        self.assertFalse(self.receive(binding, self.input(5, "删除实验报告")))
        self.assertIn("重新扫码", self.state()["messages"][-1]["text"])
        self.assertFalse(self.tasks()["report"].get("recycleBin"))
        self.bind()
        self.assertFalse(self.queue())

    def test_proactive_delivery_when_web_closed_and_opt_out(self):
        self.bind()
        self.turn("每晚九点提醒我复习")
        when = NOW.replace(hour=21)
        with patch.object(time, "time", return_value=when.timestamp()):
            events.tick(self.db, self.uid, now=when, force=True)
            self.db.commit()
            self.assertTrue(self.deliver())
            self.assertIn("复习", self.sends[0]["item_list"][0]["text_item"]["text"])
            self.turn("关闭微信提醒")
            self.assertFalse(self.queue())
            events.tick(self.db, self.uid, now=NOW.replace(hour=22), force=True)
            self.db.commit()
            self.assertFalse(self.deliver())
        self.assertIn("今天做完", self.state()["messages"][-1]["text"])

    def test_class_day_rule_created_in_chat_checks_the_live_timetable_after_restart(self):
        self.replace([])
        with (
            patch.object(time, "time", return_value=NOW.timestamp()),
            patch.object(store, "datetime") as clock,
        ):
            clock.now.return_value = NOW
            binding = self.bind()["binding"]
            self.turn("关闭每日开场")
            self.turn("关闭每日收尾")
            self.receive(binding, self.input(841, "每个上课日早上七点给我发微信提醒我带水"))
            answer = self.state()["messages"][-1]
            self.assertEqual(answer["kind"], "done", answer)
            self.assertIn("导入课表", answer["text"])
            self.assertTrue(self.deliver())
            self.assertEqual(len(self.state()["rules"]), 1)
        table = json.loads((ROOT / "contracts/timetable/examples.json").read_text())["value"]
        table[0].update(firstMonday="2026-12-07", lastDate="2026-12-27")
        table[0]["meetings"] = table[0]["meetings"][:1]
        table[0]["meetings"][0].update(weekday=6)
        self.db.execute(
            "INSERT INTO workspace VALUES(?,?,?,?)", (self.uid, "timetable", store.encode(table), 1)
        )
        self.db.commit()
        for days in (1, 4):
            check = (NOW + timedelta(days=days)).replace(hour=7)
            with patch("time.time", return_value=check.timestamp()):
                with store.connect(self.path) as db:
                    events.tick(db, self.uid, now=check, force=True)
                with store.connect(self.path) as db:
                    events.tick(db, self.uid, now=check, force=True)
                self.assertEqual(len(self.queue()), int(days == 4))
                if days == 4:
                    self.assertTrue(self.deliver())
        self.assertEqual(len(self.sends), 2)
        body = self.sends[-1]["item_list"][0]["text_item"]["text"]
        self.assertIn("今天有课，带水", body)
        self.assertEqual(body.count("带水"), 1)
        self.assertIn("08:00", body)
        self.assertIn("示例楼101", body)
        self.assertIn("2026-12-19", body)
        self.assertEqual(self.state()["messages"][-1]["reminderTime"], "07:00")
        self.assertIn("今天有课，带水", self.state()["messages"][-1]["text"])
        self.assertEqual(self.state()["wechat"]["recentNotices"][0]["status"], "accepted")
        self.assertFalse(self.state("other")["messages"])

    def test_recurring_early_delivery_rechecks_class_time_and_location_on_reconnect(self):
        self.replace([])
        table = json.loads((ROOT / "contracts/timetable/examples.json").read_text())["value"]
        lesson = table[0]["meetings"][0]
        lesson.update(weekday=3)
        table[0].update(firstMonday="2026-12-07", lastDate="2027-01-10", meetings=[lesson])

        def update(room):
            lesson["location"] = room
            self.db.execute(
                "INSERT INTO workspace VALUES(?,?,?,1) ON CONFLICT(user_id,name) DO UPDATE SET "
                "value=excluded.value,version=workspace.version+1",
                (self.uid, "timetable", store.encode(table)),
            )
            self.db.commit()

        update("第一教室")
        with patch("time.time", return_value=NOW.timestamp()), patch.object(store, "datetime") as clock:
            clock.now.return_value = NOW
            binding = self.bind()["binding"]
            self.turn("关闭每日开场")
            self.turn("关闭每日收尾")
            self.receive(binding, self.input(9721, "每次有早八，提前二十分钟给我发微信提醒我拿水杯"))
            self.assertTrue(self.deliver())
            self.assertEqual(self.state()["messages"][-1]["reminderTime"], "07:40")
        for week in range(3):
            when = (NOW + timedelta(weeks=week, days=1)).replace(hour=7, minute=40)
            with patch("time.time", return_value=when.timestamp()):
                for _ in range(2):
                    with store.connect(self.path) as db:
                        events.tick(db, self.uid, now=when, force=True)
                self.assertEqual(len(self.queue()), 1)
            if week == 0:
                update("新教室")
            resume = when + timedelta(minutes=20 if week == 1 else 1)
            with patch("time.time", return_value=resume.timestamp()):
                self.deliver()
                self.assertFalse(self.queue())
            self.assertEqual(len(self.sends), 2 if week == 2 else 1)
        message = self.sends[-1]["item_list"][0]["text_item"]["text"]
        self.assertIn("今天有早八，拿水杯", message)
        self.assertIn("新教室", message)
        self.assertNotIn("第一教室", message)
        self.assertEqual(len(self.state()["rules"]), 1)
        self.assertFalse(self.state("other")["messages"])

    def test_web_lesson_to_weixin_lead_checks_room_and_drops_retries_after_class_starts(self):
        self.replace([])
        table = json.loads((ROOT / "contracts/timetable/examples.json").read_text())["value"]
        lesson = table[0]["meetings"][0]
        lesson.update(weekday=3)
        table[0].update(firstMonday="2026-12-07", lastDate="2026-12-27", meetings=[lesson])

        def room(value, revision):
            lesson["location"] = value
            self.db.execute(
                "INSERT OR REPLACE INTO workspace VALUES(?,?,?,?)",
                (self.uid, "timetable", store.encode(table), revision),
            )
            self.db.commit()

        room("原教室", 1)
        with patch("time.time", return_value=NOW.timestamp()), patch.object(store, "datetime") as clock:
            clock.now.return_value = NOW
            binding = self.bind()["binding"]
            self.turn("关闭每日开场")
            self.turn("关闭每日收尾")
            self.turn("明天第一节课在哪上")
            self.receive(binding, self.input(9421, "那提前半个小时提醒我带耳机"))
            self.assertFalse(self.state()["rules"])
            self.assertTrue(self.deliver())
            self.assertIn("07:30", self.sends[-1]["item_list"][0]["text_item"]["text"])
            self.turn("确认")
            self.receive(binding, self.input(9422, "我下一节课在哪上"))
            self.assertTrue(self.deliver())
            self.assertIn("原教室", self.sends[-1]["item_list"][0]["text_item"]["text"])
            self.turn("这节课提前15分钟提醒我拿书")
            self.turn("这节课提前5分钟提醒我拿听力材料")
            self.assertEqual(len(self.state()["rules"]), 3)
        morning = (NOW + timedelta(days=1)).replace(hour=7)
        for minute in (30, 45, 55):
            at = morning.replace(minute=minute)
            with patch("time.time", return_value=at.timestamp()):
                with store.connect(self.path) as db:
                    events.tick(db, self.uid, now=at, force=True)
                self.assertEqual(len(self.queue()), 1)
                if minute == 30:
                    room("新教室", 2)
                    self.assertTrue(self.deliver())
                    self.assertEqual(len(self.sends), 2)
                elif minute == 45:
                    self.assertTrue(self.deliver())
                    body = self.sends[-1]["item_list"][0]["text_item"]["text"]
                    self.assertIn("新教室", body)
                    self.assertEqual(body.count("拿书"), 1)
                    self.assertNotIn("原教室", body)
        with patch("time.time", return_value=morning.replace(hour=8).timestamp()):
            self.assertTrue(self.deliver())
            self.assertFalse(self.queue())
        self.assertEqual(len(self.sends), 3)
        self.assertFalse(self.state()["rules"])
        self.assertFalse(self.state("other")["messages"])

    def test_live_reports_recheck_empty_lists_and_locations_before_weixin_retries(self):
        self.replace([])
        table = json.loads((ROOT / "contracts/timetable/examples.json").read_text())["value"]
        lesson = table[0]["meetings"][0]
        lesson.update(weekday=3, location="旧教室")
        table[0].update(firstMonday="2026-12-07", lastDate="2027-01-10", meetings=[lesson])

        def update():
            self.db.execute(
                "INSERT INTO workspace VALUES(?,?,?,1) ON CONFLICT(user_id,name) DO UPDATE SET "
                "value=excluded.value,version=workspace.version+1",
                (self.uid, "timetable", store.encode(table)),
            )
            self.db.commit()

        update()
        with patch("time.time", return_value=NOW.timestamp()):
            self.bind()
            self.turn("关闭每日开场")
            self.turn("关闭每日收尾")
            for question in ("每晚九点告诉我明天有哪些课", "每晚九点告诉我明天要交什么"):
                self.turn(question)
                self.turn("确认")
        for week in range(2):
            when = NOW.replace(hour=21) + timedelta(weeks=week)
            with patch("time.time", return_value=when.timestamp()):
                with store.connect(self.path) as db:
                    events.tick(db, self.uid, now=when, force=True)
                self.assertEqual(len(self.queue()), 2)
                if not week:
                    with patch.object(ilink, "send", side_effect=ilink.Unavailable):
                        self.assertTrue(self.deliver())
                    lesson["location"] = "新教室"
                    update()
                    self.replace([task("new", "临时汇报", days=1)])
            with patch("time.time", return_value=when.timestamp() + 30):
                for _ in range(2):
                    self.assertTrue(self.deliver())
            self.assertFalse(self.queue())
            if not week:
                self.assertFalse(self.sends)
        self.assertEqual(len(self.sends), 2)
        body = "".join(m["item_list"][0]["text_item"]["text"] for m in self.sends)
        self.assertIn("新教室", body)
        self.assertNotIn("旧教室", body)
        self.assertIn("没有明天到期的", body)
        self.assertFalse(self.state("other")["messages"])

    def test_stale_condition_on_retry_cannot_become_a_deadline(self):
        with patch("time.time", return_value=NOW.timestamp()):
            self.bind()
            self.turn("关闭每日开场")
            self.turn("关闭每日收尾")
            self.turn("如果还有至少两份作业没完成，今晚八点提醒我写作业")
        due = NOW.replace(hour=20)
        with patch("time.time", return_value=due.timestamp()):
            with store.connect(self.path) as db:
                events.tick(db, self.uid, now=due, force=True)
            self.assertEqual(len(self.queue()), 1)
            with patch.object(ilink, "send", side_effect=ilink.Unavailable):
                self.assertTrue(self.deliver())
            self.replace(fixtures()[:1])
        with patch("time.time", return_value=due.timestamp() + 10):
            self.assertTrue(self.deliver())
        self.assertFalse(self.queue())
        self.assertFalse(self.sends)
        self.assertEqual(self.state()["messages"][-1]["wechatDelivery"]["status"], "unconfirmed")

    def test_delivery_rechecks_priority_even_if_card_fields_are_unchanged(self):
        with patch("time.time", return_value=NOW.timestamp()):
            self.bind()
            self.turn("关闭每日开场")
            self.turn("关闭每日收尾")
            self.turn("如果还有高优先级作业没完成，今晚八点提醒我去写")
        due = NOW.replace(hour=20)
        with patch("time.time", return_value=due.timestamp()):
            with store.connect(self.path) as db:
                events.tick(db, self.uid, now=due, force=True)
            self.assertItems(self.state()["messages"][-1], "survey")
            self.assertEqual(len(self.queue()), 1)
            self.replace([dict(t, priority="medium") if t["id"] == "survey" else t for t in fixtures()])
            self.assertTrue(self.deliver())
            self.assertFalse(self.sends)
            self.assertFalse(self.queue())

    def test_calendar_check_not_resent_when_room_changes_or_today_has_passed(self):
        with patch("time.time", return_value=NOW.timestamp()):
            self.bind()
            self.turn("关闭每日开场")
            self.turn("关闭每日收尾")
            self.turn("如果明天有课就今晚九点提醒我拿材料")
            self.turn("如果明天有课就今晚十一点半提醒我带水")
        table = json.loads((ROOT / "contracts/timetable/examples.json").read_text())["value"]
        lesson = table[0]["meetings"][0]
        lesson.update(weekday=3)
        table[0].update(firstMonday="2026-12-07", lastDate="2026-12-27", meetings=[lesson])

        def move_to(location):
            lesson["location"] = location
            self.db.execute(
                "INSERT OR REPLACE INTO workspace VALUES(?,?,?,?)",
                (self.uid, "timetable", store.encode(table), 2),
            )
            self.db.commit()

        move_to("第一教室")
        due = NOW.replace(hour=21)
        for stamp in (due, NOW.replace(hour=23, minute=30)):
            with patch("time.time", return_value=stamp.timestamp()):
                with store.connect(self.path) as db:
                    events.tick(db, self.uid, now=stamp, force=True)
                self.assertEqual(len(self.queue()), 1)
                if stamp == due:
                    move_to("第二教室")
                    self.assertTrue(self.deliver())
                    self.assertFalse(self.queue())
        with patch("time.time", return_value=NOW.replace(hour=0).timestamp() + 86401):
            self.assertFalse(self.deliver())
            self.assertFalse(self.queue())
        self.assertFalse(self.sends)
        prompts = [
            m for m in self.state()["messages"] if m["channel"] == "system" and m.get("gesture") == "remind"
        ]
        self.assertEqual([m["reminderTime"] for m in prompts], ["21:00", "23:30"])
        self.assertIn("第一教室", prompts[0]["details"][0])
        self.assertIn("第二教室", prompts[1]["details"][0])

    def test_old_delivery_queue_upgrades_without_dropping_messages(self):
        with patch("time.time", return_value=NOW.timestamp()):
            self.bind()
            self.turn("关闭每日开场")
            self.turn("关闭每日收尾")
            self.turn("一分钟后提醒我拿快递")
            with store.connect(self.path) as db:
                events.tick(db, self.uid, now=NOW + timedelta(minutes=1), force=True)
            before = self.queue()[0]["message_id"]
            self.db.execute("ALTER TABLE butler_outbox DROP COLUMN condition_json")
            store.initialize(self.db)
            store.initialize(self.db)
            self.db.commit()
            self.assertEqual(self.queue()[0]["message_id"], before)
            self.assertIsNone(self.queue()[0]["condition_json"])
            self.assertTrue(self.deliver())
            self.assertIn("拿快递", self.sends[-1]["item_list"][0]["text_item"]["text"])

    def test_quiet_hours_suppress_proactive_retries_but_allow_direct_answers(self):
        with patch.object(time, "time", return_value=NOW.timestamp()):
            self.bind()
            self.turn("关闭每日开场")
            self.turn("关闭每日收尾")
            self.turn("每天十一点二十分提醒我去开会")
            self.turn("每天十一点四十分提醒我去吃饭")
            self.turn("每天上午十一点半到下午一点免打扰")
        for minute in (20, 40):
            now = NOW.replace(minute=minute)
            with patch.object(time, "time", return_value=now.timestamp()):
                events.tick(self.db, self.uid, now=now, force=True)
                self.db.commit()
                self.assertEqual(len(self.queue()), 1)
        self.assertTrue(self.state()["messages"][-1]["silent"])
        with patch.object(time, "time", return_value=now.timestamp()):
            self.assertTrue(self.deliver())
            self.assertFalse(self.sends)
            self.turn("查看任务", channel="wechat", now=now)
            self.assertTrue(self.deliver())
            self.assertEqual(len(self.sends), 1)
            self.assertFalse(self.queue())

    def test_inbound_photo_starts_same_material_job(self):
        binding = self.bind()["binding"]
        buf = io.BytesIO()
        Image.new("RGB", (36, 36), (255, 255, 255)).save(buf, format="PNG")
        with (
            patch.object(ilink, "download", return_value=("微信图片.png", buf.getvalue())),
            patch.object(wechat_media, "_start_job") as dispatch,
        ):
            self.receive(binding, self.input(21, "", item_list=[dict(type=2, image_item={})]))
            dispatch.assert_called_once()
        job = self.db.execute("SELECT * FROM wechat_jobs").fetchone()
        self.assertEqual(job["user_id"], self.uid)
        self.assertTrue(json.loads(job["request"])["records"][0]["attachments"][0]["file_ref"])
        self.assertEqual(self.state()["messages"][-1]["kind"], "queued")
        self.db.execute("UPDATE wechat_jobs SET status='failed' WHERE id=?", (job["id"],))
        events.tick(self.db, self.uid, now=NOW, force=True)
        self.db.commit()
        self.assertTrue(self.deliver())
        self.assertTrue(self.deliver())
        self.assertIn("重试文件失败项", self.sends[-1]["item_list"][0]["text_item"]["text"])

    def test_weixin_links_are_navigational_only(self):
        rendered = weixin.render(
            dict(
                text="这次导入有一项",
                links=[dict(target="history", label="查看这次导入", focus="text", record="material:0123")],
            )
        )
        self.assertIn("https://student.example/?butler=history&focus=text&record=material%3A0123", rendered)
        for focus in ("mail", "public"):
            self.assertEqual(
                weixin.link("history", focus=focus, record="run:1"),
                f"https://student.example/?butler=history&focus={focus}&record=run%3A1",
            )
        self.assertNotIn("record", weixin.link("history", focus="mail:a@example.test", record="run:1"))
        with patch.dict(os.environ, NIUMA_BUTLER_SITE="http://127.0.0.1:1531"):
            self.assertEqual(weixin.link("tasks", task_id="demo"), "")
        msg = weixin.render(dict(text="安全设置", links=[dict(target="password", label="修改密码")]))
        self.assertIn("https://student.example/?butler=password", msg)

    def test_superseded_pairing_cannot_reconnect_after_unlink(self):
        # Simulate a real unlink arriving during each network wait.
        with patch.object(
            ilink,
            "start",
            side_effect=lambda: (self.pair("unlink"), dict(qrcode="late", qrcode_img_content="late"))[-1],
        ):
            self.assertEqual(self.pair("start")["status"], "expired")
        first = self.pair("start")
        second = self.pair("start")
        self.assertEqual(self.pair("poll", ticket=first["ticket"])["status"], "expired")
        with patch.object(
            ilink,
            "poll",
            side_effect=lambda *_: (
                self.pair("unlink"),
                dict(
                    status="confirmed",
                    ilink_user_id=self.peer,
                    ilink_bot_id=self.bot,
                    bot_token="fixture",
                    baseurl=ilink.BASE,
                ),
            )[-1],
        ):
            self.assertEqual(self.pair("poll", ticket=second["ticket"])["status"], "expired")
        self.assertFalse(self.state()["wechat"]["linked"])

    def test_unchanged_login_does_not_restore_old_qr_after_account_change(self):
        qr = self.pair("start")
        store.invalidate_channel(self.db, self.uid)
        self.db.commit()
        self.assertEqual(self.pair("poll", ticket=qr["ticket"])["status"], "expired")
        self.assertNotIn("get_qrcode_status", self.calls)
        qr = self.pair("start")

        def during_wait(*_):
            store.invalidate_channel(self.db, self.uid)
            self.db.commit()
            return dict(
                status="confirmed",
                ilink_user_id=self.peer,
                ilink_bot_id=self.bot,
                bot_token="fixture",
                baseurl=ilink.BASE,
            )

        with patch.object(ilink, "poll", side_effect=during_wait):
            self.assertEqual(self.pair("poll", ticket=qr["ticket"])["status"], "expired")
        self.assertFalse(self.state()["wechat"]["linked"])
        qr = self.pair("start")
        self.turn("下周有哪些截止")
        self.assertEqual(self.pair("poll", ticket=qr["ticket"])["status"], "confirmed")

    def test_invalid_file_does_not_block_later_turn_or_cursor(self):
        binding = self.bind()["binding"]
        malformed = [
            dict(type=2, image_item="missing"),
            dict(type=2, image_item=dict(media=8)),
            dict(type=4, file_item=dict(file_name=[], media={})),
            dict(type=2, image_item=dict(media=dict(full_url={}))),
            dict(type=4, file_item=dict(media=dict(encrypt_query_param="x", aes_key="*"))),
        ]
        self.receive(
            binding,
            *(self.input(i + 1, "", item_list=[v]) for i, v in enumerate(malformed)),
            self.input(99, "完成读书笔记"),
            cursor="good",
        )
        self.assertEqual(self.tasks()["notes"]["status"], "completed")
        row = weixin.active(self.db, self.uid, binding)
        self.assertEqual(weixin.load(self.db, row, app.ApiError)["cursor"], "good")
        self.assertEqual(len(self.queue()), len(malformed) + 1)
        self.assertEqual(sum(m["kind"] == "error" for m in self.state()["messages"]), len(malformed))

    def test_silent_delivery_windows_with_one_disconnect_and_service_reopens(self):
        # Exercise real account rules, the persistent outbox and the iLink request
        # body. Only wall time and the remote service are simulated.
        self.replace([])
        with patch("time.time", return_value=NOW.timestamp()):
            binding = self.bind()["binding"]
            self.receive(binding, self.input(321, "今天做什么"), cursor="saved")
            self.assertTrue(self.deliver())
            self.assertNotIn("recentNotices", self.state()["wechat"])
            preview = self.turn("1 小时、25 小时、73 小时后分别提醒我核对微信消息")
            self.assertEqual(preview["kind"], "ask")
            self.assertFalse(self.state()["rules"])
            self.assertEqual(self.turn("确认")["kind"], "done")
            self.assertEqual(len(self.state()["rules"]), 3)
        self.sends.clear()
        expected = {}
        for hour in (1, 25, 73):
            now = NOW + timedelta(hours=hour)
            with patch("time.time", return_value=now.timestamp()):
                with store.connect(self.path) as db:
                    events.tick(db, self.uid, now=now, force=True)
                    events.tick(db, self.uid, now=now, force=True)
                state = self.state()
                self.assertEqual(len(self.queue()), 1)
                reminder = state["messages"][-1]
                self.assertEqual(reminder["wechatDelivery"], dict(status="queued"))
                notices = state["wechat"]["recentNotices"]
                self.assertEqual(len(notices), len(expected) + 1)
                self.assertEqual(
                    notices[0], dict(summary=reminder["text"], createdAt=now.timestamp(), status="queued")
                )
                self.assertEqual(reminder["kind"], "event")
                self.assertEqual(state["wechat"]["lastReceived"], NOW.timestamp())
                current = weixin.active(self.db, self.uid, binding)
                self.assertEqual(weixin.load(self.db, current, app.ApiError)["cursor"], "saved")
                if hour == 25:
                    with patch.object(ilink, "send", side_effect=TimeoutError) as timeout:
                        self.assertTrue(self.deliver())
                    self.assertFalse(self.deliver())
                    self.assertEqual(self.state()["messages"][-1]["wechatDelivery"]["status"], "queued")
                    now += timedelta(seconds=6)
            with patch("time.time", return_value=now.timestamp()):
                self.assertTrue(self.deliver())
                self.assertFalse(self.deliver())
                if hour == 25:
                    self.assertEqual(timeout.call_args.args[1], self.sends[-1]["client_id"])
                expected[reminder["id"]] = now.timestamp()
                state = self.state()
                notices = state["wechat"]["recentNotices"]
                self.assertEqual(
                    [n["silentSeconds"] for n in notices],
                    [int(t - NOW.timestamp()) for t in reversed(list(expected.values()))],
                )
                self.assertEqual(notices[0]["acceptedAt"], now.timestamp())
                self.assertEqual(notices[0]["status"], "accepted")
                self.assertEqual(notices[0]["createdAt"], NOW.timestamp() + hour * 3600)
                store.VALIDATORS["state"].validate(state)
                for entry in state["messages"]:
                    if entry["id"] in expected:
                        self.assertEqual(
                            entry["wechatDelivery"], dict(status="accepted", acceptedAt=expected[entry["id"]])
                        )
                self.assertEqual(self.sends[-1]["context_token"], "fixture-message-context")
                self.assertEqual(
                    self.sends[-1]["item_list"][0]["text_item"]["text"],
                    f"第 {(1, 25, 73).index(hour) + 1}/3 次提醒 · 到时间了，核对微信消息。",
                )
                self.assertEqual(self.state()["wechat"]["lastReceived"], NOW.timestamp())
        self.assertEqual(len(self.sends), 3)
        self.assertEqual(len(set(msg["client_id"] for msg in self.sends)), 3)
        self.assertFalse(self.state()["rules"])
        self.assertFalse(self.state("other")["messages"])

        before = self.business()
        for text in (
            "查看微信发送记录",
            "我的微信提醒记录",
            "微信提醒发出去了吗？",
            "微信通知送达了吗",
            "最近的微信提醒历史",
        ):
            result = self.turn(text, now=now)
            self.assertIn("最近 3 条主动提醒", result["text"])
            for i, hour in enumerate((73, 25, 1)):
                self.assertIn(f"距上次微信发言 {hour} 小时", result["details"][i])
        self.assertFalse(self.queue())
        self.assertEqual(self.business(), before)

    def test_receipts_capture_prior_contact_at_send_even_during_an_inbound_message(self):
        with patch("time.time", return_value=NOW.timestamp()):
            binding = self.bind()["binding"]
            self.receive(binding, self.input(1, "今天做什么"))
            self.assertTrue(self.deliver())
            store.save_message(
                self.db, self.uid, "system", store.reply("背单词", "event"), send=True, purpose="tips"
            )
            self.db.commit()
        attempted = NOW + timedelta(hours=2, minutes=5)
        accepted = attempted + timedelta(minutes=1)

        with patch("time.time", return_value=attempted.timestamp()) as clock:

            def answer(*_):
                clock.return_value = accepted.timestamp()
                self.receive(binding, self.input(2, "现在几号"))
                return dict(ret=0)

            with patch.object(ilink, "send", side_effect=answer):
                self.assertTrue(self.deliver())
            state = self.state()["wechat"]
            self.assertEqual(state["lastReceived"], accepted.timestamp())
            self.assertEqual(len(state["recentNotices"]), 1)
            notice = state["recentNotices"][0]
            self.assertEqual(notice["silentSeconds"], 7500)
            self.assertEqual(notice["acceptedAt"], accepted.timestamp())
            self.assertIn("13:06 · 微信已接受，距上次微信发言 2 小时 5 分钟", weixin.notice_line(notice))

    def test_recent_notices_are_limited_to_this_account_and_current_binding(self):
        self.bind()
        self.pair("probe", tag=self.state()["wechat"]["tag"])
        self.assertTrue(self.deliver())
        store.save_message(self.db, self.uid, "system", store.reply("导入完成", "event"), send=True)
        self.db.commit()
        self.assertTrue(self.deliver())
        self.assertNotIn("recentNotices", self.state()["wechat"])
        self.assertIn("没有主动提醒", "".join(self.turn("查看微信提醒记录")["details"]))
        self.assertEqual(self.turn("新建任务《查看微信发送记录》")["kind"], "done")
        for i in range(8):
            store.save_message(
                self.db,
                self.uid,
                "system",
                store.reply(f"提醒 {i} " + "图" * 50, "event"),
                send=True,
                purpose="tips",
            )
        self.db.commit()
        notices = self.state()["wechat"]["recentNotices"]
        self.assertEqual([n["summary"][:4] for n in notices], [f"提醒 {i}" for i in range(7, 1, -1)])
        self.assertTrue(all(len(n["summary"]) == 48 and n["summary"].endswith("…") for n in notices))
        self.assertNotIn("recentNotices", self.state("other")["wechat"])
        self.pair("unlink")
        self.bind()
        self.assertNotIn("recentNotices", self.state()["wechat"])
        self.assertFalse(self.queue())

    def test_silence_questions_are_read_only_and_forwarding_is_a_preference(self):
        before = self.business()
        for text in ("查看我的微信连接情况", "微信现在还连着吗？", "检查一下我的微信直聊"):
            self.assertEqual(self.turn(text)["links"][0]["target"], "wechat")
        for text in (
            "我不说话的话微信还能收到消息吗？",
            "需要每天给你发消息才能在微信收到提醒吗？",
            "微信还能收提醒吗",
            "微信能不能主动提醒我？",
        ):
            self.assertIn("不要求每天发言", "".join(self.turn(text)["details"]))
        self.assertIn("微信尚未连通", self.turn("开启微信提醒")["text"])
        self.assertEqual(self.business(), before)
        self.bind()
        self.assertIn("手机和电脑", "".join(self.turn("给我发一条微信测试消息")["details"]))
        self.assertFalse(self.queue())
        self.assertEqual(self.business(), before)
        self.turn("不要把提醒发到微信了")
        self.assertFalse(self.state()["preferences"]["wechat"])
        self.turn("收到提醒的时候也同步到微信")
        self.assertEqual(self.business(), before)
        self.turn("撤回")
        self.assertFalse(self.state()["preferences"]["wechat"])
        self.turn("以后提醒也发到微信")
        self.assertEqual(self.business(), before)
        self.assertEqual(self.turn("新建任务《检查我的微信连接情况》")["kind"], "done")

    def test_weixin_scope_never_changes_homework_leads_or_the_web_digest(self):
        binding = self.bind()["binding"]
        other = self.state("other")["preferences"]
        original = self.business()
        proposal = self.turn("把我微信里的作业提醒关了，网页里照常提醒我")
        self.assertEqual(proposal["kind"], "ask")
        self.assertIn("临期提醒", proposal["text"])
        self.assertIn("网页设置不变", proposal["text"])
        self.assertEqual(original, self.business())
        self.receive(binding, self.input(701, "确认"))
        prefs = self.state()["preferences"]
        self.assertEqual(prefs, dict(original[1], wechatDeadline=False))
        self.assertEqual(original[3], self.business()[3])
        self.assertTrue(self.deliver())
        self.assertIn("微信 · 临期提醒", self.sends[-1]["item_list"][0]["text_item"]["text"])
        self.assertEqual("done", self.turn("以后不要在微信上发开场总结，但截止的提醒照旧")["kind"])
        self.assertEqual(self.state()["preferences"], dict(prefs, wechatMorning=False))
        self.assertEqual(self.state("other")["preferences"], other)
        # An old client with no channel categories cannot reset existing selections.
        old = {k: v for k, v in prefs.items() if k not in delivery.FIELDS.values()}
        body = self.body("", update=dict(preferences=dict(old, address="同学")))
        del body["text"]
        engine.execute(self.db, self.uid, body, app.ApiError, kind="change", now=NOW)
        self.assertEqual(self.state()["preferences"], dict(prefs, wechatMorning=False, address="同学"))
        for _ in range(3):
            self.turn("撤回")
        self.assertEqual(original, self.business())

    def test_selection_and_unmute_confirm_exact_scope_and_do_not_widen_a_partial_request(self):
        self.bind()
        self.turn("关闭每日收尾")
        self.turn("关闭微信提醒")
        original = self.business()
        question = self.turn("开启微信收尾")
        self.assertEqual(question["kind"], "ask")
        self.assertIn("微信只接收每日收尾", question["text"])
        self.assertIn("同时在网页开启每日收尾", question["text"])
        self.turn("取消", channel="wechat")
        self.assertEqual(original, self.business())
        for text in (
            "如果我说关闭微信早报",
            "只通过微信给我发作业提醒",
            "我没让你打开微信里的早报",
            "怎么关闭微信晚报",
            "请问开启微信晚报",
            "昨天关闭微信的早报",
            "不用关闭微信的早报",
            "微信早报打开，晚报关上",
            "微信开收尾，网页保持不变",
            "把微信上作业提醒改成提前两小时",
            "微信上的收尾改到晚上八点",
            "周末别给我发微信提醒",
            "为什么关闭微信早报",
        ):
            with self.subTest(text):
                self.turn(text)
                self.assertEqual(original, self.business())
        self.assertEqual(self.turn("微信只发临期提醒和自定义提醒")["kind"], "ask")
        self.turn("确认", channel="wechat")
        choices = {name: name in ("wechatDeadline", "wechatCustom") for name in delivery.FIELDS.values()}
        self.assertEqual(self.state()["preferences"], dict(original[1], wechat=True, **choices))
        enabled = "".join(self.turn("微信会发哪些提醒")["details"])
        self.assertIn("临期提醒、自定义提醒", enabled)
        self.assertNotIn("每日开场", enabled)
        self.assertIn("手机和电脑", "".join(self.turn("我的微信提醒有一周没收到了")["details"]))
        self.turn("撤回")
        self.assertEqual(original, self.business())
        self.assertEqual(self.turn("新建任务《关闭微信里的早报》")["kind"], "done")
        self.assertEqual(original[1], self.business()[1])

    def test_filter_unsent_copies_and_keep_direct_imports_and_questions_after_channel_opt_out(self):
        self.bind()
        for purpose in ("morning", "evening", "deadline", "tips", "rule:one"):
            store.save_message(
                self.db, self.uid, "system", store.reply(purpose, "event"), send=True, purpose=purpose
            )
        for channel in ("web", "wechat"):
            self.db.execute(
                "INSERT INTO butler_jobs(user_id,kind,job_id,created,channel) VALUES(?,?,?,?,?)",
                (self.uid, "teaching", channel, time.time(), channel),
            )

        def observe(db, uid, job):
            return store.reply(job["channel"] + " 导入完成", "event")

        with patch.object(sources, "observe", side_effect=observe):
            sources.collect(self.db, self.uid, now=NOW)
        self.db.commit()
        self.assertEqual(len(self.queue()), 7)
        self.assertEqual(len(self.state()["wechat"]["recentNotices"]), 5)
        self.turn("关闭微信里的早报和自定义提醒")
        self.assertEqual(
            [row["purpose"] for row in self.queue()], ["evening", "deadline", "tips", "result", ""]
        )
        self.turn("撤回")
        self.assertEqual(len(self.queue()), 5)
        self.turn("微信消息关了", channel="wechat")
        self.assertEqual([row["purpose"] for row in self.queue()], ["", ""])
        self.assertTrue(self.deliver())
        self.assertTrue(self.deliver())
        self.assertFalse(self.deliver())
        self.assertIn("wechat 导入完成", self.sends[0]["item_list"][0]["text_item"]["text"])
        self.assertIn("微信主动提醒", self.sends[1]["item_list"][0]["text_item"]["text"])
        self.assertTrue(any(r["text"] == "web 导入完成" for r in self.state()["messages"]))

    def test_custom_web_alerts_still_fire_and_a_retry_rechecks_the_selected_channel(self):
        self.replace([])
        with patch("time.time", return_value=NOW.timestamp()):
            self.bind()
            self.turn("关闭每日开场")
            self.turn("关闭每日收尾")
            self.turn("别在微信里发自定义提醒了")
            alarm = self.turn("每天十一点二十分给我发微信提醒我去开会")
            self.assertIn("只在网页提醒", alarm["text"])
            self.assertTrue(self.state()["preferences"]["custom"])
        at = NOW.replace(minute=20)
        with patch("time.time", return_value=at.timestamp()):
            events.tick(self.db, self.uid, now=at, force=True)
            self.db.commit()
            self.assertIn("开会", self.state()["messages"][-1]["text"])
            self.assertFalse(self.queue())
            # A worker that obtained the previous preference snapshot must recheck before sending.
            store.save_message(
                self.db, self.uid, "system", store.reply("旧选择", "event"), send=True, purpose="rule:old"
            )
            self.db.commit()
            self.assertTrue(self.deliver())
            self.assertFalse(self.sends)
            self.turn("打开微信自定义提醒", now=at)
            self.assertFalse(self.queue())
        tomorrow = at + timedelta(days=1)
        with patch("time.time", return_value=tomorrow.timestamp()):
            events.tick(self.db, self.uid, now=tomorrow, force=True)
            self.db.commit()
            self.assertTrue(self.deliver())
            self.assertIn("开会", self.sends[-1]["item_list"][0]["text_item"]["text"])

    def test_channel_opt_out_is_distinct_from_negative_calls_at_a_particular_time(self):
        self.bind()
        self.turn("每天七点提醒我看书")
        before = self.business()
        for words in (
            "以后不要主动给我发微信",
            "今后别再给我发微信了",
            "不用在微信里给我发消息了",
            "微信上不要再提醒我",
        ):
            with self.subTest(words=words):
                self.assertEqual(self.turn(words)["kind"], "done")
                self.assertFalse(self.state()["preferences"]["wechat"])
                self.assertTrue(self.state()["preferences"]["custom"])
                self.assertEqual(len(self.state()["rules"]), 1)
                self.turn("撤回", channel="wechat")
                self.assertEqual(before, self.business())
        for words in (
            "每天七点别给我发微信",
            "不要在周一给我发微信",
            "不是让你每次课前都给我发微信",
            "我没说要关闭微信提醒",
        ):
            with self.subTest(words=words):
                self.turn(words)
                self.assertEqual(before, self.business())

    def test_expired_cancelled_and_unlinked_receipts_do_not_inherit_success(self):
        with patch("time.time", return_value=NOW.timestamp()):
            self.bind()
            self.pair("probe", tag=self.state()["wechat"]["tag"])
            first = self.state()["messages"][-1]
            self.assertEqual(first["wechatDelivery"]["status"], "queued")
        later = NOW + timedelta(minutes=6)
        with patch("time.time", return_value=later.timestamp()):
            self.assertEqual(self.state()["messages"][-1]["wechatDelivery"]["status"], "unconfirmed")
            self.assertFalse(self.deliver())
            self.pair("probe", tag=self.state()["wechat"]["tag"])
            self.assertTrue(self.deliver())
            self.assertEqual(self.state()["messages"][-2]["wechatDelivery"]["status"], "unconfirmed")
            self.assertEqual(self.state()["messages"][-1]["wechatDelivery"]["acceptedAt"], later.timestamp())
            unsent = store.save_message(
                self.db, self.uid, "system", store.reply("不要补发", "event"), send=True, purpose="tips"
            )
            self.db.commit()
            self.turn("关闭微信提醒")
            self.assertFalse(self.queue())
            self.assertEqual(self.state()["wechat"]["recentNotices"][0]["status"], "unconfirmed")
            self.assertEqual(
                next(m for m in self.state()["messages"] if m["id"] == unsent)["wechatDelivery"]["status"],
                "unconfirmed",
            )
            self.turn("开启微信提醒")
            store.save_message(
                self.db, self.uid, "system", store.reply("旧绑定", "event"), send=True, purpose="tips"
            )
            self.db.commit()
            self.pair("unlink")
            self.assertEqual(self.state()["messages"][-1]["wechatDelivery"]["status"], "unconfirmed")
            self.bind()
            self.assertFalse(self.deliver())
            self.assertEqual(len(self.sends), 1)
            self.assertNotIn("wechatDelivery", self.state()["messages"][-1])

    def test_disabled_channel_does_not_release_new_alerts_on_reenable(self):
        self.bind()
        with patch.dict(os.environ, NIUMA_BUTLER_WEIXIN="0"):
            store.save_message(
                self.db, self.uid, "system", store.reply("只在网页显示", "event"), send=True, purpose="tips"
            )
            self.db.commit()
            self.assertNotIn("wechatDelivery", self.state()["messages"][-1])
        self.assertFalse(self.queue())
        self.assertFalse(self.deliver())
        self.assertEqual(self.state()["messages"][-1]["text"], "只在网页显示")

    def test_idle_72_hours_proactive_attempt_and_transparent_status(self):
        row = self.bind()
        state = self.state()["wechat"]
        self.assertIsNone(state["lastReceived"])
        self.assertIsNone(state["lastAccepted"])
        self.assertEqual(state["pending"], 0)
        self.turn("每晚九点提醒我复习")
        when = NOW.replace(hour=21) + timedelta(days=3)
        with patch.object(time, "time", return_value=when.timestamp()):
            with store.connect(self.path) as reopened:
                events.tick(reopened, self.uid, now=when, force=True)
            due = self.state()["wechat"]
            self.assertGreater(due["pending"], 0)
            self.assertNotEqual(due["tag"], state["tag"])
            self.assertTrue(self.deliver())
            self.assertNotIn("context_token", self.sends[0])
            self.assertIn("复习", self.sends[0]["item_list"][0]["text_item"]["text"])
            sent = self.state()["wechat"]
            self.assertIsNone(sent["lastReceived"])
            self.assertEqual(sent["lastAccepted"], when.timestamp())
            accepted = next(r for r in sent["recentNotices"] if r["status"] == "accepted")
            self.assertNotIn("silentSeconds", accepted)
            self.assertIn("当时还没收到你的微信", weixin.notice_line(accepted))
            self.assertEqual(sent["pending"], due["pending"] - 1)
            self.assertNotEqual(sent["tag"], due["tag"])
            self.receive(row["binding"], self.input(42, "你好"))
            self.assertEqual(self.state()["wechat"]["lastReceived"], when.timestamp())
            with patch.object(ilink, "send", side_effect=ilink.Rejected):
                self.assertTrue(self.deliver())
            self.assertEqual(self.state()["wechat"]["status"], "blocked")
            self.assertGreater(self.state()["wechat"]["pending"], 0)
            self.assertIn("微信暂时未接受", self.state()["messages"][-1]["text"])
        self.pair("unlink")
        self.assertNotIn("lastReceived", self.state()["wechat"])

    def test_slow_peer_does_not_hold_other_accounts(self):
        self.bind()
        first = self.peer
        self.peer, self.bot = "other-identity", "other-bot"
        self.bind("other")
        for uid in (self.uid, "other"):
            store.save_message(self.db, uid, "system", store.reply("到时间了", "event"), send=True)
        self.db.commit()
        pause = threading.Event()
        others = threading.Event()
        entered = threading.Event()

        def slow(secret, *_):
            if secret["peer"] == first:
                entered.set()
                pause.wait(5)
            else:
                others.set()

        workers = {}
        with patch.object(ilink, "send", side_effect=slow) as called:
            try:
                weixin.dispatch(self.path, app.ApiError, workers)
                self.assertTrue(entered.wait(2))
                self.assertTrue(others.wait(2))
                weixin.dispatch(self.path, app.ApiError, workers)
            finally:
                pause.set()
                for worker in workers.values():
                    worker.join(5)
            self.assertEqual(called.call_count, 2)
        self.assertFalse(self.queue())

    def test_quoted_reminder_snooze_rechecks_the_task_during_weixin_retry(self):
        self.turn("关闭每日开场")
        self.turn("关闭临期提醒")
        self.turn("关闭主动建议")
        self.bind()
        source = self.turn("查看实验报告")
        self.turn("查看读书笔记")
        added = self.turn("十分钟后再提醒我", replyTo=source["id"])
        self.assertItems(added, "report")
        later = NOW + timedelta(minutes=11)
        with patch("time.time", return_value=later.timestamp()):
            events.tick(self.db, self.uid, now=later, force=True)
            self.db.commit()
            self.assertEqual(len(self.queue()), 1)
            self.assertItems(self.state()["messages"][-1], "report")
            with patch.object(ilink, "send", side_effect=ilink.Unavailable):
                self.assertTrue(self.deliver())
            self.turn("完成实验报告", now=later)
        with patch("time.time", return_value=later.timestamp() + 30):
            self.assertTrue(self.deliver())
            self.assertFalse(self.queue())
            self.assertFalse(self.sends)
            self.assertEqual(self.state()["messages"][-3]["wechatDelivery"]["status"], "unconfirmed")

    def test_pending_deadline_is_checked_again_before_sending(self):
        self.bind()
        self.turn("关闭每日开场")
        when = NOW.replace(hour=15, minute=1)
        with patch.object(time, "time", return_value=when.timestamp()):
            events.tick(self.db, self.uid, now=when, force=True)
            self.db.commit()
            self.assertEqual([r["purpose"] for r in self.queue()], ["deadline"])
            self.turn("勾掉数算第六次作业", now=when)
            self.assertTrue(self.deliver())
            self.assertFalse(self.sends)
            self.assertFalse(self.queue())
            self.turn("撤回", now=when)
            self.turn("把数算第六次作业改到今天17点", now=when)
        later = when + timedelta(hours=1)
        with patch.object(time, "time", return_value=later.timestamp()):
            events.tick(self.db, self.uid, now=later, force=True)
            self.db.commit()
            self.assertEqual(len(self.queue()), 1)
            self.turn("关闭临期提醒", now=later)
            self.assertFalse(self.queue())
            self.assertFalse(self.deliver())

    def test_rule_cancellation_removes_only_its_unsent_nudges(self):
        self.bind()
        self.turn("关闭每日开场")
        self.turn("每晚八点提醒我背单词")
        self.turn("每晚八点提醒我整理书包")
        when = NOW.replace(hour=20)
        with patch.object(time, "time", return_value=when.timestamp()):
            events.tick(self.db, self.uid, now=when, force=True)
            self.db.commit()
            self.assertEqual(len(self.queue()), 2)
            self.turn("查看提醒规则", now=when)
            self.turn("取消第1条提醒", now=when)
            self.assertEqual(len(self.queue()), 1)
            self.assertTrue(self.deliver())
            self.assertIn("整理书包", self.sends[0]["item_list"][0]["text_item"]["text"])

    def test_slow_send_does_not_block_same_account_or_overwrite_relinked_status(self):
        row = self.bind()
        self.receive(row["binding"], self.input(111, "下周有哪些任务"))
        waiting = threading.Event()
        resume = threading.Event()

        def slow(*_):
            waiting.set()
            resume.wait(5)
            raise ilink.Expired()

        workers = {}
        with patch.object(ilink, "send", side_effect=slow):
            try:
                weixin.dispatch(self.path, app.ApiError, workers)
                self.assertTrue(waiting.wait(2))
                started = time.monotonic()
                self.assertEqual(self.turn("查看任务清单")["kind"], "answer")
                self.pair("unlink")
                new = self.bind()
                self.assertNotEqual(row["binding"], new["binding"])
                self.assertLess(time.monotonic() - started, 2)
            finally:
                resume.set()
                for worker in workers.values():
                    worker.join(5)
        self.assertEqual(self.state()["wechat"]["status"], "connected")
        self.assertIsNone(self.state()["wechat"]["lastAccepted"])
        self.assertFalse(self.queue())

    def test_delayed_confirmation_never_accepts_newer_web_question(self):
        row = self.bind()
        message = self.input(123, "确认")
        later = time.time() + 8
        with patch.object(time, "time", return_value=later):
            self.assertEqual(self.turn("把过期任务都删掉")["kind"], "ask")
            before = self.tasks()
            self.receive(row["binding"], message)
            self.assertEqual(before, self.tasks())
            self.assertIn("已经变化", self.state()["messages"][-1]["text"])
            self.turn("确认")
            self.assertEqual(before, self.tasks())

    def test_repairing_does_not_replay_already_processed_weixin_message(self):
        row = self.bind()
        request = self.input(123, "把英语作文推迟一天")
        self.receive(row["binding"], request)
        self.assertEqual(self.tasks()["english"]["due"]["date"], "2026-12-15")
        self.pair("unlink")
        new = self.bind()
        self.receive(new["binding"], request)
        self.assertEqual(self.tasks()["english"]["due"]["date"], "2026-12-15")
        self.assertFalse(self.queue())

    def test_direct_xls_is_previewed_locally_and_confirmed_from_web(self):
        import base64
        import timetable
        from test_timetable import xls

        binding = self.bind()["binding"]
        with patch.object(ilink, "download", return_value=("本学期.XLS", base64.b64decode(xls()))):
            self.receive(binding, self.input(81, "", item_list=[dict(type=4, file_item={})]))
        self.assertEqual(self.state()["messages"][-1]["kind"], "ask")
        self.assertTrue(self.deliver())
        self.assertIn("示例原理", self.sends[0]["item_list"][0]["text_item"]["text"])
        self.assertFalse(timetable.read(self.db, self.uid)["value"])
        self.turn("确认")
        self.assertEqual(len(timetable.read(self.db, self.uid)["value"]), 1)
        self.turn("撤回")
        self.assertFalse(timetable.read(self.db, self.uid)["value"])
        self.assertFalse(self.db.execute("SELECT 1 FROM wechat_jobs").fetchone())
