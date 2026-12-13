"""End-to-end contract checks over a real temporary API and SQLite account workspace."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import app
import environment_tools
from butler import events, ilink, store
from test_task_operations import AccountHttpFixture


class ButlerHttpTests(AccountHttpFixture, unittest.TestCase):
    def setUp(self):
        env = patch.dict(
            os.environ,
            NIUMA_ENVIRONMENT="test",
            NIUMA_ENABLE_BUTLER="1",
            NIUMA_BUTLER_WEIXIN="1",
            NIUMA_ENABLE_WECHAT="0",
            NIUMA_PUSH_TEST_USERS="alice",
            NIUMA_BUTLER_MODEL="0",
            NIUMA_BACKGROUND_RECOVERY="0",
        )
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(setattr, app, "DB", app.DB)
        super().setUp()
        self.server.daemon_threads = False  # Join logging after the final HTTP response before cleanup.

    def read(self, user="alice"):
        status, state = self.call("/butler", user=user)
        self.assertEqual(status, 200, state)
        store.VALIDATORS["state"].validate(state)
        return state

    def request(self, text, user="alice", *, state=None):
        state = state or self.read(user)
        return dict(owner=user, revision=state["revision"], turnId=store.token(), text=text)

    def send(self, text, user="alice"):
        status, state = self.call("/butler/turn", self.request(text, user), user)
        self.assertEqual(status, 200, state)
        store.VALIDATORS["state"].validate(state)
        return state

    def test_regular_timer_page_updates_the_same_one_shot_as_chat(self):
        started = self.send("开个三分钟的专注，结束时提醒我交作业")
        self.assertEqual(started["messages"][-1]["changed"], ["focus", "rules"])
        clock = self.call("/workspace?panel=focus")[1]["focus"]
        when = clock["value"]["endsAt"] - 180000

        def write_timer(value, at, rev):
            with patch("focus_history.now_ms", return_value=when + at * 1000):
                code, result = self.call(
                    "/data/focus", dict(owner="alice", value=value, version=rev), "alice", "PUT"
                )
            self.assertEqual((code, result), (200, dict(version=rev + 1)))

        def tick(at):
            with app.connection() as db:
                events.tick(db, "alice", now=datetime.fromtimestamp(when / 1000 + at, store.TZ), force=True)
            return [
                m["text"] for m in self.read()["messages"] if m["kind"] == "event" and "交作业" in m["text"]
            ]

        pause = dict(clock["value"], running=False, remaining=160)
        write_timer(pause, 20, clock["version"])
        self.assertFalse(tick(190))
        self.assertEqual(len(self.read()["rules"]), 1)
        resume = dict(pause, running=True, endsAt=when + 360000)
        write_timer(resume, 200, clock["version"] + 1)
        self.assertFalse(tick(215))
        early = dict(resume, running=False, remaining=0, elapsedSeconds=40, endsAt=when + 220000)
        write_timer(early, 220, clock["version"] + 2)
        later = dict(clock["value"], endsAt=when + 401000)
        write_timer(later, 221, clock["version"] + 3)
        self.assertEqual(len(tick(222)), 1)
        self.assertFalse(self.read()["rules"])
        self.assertEqual(len(tick(405)), 1)
        self.assertFalse(self.read("bob")["messages"])

    def test_session_owner_and_environment_switches(self):
        with patch.dict(os.environ, NIUMA_ENABLE_BUTLER="0"):
            self.assertFalse(self.call("/version")[1]["butler"])
            self.assertEqual(self.call("/butler")[0], 404)
            self.assertEqual(self.call("/butler/open", {"owner": "alice"})[0], 404)
        self.assertTrue(self.call("/version")[1]["butler"])
        self.assertEqual(self.call("/butler", user="logged-out")[0], 401)
        self.assertEqual(self.call("/butler?owner=bob")[0], 409)
        for path in ("open", "seen", "turn", "change", "wechat"):
            request = {"owner": "bob"}
            if path == "turn":
                request = self.request("关闭每日开场", "bob")
            if path == "change":
                request = dict(
                    owner="bob",
                    revision=self.read("bob")["revision"],
                    turnId=store.token(),
                    update=dict(clear="history"),
                )
            if path == "wechat":
                request["operation"] = "start"
            self.assertEqual(self.call("/butler/" + path, request)[0], 409, path)
        self.assertFalse(self.read("bob")["wechat"]["enabled"])
        self.assertTrue(self.read()["wechat"]["enabled"])
        with patch.object(ilink, "start") as start:
            self.assertEqual(
                self.call("/butler/wechat", {"owner": "bob", "operation": "start"}, "bob")[0], 503
            )
            start.assert_not_called()
        self.assertFalse(self.send("每天早上八点提醒我学习", "bob")["rules"])
        self.assertTrue(self.send("每天早上八点提醒我学习")["rules"])
        self.assertEqual(self.call("/butler/turn", dict(self.request("你好"), requestId="unused"))[0], 400)
        self.assertEqual(self.call("/butler/turn", self.request(" "))[0], 400)
        self.assertEqual(self.call("/butler/seen", dict(owner="alice", cursor=True))[0], 400)

    def test_parallel_first_open_poll_and_read_watermark(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            states = list(pool.map(lambda _: self.read(), range(5)))
        self.assertEqual(len({s["revision"] for s in states}), 1)
        with app.connection() as db:
            mid = store.save_message(db, "alice", "system", store.reply("测试开场", "event"))
            other = store.save_message(db, "bob", "system", store.reply("测试收尾", "event"))
        state = self.read()
        self.assertEqual(state["unread"], 1)
        query = "/butler?" + urlencode(
            dict(
                owner="alice",
                revision=state["revision"],
                cursor=mid,
                wechat=state["wechat"]["tag"],
                seen=state["seen"],
            )
        )
        self.assertEqual(self.call(query), (200, dict(owner="alice", unchanged=True)))
        self.assertEqual(self.call("/butler/seen", dict(owner="alice", cursor=other))[1]["seen"], mid)
        self.assertFalse(self.call(query)[1]["unread"])
        self.assertEqual(self.read("bob")["unread"], 1)
        self.assertEqual(self.call("/butler/seen", dict(owner="alice", cursor=0))[1]["seen"], mid)

    def test_idempotent_submission_and_stale_device(self):
        snapshot = self.read()
        create = self.request("新建任务《写摘要》周六晚八点截止", state=snapshot)
        other_tab = self.request("新建任务《旧草稿》", state=snapshot)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: self.call("/butler/turn", create), range(2)))
        self.assertEqual([s for s, _ in replies], [200, 200])
        self.assertEqual(replies[0][1], replies[1][1])
        self.assertEqual(self.call("/butler/turn", dict(create, text="新建任务《另一个》"))[0], 409)
        self.assertEqual(self.call("/butler/turn", other_tab)[0], 409)
        tasks = self.call("/workspace")[1]["tasks"]["value"]
        self.assertEqual([t["title"] for t in tasks], ["写摘要"])
        self.assertEqual(len(self.read()["messages"]), 2)
        self.assertFalse(self.read("bob")["messages"])
        self.assertNotIn("tasks", self.call("/workspace", user="bob")[1])
        self.assertEqual(self.send("撤回")["messages"][-1]["kind"], "done")
        self.assertTrue(self.call("/workspace")[1]["tasks"]["value"][0]["recycleBin"])

    def test_sensitive_text_redacted_and_pending_pair_revoked_after_password_change(self):
        with app.connection() as db:
            db.execute(
                "UPDATE users SET hash=? WHERE id=?", (app.password_hash("Old-Fixture-1", "00" * 16), "alice")
            )
        value = self.send("改密码到 Fixture-private-888")
        self.assertEqual(value["messages"][-1]["links"][0]["target"], "password")
        self.assertNotIn("Fixture-private", json.dumps(value))
        with app.connection() as db:
            payloads = db.execute(
                "SELECT payload FROM butler_messages WHERE user_id=?", ("alice",)
            ).fetchall()
            self.assertFalse(any("Fixture-private" in row[0] for row in payloads))
        with patch.object(
            ilink, "start", return_value=dict(qrcode="fixture", qrcode_img_content="https://example.invalid")
        ):
            pair = self.call("/butler/wechat", dict(owner="alice", operation="start"))[1]
        self.assertEqual(
            self.call("/auth/password", dict(currentPassword="Old-Fixture-1", newPassword="New-Fixture-2"))[
                0
            ],
            200,
        )
        with patch.object(ilink, "poll") as poll:
            result = self.call("/butler/wechat", dict(owner="alice", operation="poll", ticket=pair["ticket"]))
            self.assertEqual(result, (200, dict(status="expired")))
            poll.assert_not_called()
        self.assertFalse(self.read()["wechat"]["linked"])
        self.assertNotEqual(self.read()["revision"], value["revision"])

    def test_clear_history_and_test_account_reset_have_distinct_effects(self):
        self.send("以后叫我小青")
        self.send("以后有新作业告诉我")
        self.send("新建任务《写摘要》")
        self.send("以后叫我小蓝", "bob")
        update = dict(
            owner="alice",
            revision=self.read()["revision"],
            turnId=store.token(),
            update=dict(clear="history"),
        )
        result = self.call("/butler/change", update)[1]
        self.assertEqual(len(result["messages"]), 1)
        self.assertEqual(result["preferences"]["address"], "小青")
        self.assertEqual(len(result["rules"]), 1)
        self.assertEqual(len(self.call("/workspace")[1]["tasks"]["value"]), 1)
        before = self.request("新建任务《旧草稿》")
        self.assertEqual(
            self.call(
                environment_tools.RESET_URL.removeprefix("/api"), dict(confirm=True, accountId="alice")
            )[0],
            200,
        )
        self.assertEqual(self.call("/butler/turn", before)[0], 401)
        with app.connection() as db:
            empty = store.read_state(db, "alice")
        self.assertNotEqual(empty["revision"], before["revision"])
        self.assertEqual(empty["preferences"], store.DEFAULTS)
        self.assertFalse(empty["rules"] or empty["messages"])
        self.assertEqual(self.read("bob")["preferences"]["address"], "小蓝")
