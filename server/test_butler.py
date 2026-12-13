"""Semantic acceptance checks: compare actual account data before and after each turn."""

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator
import app
import push_schedule
import task_operations
from butler import catalog, engine, events, language, store


NOW = datetime(2026, 12, 15, 11, 0, tzinfo=store.TZ)  # Tuesday
ROOT = Path(__file__).resolve().parents[1]


def task(key, title, course="", days=0, **fields):
    due = dict(date=(NOW.date() + timedelta(days=days)).isoformat(), precision="datetime", time="16:00")
    return dict(
        dict(
            id=key,
            title=title,
            course=course,
            status="not_started",
            priority="medium",
            source="教学网",
            description="",
            plans=[],
            subtasks=[],
            due=due,
        ),
        **fields,
    )


def fixtures():
    return [
        task("alg", "第六次作业", "数算 A"),
        task("lin", "第六次作业", "线代", 1),
        task("report", "实验报告", "物理", 7),
        task("outline", "讨论提纲", "生物", -2),
        task("english", "英语作文", "英语", -1),
        task("notes", "读书笔记", "文学", status="in_progress"),
        task("survey", "调研计划", "社会学", due=None, priority="high"),
        task("done", "自测练习", "数算 A", 2, status="completed", completedAt="2026-12-14"),
        task(
            "notice",
            "第八次作业延期通知",
            "数算 A",
            6,
            content_type="notice",
            recognitionHistory=[dict(noticeType="postpone")],
        ),
        task("eighth", "第八次作业", "数算 A", 1),
    ]


class ButlerCase(unittest.TestCase):
    def setUp(self):
        self.uid = "student"
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "test.sqlite3"
        for change in (
            patch.object(app, "DB", self.path),
            patch.dict(
                os.environ,
                NIUMA_ENVIRONMENT="test",
                NIUMA_BUTLER_MODEL="0",
                NIUMA_ENABLE_BUTLER="1",
                NIUMA_BUTLER_WEIXIN="0",
                NIUMA_PUSH_TEST_USERS="student other",
                NIUMA_ENABLE_SCHEDULED_SYNC="0",
                NIUMA_ENABLE_MANUAL_MATERIALS="1",
            ),
        ):
            change.start()
            self.addCleanup(change.stop)
        app.initialize(recover=False)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        for uid in (self.uid, "other"):
            self.db.execute(
                "INSERT INTO users VALUES(?,?,?,?,?)", (uid, uid + "@example.test", "小余", "", "")
            )
            store.account(self.db, uid)
            self.db.execute(
                "INSERT INTO workspace VALUES(?,?,?,?)", (uid, "tasks", store.encode(fixtures()), 1)
            )
        self.db.commit()

    def state(self, uid=None):
        return store.read_state(self.db, uid or self.uid)

    def body(self, text, **extra):
        value = dict(owner=self.uid, turnId=store.token(), text=text, revision=self.state()["revision"])
        return dict(value, **extra)

    def turn(self, text="", *, channel="web", now=NOW, **extra):
        body = self.body(text, **extra)
        state = engine.execute(self.db, self.uid, body, app.ApiError, channel=channel, now=now)
        store.VALIDATORS["state"].validate(state)
        self.assertEqual(state["messages"][-1]["role"], "assistant")
        return state["messages"][-1]

    def tasks(self, uid=None):
        return {t["id"]: t for t in task_operations.workspace(self.db, uid or self.uid)["value"]}

    def replace(self, rows):
        self.db.execute(
            "UPDATE workspace SET value=?,version=version+1 WHERE user_id=? AND name='tasks'",
            (store.encode(rows), self.uid),
        )
        self.db.commit()

    def assertItems(self, message, *keys):
        self.assertCountEqual([t["id"] for t in message.get("items", [])], keys, message)

    def business(self):
        return [
            self.db.execute(
                "SELECT name,value,version FROM workspace WHERE user_id=? ORDER BY name", (self.uid,)
            ).fetchall(),
            self.state()["preferences"],
            self.state()["rules"],
            push_schedule.read(self.db, self.uid),
            self.db.execute("SELECT name FROM users WHERE id=?", (self.uid,)).fetchone()[0],
        ]


class ConversationTests(ButlerCase):
    def test_contract_examples(self):
        Draft202012Validator.check_schema(store.SCHEMA)
        samples = json.loads((ROOT / "contracts/examples/butler-v01.json").read_text())
        for kind, sample in samples.items():
            store.VALIDATORS[kind].validate(sample)
            Draft202012Validator(store.SCHEMA).validate(sample)
        self.assertEqual(
            set(catalog.LABELS), set(store.SCHEMA["$defs"]["link"]["properties"]["target"]["enum"])
        )

    def test_deadlines_scope_and_summary(self):
        cases = {
            "下周有哪些截止": ["report"],
            "哪些已经过期": ["english", "outline"],
            "明天的数算作业": ["eighth"],
            "今天和明天还有几项没做完": ["alg", "notes", "lin", "eighth"],
            "今天还有什么没搞定": ["alg", "notes"],
            "今天日程": ["alg", "notes"],
            "下周我的课都有哪些作业要交": ["report"],
            "查一下今天下午要交什么": ["alg", "notes"],
            "未完成且没写时间的任务": ["survey"],
            "查看已完成的全部任务": ["done"],
            "还没开始的高优先级任务": ["survey"],
            "今天有哪些进行中的任务": ["notes"],
            "看看未读通知": ["notice"],
        }
        before = self.business()
        for text, ids in cases.items():
            with self.subTest(text=text):
                self.assertItems(self.turn(text), *ids)
                self.assertEqual(self.business(), before)
        answer = self.turn("本周有几门课需要我做作业？")
        self.assertIn("数算 A 2 项", "".join(answer.get("details", [])))

    def test_clarification_survives_new_connection_and_device(self):
        before = self.tasks()
        msg = self.turn("把第六次作业勾掉")
        self.assertEqual(msg["kind"], "ask")
        self.assertItems(msg, "alg", "lin")
        self.assertEqual(before, self.tasks())
        self.db.close()
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        msg = self.turn("线代的", channel="wechat")
        self.assertItems(msg, "lin")
        after = self.tasks()
        self.assertEqual(after["lin"]["status"], "completed")
        self.assertEqual([k for k in before if before[k] != after[k]], ["lin"])
        self.assertEqual(self.tasks("other"), before)
        self.assertIn("没有能唯一对应", self.turn("刚才这项我在教学网交了吗")["text"])
        self.turn("撤回")
        self.assertEqual(before, self.tasks())

    def test_create_edit_delete_restore_and_undo(self):
        original = self.tasks()
        result = self.turn("新建任务《合同课研究小论文》下周五晚上9点截止")
        key = result["items"][0]["id"]
        expected = self.tasks()[key]
        self.assertEqual(expected["due"]["date"], "2026-12-25")
        self.assertEqual(expected["due"]["time"], "21:00")
        self.turn("把它的标题改成《案例分析》")
        self.turn("把它的备注改为附上课件出处")
        self.turn("把它改到星期四晚上九点半")
        current = self.tasks()[key]
        self.assertEqual(
            (current["title"], current["description"], current["due"]["time"]),
            ("案例分析", "附上课件出处", "21:30"),
        )
        self.turn("删除它")
        self.assertTrue(self.tasks()[key].get("recycleBin"))
        self.turn("恢复它")
        self.assertFalse(self.tasks()[key].get("recycleBin"))
        for _ in range(5):
            self.turn("撤回")
        self.assertEqual(self.tasks()[key], expected)
        self.turn(undo=result["id"])
        self.assertTrue(self.tasks()[key].get("recycleBin"))
        self.assertEqual(original, self.tasks("other"))

    def test_batch_creation_is_reviewed_once_and_reversible_across_channels(self):
        initial = self.business()
        decision = self.turn("新建任务《复习代数》和《准备实验》周五交")
        self.assertEqual(decision["kind"], "ask")
        self.assertEqual(self.business(), initial)
        self.assertEqual(len(decision["details"]), 2)
        for line, title in zip(decision["details"], ("复习代数", "准备实验")):
            self.assertIn(title, line)
            self.assertIn("2026-12-18", line)
        version = store.version(self.db, self.uid)
        result = self.turn("确认", channel="wechat")
        self.assertEqual(result["kind"], "done")
        self.assertEqual(store.version(self.db, self.uid), version + 1)
        keys = [t["id"] for t in result["items"]]
        self.assertEqual([self.tasks()[key]["title"] for key in keys], ["复习代数", "准备实验"])
        self.assertEqual(self.tasks("other"), {t["id"]: t for t in fixtures()})
        self.assertEqual(self.turn("撤销")["kind"], "done")
        self.assertTrue(all(self.tasks()[key]["recycleBin"] for key in keys))

    def test_separate_dates_and_one_common_reminder_in_new_lists(self):
        preview = self.turn("帮我建两条任务，周三做题，周四整理")
        self.assertEqual(preview["kind"], "ask")
        tasks = self.turn("确认")["items"]
        self.assertEqual(
            [(t["title"], t["date"]) for t in tasks], [("做题", "2026-12-16"), ("整理", "2026-12-17")]
        )
        prompt = self.turn(
            "添加待办《项目一、二的反馈》、《整理实验记录》都在下周一晚上八点交，提前一小时提醒我"
        )
        self.assertEqual(prompt["kind"], "ask")
        self.assertTrue(all("20:00" in d and "1 小时" in d for d in prompt["details"]))
        result = self.turn("确认", channel="wechat")
        self.assertEqual([t["title"] for t in result["items"]], ["项目一、二的反馈", "整理实验记录"])
        self.assertEqual(len(self.state()["rules"]), 2)
        self.turn("撤回")
        self.assertFalse(self.state()["rules"])

    def test_batch_creation_aborts_on_stale_input_and_on_late_alarm(self):
        preview = "新建任务《写报告》和《订教室》明天下午三点交"
        self.assertEqual(self.turn(preview)["kind"], "ask")
        self.replace(fixtures() + [task("concurrent", "新任务")])
        before = self.business()
        self.assertEqual(self.turn("确认")["kind"], "error")
        self.assertEqual(self.business(), before)
        self.turn(preview)
        self.turn("算了")
        self.turn("确认")
        self.assertEqual(self.business(), before)
        self.assertEqual(
            self.turn("新建任务《A》明天九点交，提前一小时提醒我；《B》今天九点交，提前一小时提醒我")["kind"],
            "ask",
        )
        self.assertEqual(self.turn("确认")["kind"], "error")
        self.assertEqual(self.business(), before)

    def test_declared_count_and_unresolved_dates_never_create_a_partial_list(self):
        for phrase in [
            "我下周交高数报告，明天交英语作文，帮我记一下",
            "新建三项任务《答辩》和《复习》",
            "添加两个待办：周五写代码",
            "新建任务 写《活着》和《围城》的读后感",
            "创建任务《作文》跟《物理》分别是下周和这个月月底",
            "帮我添加待办《笔记》和《笔记》",
            "新建任务《A》和《B》还有第三项",
        ]:
            with self.subTest(phrase=phrase):
                before = self.business()
                self.assertEqual(self.turn(phrase)["kind"], "ask")
                self.turn("确认")
                self.assertEqual(self.business(), before)
        single = self.turn("新建任务《英语和汉语、法语对照作业》，明天下午三点")
        self.assertEqual(single["items"][0]["title"], "英语和汉语、法语对照作业")
        self.assertEqual(single["items"][0]["time"], "15:00")

    def test_titles_inside_longer_phrases_and_counted_lists(self):
        single = self.turn("新建一个待办，周日写《围城》读书笔记")
        self.assertEqual(single["items"][0]["title"], "写《围城》读书笔记")
        self.assertEqual(single["items"][0]["date"], "2026-12-20")
        prompt = self.turn("添加三条任务：整理 PPT、交报告和查文献")
        self.assertEqual(prompt["kind"], "ask")
        self.assertEqual(len(prompt["details"]), 3)
        self.turn("取消")
        self.turn("新建任务")
        pending = self.turn("《三天前的回忆》和《收好手稿》明晚八点截止", channel="wechat")
        self.assertEqual(pending["kind"], "ask")
        self.assertIn("2026-12-16 20:00", pending["details"][0])
        self.assertEqual(self.turn("确认")["items"][0]["title"], "三天前的回忆")

    def test_batch_cancel_confirmation_staleness_and_all_or_nothing_undo(self):
        original = self.tasks()
        self.turn("看看哪些已经过期")
        prompt = self.turn("把这些都改到明天")
        self.assertItems(prompt, "english", "outline")
        self.assertEqual(prompt["kind"], "ask")
        self.turn("取消")
        self.turn("确认")
        self.assertEqual(original, self.tasks())
        self.turn("把过期未完成的都改到明天")
        self.replace(fixtures() + [task("new", "资料下载", days=-1)])
        self.assertEqual(self.turn("确认")["kind"], "error")
        self.assertEqual(self.tasks()["english"], original["english"])
        self.turn("把过期未完成的都改到明天")
        answer = self.turn("确认", channel="wechat")
        self.assertItems(answer, "english", "outline", "new")
        changed = self.tasks()
        changed["english"]["description"] = "另一台设备编辑过了"
        self.replace(list(changed.values()))
        self.assertEqual(self.turn(undo=answer["id"])["kind"], "error")
        self.assertEqual(self.tasks(), changed)

    def test_recall_uses_only_own_recent_channel_and_skips_sensitive_conversations(self):
        self.turn("帮我修改密码为虚构占位内容", channel="wechat")
        self.turn("把物理实验报告改到明晚六点", channel="wechat")
        self.turn("新建任务《给班委交材料》", channel="web")
        before = self.business()
        history = self.turn("我在微信聊了什么")
        self.assertIn("实验报告", "".join(history["details"]))
        self.assertNotIn("虚构占位内容", store.encode(history))
        self.assertNotIn("给班委交材料", store.encode(history))
        self.assertIn("给班委交材料", store.encode(self.turn("我在网页说过什么", channel="wechat")))
        self.assertIn("物理实验报告", store.encode(self.turn("上次你帮我做了哪些操作")))
        self.assertEqual(before, self.business())
        self.assertFalse(self.state("other")["messages"])
        self.turn("清空对话")
        self.turn("确认")
        self.assertNotIn("实验报告", store.encode(self.turn("我在微信聊了什么")))

    def test_past_tense_questions_are_read_only_and_task_names_are_data(self):
        before = self.business()
        for phrase in ("昨天我删除了什么", "你昨天把哪些改成已完成了", "我在微信删掉了哪些作业"):
            result = self.turn(phrase)
            self.assertEqual(result["kind"], "answer", phrase)
            self.assertIn("保留的对话", result["text"])
            self.assertIn("没有等待确认", self.turn("确认")["text"])
        self.assertEqual(before, self.business())
        self.assertEqual(self.turn("新建任务 查看微信聊天记录")["items"][0]["title"], "查看微信聊天记录")
        self.assertEqual(self.turn("新建任务 导入课表")["items"][0]["title"], "导入课表")
        self.assertEqual(self.turn("打开课表")["kind"], "guide")

    def test_short_follow_ups_filter_a_list_but_a_new_question_replaces_it(self):
        self.turn("这周的待办")
        self.assertItems(self.turn("数算", channel="wechat"), "alg", "eighth")
        self.assertItems(self.turn("明天的"), "eighth")
        self.assertItems(self.turn("今天要做什么"), "alg", "notes")
        self.assertItems(self.turn("那明天呢"), "eighth", "lin")
        self.assertItems(self.turn("把今天的未开始和进行中列一下"), "alg", "notes")
        self.assertItems(self.turn("只看没开始的"), "alg")
        self.assertItems(self.turn("接下来48小时内到点的作业"), "alg", "notes", "eighth", "lin")
        self.assertItems(self.turn("还剩24到36小时就到期的任务"), "eighth", "lin")

    def test_spoken_status_questions_are_reads_and_unclear_groups_do_not_change_anything(self):
        before = self.business()
        for words in (
            "读书笔记完成了没",
            "英语作文写完没有呀",
            "数算第六次作业勾掉了吗",
            "刚才谁把早报取消了",
            "谁把晚报暂停了",
            "不许现在就关闭晨报",
            "把本周的过期和未开始的都改到明天",
            "今天要交的三样都勾一下",
        ):
            self.assertNotIn(self.turn(words)["kind"], ("done", "queued"), words)
            self.turn("确认", channel="wechat")
            self.assertEqual(self.business(), before, words)
        self.assertIn("进行中", store.encode(self.turn("读书笔记完成了没")))
        self.assertEqual(self.turn("英语作文已交，标成已完成吧")["kind"], "done")
        self.assertEqual(self.tasks()["english"]["status"], "completed")

    def test_query_uses_the_requested_calendar_field(self):
        before = self.tasks()
        self.assertItems(self.turn("今天我完成了什么任务"))
        self.assertItems(self.turn("昨天我做完了几项"), "done")
        self.assertItems(self.turn("这周我完成了哪些任务"), "done")
        self.assertItems(self.turn("明天要完成的作业有哪些"), "lin", "eighth")
        self.assertItems(self.turn("昨天标记完成的是哪几项"), "done")
        self.assertEqual(before, self.tasks())
        created = self.turn("新建任务《写摘要》下周三截止")["items"][0]["id"]
        self.assertItems(self.turn("今天我新建了几项任务"), created)
        self.assertItems(self.turn("今天到期的任务"), "alg", "notes")

    def test_non_instruction_matrix_preserves_saved_data(self):
        before = self.business()
        for template in (
            "我不想{}",
            "刚刚谁{}了",
            "还没{}呀",
            "{}了没有",
            "没说过要{}",
            "我可没有要你{}",
            "我不会{}",
        ):
            for operation in (
                "关闭作业提醒",
                "取消晚报",
                "把学习时间设成晚上七点到九点",
                "停止定时同步",
                "把调研计划改到明天",
                "勾掉英语作文",
                "删除读书笔记",
            ):
                phrase = template.format(operation)
                with self.subTest(phrase=phrase):
                    turn = store.Turn(self.db, self.uid, self.body(phrase), app.ApiError, now=NOW)
                    answer = engine.process(turn)
                    self.assertNotIn(answer["kind"], ("done", "queued"))
                    self.assertEqual(before, self.business())

    def test_device_controls_are_distinct_from_account_schedules_and_notice_state(self):
        before = self.business()
        for text in ("开启系统推送", "关闭系统推送"):
            self.assertEqual(self.turn(text)["links"][0]["target"], "push")
        self.assertEqual(self.turn("查看微信连接")["links"][0]["target"], "wechat")
        self.assertEqual(self.business(), before)
        self.assertEqual(self.turn("你能帮我把所有未读通知都设为已读吗")["kind"], "ask")
        self.assertEqual(self.business(), before)
        read = self.turn("确认", channel="wechat")
        self.assertItems(read, "notice")
        self.assertIn("已读", read["text"])
        unread = self.turn("把已读通知改回未读")
        self.assertItems(unread, "notice")
        self.assertIn("标为未读", unread["text"])
        self.assertEqual(self.tasks()["notice"]["status"], "not_started")
        self.turn("记住我周末喜欢上午十点到下午三点学习")
        value, _ = store.workspace(self.db, self.uid, "availability", {})
        self.assertEqual(value, dict(weekdays=[0, 6], startTime="10:00", endTime="15:00"))

    def test_memory_can_be_edited_from_a_different_channel(self):
        self.turn("记住我周末喜欢去图书馆")
        self.assertEqual(self.turn("把第一条记忆改成周末喜欢跑步", channel="wechat")["kind"], "ask")
        self.turn("确认")
        self.assertEqual(self.state()["preferences"]["notes"], ["周末喜欢跑步"])
        self.turn("撤回")
        self.assertIn("去图书馆", self.state()["preferences"]["notes"][0])
        self.turn("记住我不喜欢太长的回答")
        self.assertEqual(self.state()["preferences"]["tone"], "简短")

    def test_clear_conversation_keeps_preferences(self):
        self.turn("以后叫我阿余")
        self.turn("以后有新作业就告诉我")
        self.turn("删除实验报告")
        self.assertEqual(self.turn("清空对话记录")["kind"], "ask")
        self.turn("确认")
        state = self.state()
        self.assertEqual(len(state["messages"]), 1)
        self.assertEqual(state["preferences"]["address"], "阿余")
        self.assertEqual(len(state["rules"]), 1)
        self.assertNotIn("undo", state["messages"][0])
        self.assertTrue(self.tasks()["report"].get("recycleBin"))

    def test_questions_negation_and_quotes_never_mutate(self):
        baseline = self.business()
        for text in (
            "别关闭作业提醒",
            "取消关闭每日开场",
            "我不想关闭作业提醒",
            "不要打开作业提醒",
            "实验报告还没完成",
            "读书笔记其实没有做完",
            "第六次作业不是已经完成了吗？",
            "先不删除英语作文",
            "别把实验报告改到明天",
            "不要开始专注",
            "取消删除实验报告",
            "任务“删除讨论提纲”什么时候截止",
            "《关闭每日收尾》是什么任务？",
            "你能说下作业提醒是不是开着吗",
            "每日开场关了吗",
            "我专注计时结束了吗",
            "能不能先别勾掉英语作文",
            "帮我看看“开始专注”这四个字",
            "我说的是“删除英语作文”这句话",
            "如果把英语作文删了会怎么样",
            "能不能把实验报告延期一天",
            "把实验报告改到明天？",
            "把英语作文删除并把讨论提纲标为完成",
            "我想知道能否新建一个作业",
            "先关掉每日开场，再开启每日收尾",
            "明天要交实验报告，不要改动清单",
        ):
            with self.subTest(text=text):
                self.turn(text)
                self.assertEqual(self.business(), baseline)
                self.turn("取消")
                # Continue checking all inputs even after a regression.
                baseline = self.business()

    def test_quoted_names_are_data_not_actions(self):
        for name in ("提醒我按时复习", "专注力练习", "打开窗户", "删除讨论提纲", "关闭每日收尾"):
            with self.subTest(name=name):
                response = self.turn(f"新建任务《{name}》，明天截止")
                self.assertEqual(response["kind"], "done", response)
                key = response["items"][0]["id"]
                self.assertEqual(self.tasks()[key]["title"], name)
                self.turn(f"把《{name}》改到后天")
                self.assertEqual(self.tasks()[key]["due"]["date"], "2026-12-17")
                self.assertItems(self.turn(f"查看《{name}》详情"), key)
        self.assertFalse(self.state()["rules"])
        self.assertTrue(self.state()["preferences"]["evening"])
        self.assertFalse(self.tasks()["outline"].get("recycleBin"))

    def test_tentative_and_model_plans_require_specific_consent(self):
        result = self.turn("能不能把实验报告推迟一天？")
        self.assertEqual(result["kind"], "ask")
        self.assertItems(result, "report")
        self.turn("嗯")
        self.assertEqual(self.tasks()["report"]["due"]["date"], "2026-12-23")
        with patch.object(language, "translate", return_value="把《英语作文》改到明天"):
            msg = self.turn("劳驾把英文那篇挪一下呗")
        self.assertEqual(msg["kind"], "ask")
        self.assertItems(msg, "english")
        self.assertIn("2026-12-16", msg["text"])
        self.turn("取消")
        self.assertEqual(self.tasks()["english"]["due"]["date"], "2026-12-14")
        with patch.object(language, "translate", return_value="确认"):
            self.assertEqual(self.turn("啊哈")["kind"], "ask")

    def test_student_phrasings_preserve_scope_and_use_confirmation_when_needed(self):
        self.assertItems(self.turn("帮我瞧瞧接下来一周最着急的课业"), "alg")
        self.assertItems(self.turn("下个礼拜有啥 DDL"), "report")
        self.assertItems(self.turn("这周还有啥没写完的呀"), "alg", "notes", "english", "lin", "eighth")
        upcoming = self.turn("周五前得交的还有什么")
        self.assertIn("今天至周五（含）", upcoming["text"])
        self.assertItems(upcoming, "alg", "notes", "lin", "eighth")
        self.assertItems(
            self.turn("周五前得交的还有什么，包括已过期的"),
            "outline",
            "english",
            "alg",
            "notes",
            "lin",
            "eighth",
        )
        self.assertItems(self.turn("查查数算的第六次作业"), "alg")
        self.assertItems(self.turn("先把它放到下周三晚上九点"), "alg")
        self.assertEqual(self.tasks()["alg"]["due"]["time"], "21:00")
        self.assertEqual(self.tasks()["alg"]["due"]["date"], "2026-12-23")
        self.assertItems(self.turn("把读书笔记的优先级调高"), "notes")
        self.assertEqual(self.tasks()["notes"]["priority"], "high")
        self.turn("把英语作文加个备注：查重")
        self.turn("给英语作文追加备注：提交前润色")
        self.assertEqual(self.tasks()["english"]["description"], "查重\n提交前润色")
        self.assertEqual(self.turn("我英语作文写好了")["kind"], "ask")
        self.turn("确认？")
        self.assertEqual(self.tasks()["english"]["status"], "not_started")
        self.turn("确认")
        self.assertEqual(self.tasks()["english"]["status"], "completed")
        started = self.turn("开始一个25分钟专注，关联到《实验报告》")
        self.assertItems(started, "report")
        self.assertEqual(started["focusMinutes"], 25)
        self.assertIn("还剩", self.turn("还有几分钟")["text"])
        self.turn("结束计时")
        self.assertEqual(self.turn("开始25分钟的番茄钟")["kind"], "done")
        self.assertEqual(self.turn("我的头像在哪换")["links"][0]["target"], "avatar")

    def test_student_batch_status_is_a_qualifier_not_an_action(self):
        before = self.tasks()
        for query in ("把数算未完成的作业都打勾", "把数算没做完的作业全都勾选"):
            confirm = self.turn(query)
            self.assertEqual(confirm["kind"], "ask", confirm)
            self.assertItems(confirm, "alg", "eighth")
            self.assertEqual(self.tasks(), before)
            self.assertItems(self.turn("当然可以", channel="wechat"), "alg", "eighth")
            self.assertEqual([k for k, t in self.tasks().items() if t != before[k]], ["alg", "eighth"])
            self.turn("撤回")
        self.assertItems(self.turn("有哪些已经完成的任务"), "done")
        self.assertEqual(self.tasks(), before)

    def test_multi_course_phrases_are_all_or_nothing(self):
        before = self.tasks()
        message = self.turn("把物理实验报告和英语作文勾掉")
        self.assertEqual(message["kind"], "ask")
        self.assertItems(message, "report", "english")
        self.turn("取消")
        for phrase in (
            "删掉英语作文和不存在的资料",
            "把物理实验报告和不存在的文章勾掉",
            "先别把物理实验报告和英语作文勾掉",
        ):
            self.turn(phrase)
            self.turn("确认")
            self.assertEqual(before, self.tasks(), phrase)
        self.turn("把物理实验报告和英语作文都勾掉")
        self.assertItems(self.turn("确认"), "report", "english")

    def test_question_and_preference_do_not_change_unrelated_settings(self):
        before = self.business()
        for phrase in ("谁设置了一小时的作业提醒", "是谁把我的早报关了", "我之前有没有要求关闭作业通知"):
            self.turn(phrase)
            self.assertEqual(self.business(), before, phrase)
        self.turn("跟我说话温柔一点")
        self.assertEqual(self.state()["preferences"]["tone"], "温柔")
        self.assertFalse(self.state()["rules"])

    def test_negated_settings_and_unrelated_proposals_are_inert(self):
        for text in (
            "我不想关作业提醒",
            "别打开每日开场",
            "先不要关掉微信推送",
            "暂不启用定时同步",
            "我没说要删除实验报告",
            "假如把所有作业都勾掉会怎么样",
        ):
            with self.subTest(text=text):
                before = self.business()
                self.turn(text)
                self.assertEqual(self.business(), before)
        self.turn("删除第六次作业")
        before = self.tasks()
        self.turn("不要选第二项")
        self.turn("确认")
        self.assertEqual(self.tasks(), before)

    def test_preferences_handle_two_durations_and_routine(self):
        question = self.turn("每次专注40分钟，休息10分钟")
        self.assertEqual(question["kind"], "ask")
        self.assertEqual(self.state()["preferences"]["focusMinutes"], 25)
        self.turn("确认")
        self.assertEqual(self.state()["preferences"]["focusMinutes"], 40)
        self.turn("关掉每日收尾")
        self.assertEqual(self.turn("起床时间记成早上八点，晚上十一点睡觉")["kind"], "ask")
        self.turn("确认", channel="wechat")
        prefs = self.state()["preferences"]
        self.assertEqual(
            (prefs["morningAt"], prefs["eveningAt"], prefs["evening"]), ("08:00", "22:30", False)
        )
        self.assertIn("十一点", prefs["notes"][-1])
        self.assertItems(self.turn("下周的任务"), "report")

    def test_security_actions_are_guidance_only_and_secret_is_not_stored(self):
        before = self.business()
        with patch.object(language, "translate", side_effect=AssertionError("must not call model")):
            for text, target in (
                ("修改密码", "password"),
                ("给我改邮箱", "account"),
                ("我要注销账号", "account"),
                ("换绑定邮箱", "account"),
                ("我想换绑学校邮箱", "account"),
                ("校园邮箱怎么重新绑定", "account"),
                ("把教学网账号改了", "credentials"),
                ("教学网密码", "credentials"),
                ("邮箱导入授权码", "mail"),
                ("删除牛马管理器账号", "account"),
            ):
                msg = self.turn(text + " 测试私密内容")
                self.assertEqual((msg["kind"], msg["links"][0]["target"]), ("guide", target))
        self.assertEqual(self.business(), before)
        self.assertNotIn("测试私密内容", store.encode(self.state()))

    def test_idempotence_and_revision_guard(self):
        body = self.body("新增任务 归还图书")
        initial = engine.execute(self.db, self.uid, body, app.ApiError, now=NOW)
        replay = engine.execute(self.db, self.uid, body, app.ApiError, now=NOW)
        self.assertEqual(initial, replay)
        for bad in (
            dict(body, owner="other"),
            dict(body, text="删除英语作文"),
            dict(body, turnId=store.token()),
        ):
            with self.assertRaises(app.ApiError) as caught:
                engine.execute(self.db, self.uid, bad, app.ApiError, now=NOW)
            self.assertEqual(caught.exception.status, 409)
        self.assertEqual(len(self.tasks()), 11)
        self.assertEqual(len(self.tasks("other")), 10)


class CasualRequestTests(ButlerCase):
    def test_create_from_event_first_requests_without_instruction_words(self):
        for phrase, title, day, clock in (
            ("明天八点要去开组会，帮我加日程", "去开组会", "2026-12-16", "08:00"),
            ("后天下午两点有个双选会，记一下哈", "双选会", "2026-12-17", "14:00"),
            ("我下周二交数据结构大作业，帮我记着", "交数据结构大作业", "2026-12-22", None),
            ("周五有场答辩，记到日历里吧", "答辩", "2026-12-18", None),
            ("记一下有机化学作业明天下午三点交", "交有机化学作业", "2026-12-16", "15:00"),
            ("记个事儿，下周三我得跟导师开会", "跟导师开会", "2026-12-23", None),
        ):
            with self.subTest(phrase=phrase):
                result = self.turn(phrase)
                self.assertEqual(result["kind"], "done", result)
                row = self.tasks()[result["items"][0]["id"]]
                self.assertEqual(
                    (row["title"], row["due"]["date"], row["due"].get("time")), (title, day, clock)
                )

    def test_ask_for_missing_clock_and_inherit_the_stated_period_across_channels(self):
        before = self.business()
        m = self.turn("帮我记个事儿，周五晚上之前写完实验报告")
        self.assertEqual(m["kind"], "ask")
        self.assertIn("《写完实验报告》", m["text"])
        self.assertEqual(self.turn("确认")["kind"], "ask")
        self.assertEqual(self.business(), before)
        r = self.turn("八点半吧", channel="wechat")
        saved = self.tasks()[r["items"][0]["id"]]
        self.assertEqual(saved["title"], "写完实验报告")
        self.assertEqual(saved["due"]["time"], "20:30")
        self.assertEqual(saved["due"]["date"], "2026-12-18")
        self.assertEqual(self.turn("新建任务《周五晚上的会》明早")["kind"], "ask")
        second = self.turn("九点")
        self.assertEqual(second["items"][0]["time"], "09:00")
        self.assertEqual(second["items"][0]["title"], "周五晚上的会")
        self.assertEqual(self.turn("新建任务《改到下午》下周五")["kind"], "done")
        self.assertEqual(self.turn("添加任务《晚上》明天中午")["items"][0]["time"], "12:00")

    def test_retiming_does_not_silently_keep_a_contradictory_clock(self):
        before = self.business()
        m = self.turn("把物理实验报告改到周五晚上")
        self.assertEqual(m["kind"], "ask")
        self.assertItems(m, "report")
        self.assertEqual(self.business(), before)
        self.assertEqual(self.turn("七点一刻", channel="wechat")["kind"], "done")
        self.assertEqual(self.tasks()["report"]["due"]["time"], "19:15")
        self.assertEqual(self.turn("把实验报告的截止时间延到这周五下午五点半谢谢")["kind"], "ask")
        self.assertEqual(self.tasks()["report"]["due"]["time"], "19:15")
        self.assertEqual(self.turn("确认", channel="wechat")["kind"], "done")
        self.assertEqual(self.tasks()["report"]["due"]["time"], "17:30")
        self.assertEqual(self.turn("把它改到明早")["kind"], "ask")
        self.assertEqual(self.turn("只留日期")["kind"], "done")
        self.assertFalse(self.tasks()["report"]["due"].get("time"))
        self.assertEqual(self.turn("把数算第六次作业改到明晚")["kind"], "ask")
        self.replace(fixtures())
        self.assertEqual(self.turn("九点")["kind"], "error")
        self.assertEqual(self.tasks(), self.tasks("other"))

    def test_ambiguous_multi_and_negated_dates_do_not_write(self):
        original = self.business()
        for text in (
            "新建任务《草稿》和《终稿》明晚",
            "新建任务《校对》周四下午，周五交",
            "新建任务《日记》周五上午或晚上",
            "明天下午有讲座，不用帮我记一下",
            "不用帮我记个事儿，周一交论文",
            "周末有什么活动可以记到日历里",
            "别把实验报告改到周五下午",
            "明天组会让我记一下吗？",
            "新建任务《组会》周五晚上",
            "九点吗？",
        ):
            with self.subTest(text=text):
                self.turn(text)
                self.assertEqual(self.business(), original, text)
        self.assertEqual(self.turn("把实验报告改到周五")["kind"], "done")
        self.assertEqual(self.tasks()["report"]["due"]["time"], "16:00")


class StatementTests(ButlerCase):
    def test_negative_status_does_not_become_complete_even_after_a_confirmation(self):
        for text in (
            "把英语作文标为没完成",
            "将读书笔记标为没有完成",
            "实验报告还没做完",
            "英语作文快要搞定了",
            "我差点就把读书笔记写完了",
            "第六次作业还没交",
            "读书笔记准备完成",
            "第六次作业我没写完，别划掉",
            "英语作文不是已经完成的",
            "这周我计划完成英语作文",
        ):
            before = self.business()
            self.turn(text)
            self.turn("确认", channel="wechat")
            self.assertEqual(self.business(), before, text)
        for text in (
            "自测练习标为没完成",
            "把那份自测练习改回未完成",
            "把自测练习设置为尚未完成",
            "自测练习标成还没做完吧",
        ):
            self.assertEqual(self.turn(text)["kind"], "done", text)
            self.assertEqual(self.tasks()["done"]["status"], "not_started")
            self.assertEqual(self.turn("撤销刚才那步")["kind"], "done")
            self.assertEqual(self.tasks()["done"]["status"], "completed")

    def test_spoken_completion_and_correction_target_only_the_named_assignment(self):
        for text, target in (
            ("物理那个实验报告我已经写完啦，划掉吧", "report"),
            ("我已经交了英语作文，帮我把它勾上吧", "english"),
            ("数算第六次作业弄好了", "alg"),
            ("我已经在教学网提交了实验报告，勾掉吧", "report"),
            ("把英语作文勾一下吧", "english"),
            ("帮我把讨论提纲设置为已完成吧", "outline"),
            ("读书笔记搞定啦", "notes"),
            ("我刚刚交完了英语作文，帮我在清单里勾掉它", "english"),
        ):
            before = self.tasks()
            result = self.turn(text)
            self.assertItems(result, target)
            self.assertEqual(result["kind"], "done", text)
            self.assertEqual(self.tasks()[target]["status"], "completed", text)
            self.assertEqual(self.turn("撤销刚才那步", channel="wechat")["kind"], "done")
            self.assertEqual(self.tasks(), before)
        self.assertItems(self.turn("第六次作业我交啦"), "alg", "lin")
        r = self.turn("是线代那门", channel="wechat")
        self.assertItems(r, "lin")
        self.assertEqual(self.tasks()["lin"]["status"], "completed")
        self.assertEqual(self.tasks()["alg"]["status"], "not_started")
        self.assertIn("已完成", store.encode(self.turn("刚才你把线代第六次作业标完成了吗")))
        self.assertEqual(self.tasks("other"), {t["id"]: t for t in fixtures()})

    def test_retellings_and_conditional_words_do_not_arm_a_pending_write(self):
        before = self.business()
        for text in (
            "要是删掉英语作文",
            "我刚才把实验报告改到明天",
            "我没说关闭早报",
            "你上次关闭作业提醒",
            "你不能取消定时同步",
            "你之前有没有关掉晚报",
            "举例，开个30分钟的专注",
            "告诉我把实验报告改到周五晚八点没有",
            "帮我看看关掉早报",
            "其实我打算改到明天",
            "英语作文要是做完了",
            "不是说要取消定时同步",
            "你没把作业提醒关掉吧",
            "是不是把实验报告勾掉了",
            "我刚才删掉英语作文的",
            "英语作文写完了会怎样",
            "什么时候可以把英语作文标为完成",
            "刚才的示例是划掉读书笔记",
            "我觉得不应该删掉英语作文",
            "我打算把读书笔记删了",
            "假设我勾掉第六次作业",
            "我之前说的是不希望打开微信推送",
            "能否告诉我结束专注了吗",
            "我准备交了英语作文",
            "英语作文还没有提交，别帮我勾了",
        ):
            self.turn(text)
            self.turn("确认", channel="wechat")
            self.assertEqual(self.business(), before, text)
        self.assertEqual(self.turn("关闭早报")["kind"], "done")
        self.assertFalse(self.state()["preferences"]["morning"])
        self.assertEqual(self.turn("新建任务《要是删掉英语作文》")["kind"], "done")

    def test_non_instructions_when_the_previous_turn_asked_for_a_name_or_a_choice(self):
        initial = self.business()
        for prompt, word in [
            ("新建个任务", "要是删掉英语作文"),
            ("新建待办", "我刚才把英语作文点成完成了吗"),
            ("勾掉第六次作业", "我打算选线代"),
            ("把第六次作业推迟两天", "要是都不选呢"),
        ]:
            self.assertEqual(self.turn(prompt)["kind"], "ask")
            self.turn(word, channel="wechat")
            self.turn("确认")
            self.assertEqual(self.business(), initial, word)
        self.assertItems(self.turn("调研计划完成了"), "survey")
        self.assertEqual(self.tasks()["survey"]["status"], "completed")
        self.assertItems(self.turn("恢复调研计划为未完成"), "survey")
        self.assertEqual(self.tasks()["survey"]["status"], "not_started")

    def test_focusing_can_name_the_task_after_the_duration(self):
        reply = self.turn("开个三十分钟的专注，帮我记在实验报告上")
        self.assertEqual(reply["kind"], "done", reply)
        focus, _ = store.workspace(self.db, self.uid, "focus", {})
        self.assertEqual((focus["taskId"], focus["duration"]), ("report", 1800))
        self.assertEqual(self.turn("结束专注")["kind"], "done")


class EverydayFollowUpTests(ButlerCase):
    def test_spaced_dates_preserve_the_title_and_unspecified_time_across_channels(self):
        added = self.turn("新建任务《周报》12月22日晚上8点")
        key = added["items"][0]["id"]
        original = self.tasks()
        moved = self.turn("周报改到 12 月 24 日。", channel="wechat")
        self.assertIn("12月22日 20:00 → 12月24日 20:00", moved["text"])
        self.assertEqual(
            self.tasks()[key]["due"], dict(date="2026-12-24", time="20:00", precision="datetime")
        )
        self.assertIn("2026-12-22 20:00", self.turn("撤销上次改期")["text"])
        self.assertEqual(self.tasks(), original)
        saved = self.turn("新建任务《Lab 2 月 3 日记》 2026 年 12 月 23 日 18 : 05", channel="wechat")
        key = saved["items"][0]["id"]
        self.assertEqual(self.tasks()[key]["title"], "Lab 2 月 3 日记")
        self.turn("《Lab 2 月 3 日记》改到二〇二七年一月六号")
        self.assertEqual(
            self.tasks()[key]["due"], dict(date="2027-01-06", time="18:05", precision="datetime")
        )
        self.turn("读书笔记改到 十二月二十四日 晚上 8 点 15 分")
        self.assertEqual(self.tasks()["notes"]["due"]["time"], "20:15")
        self.assertEqual(self.tasks()["notes"]["due"]["date"], "2026-12-24")
        before = self.business()
        for phrase in (
            "周报改到 12 月 2 4 日",
            "周报改到 2027 年 2 月 29 日",
            "周报改到 12 月 23 日 或 12 月 24 日",
            "周报改到 十三月二日",
            "周报改到 25 : 20",
            "周报改到明天 9 点 和 10 点",
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(self.turn(phrase)["kind"], "ask")
                self.assertEqual(self.business(), before)

    def test_timing_requests_can_follow_an_aside_but_not_a_denial(self):
        self.turn("默认专注半小时")
        before = self.business()
        for phrase in (
            "我有点学不进去",
            "学不进去，先别专注十分钟",
            "我打算先专注十分钟",
            "我先不专注十分钟",
            "走神了，专注十分钟？",
            "学不进去，想知道专注十分钟怎么设置？",
            "随便一个标题，先专注十分钟",
            "学不进去，先专注十分钟还是二十分钟",
        ):
            with self.subTest(phrase=phrase):
                self.turn(phrase)
                self.assertEqual(self.business(), before)
                self.turn("取消")
        for phrase, length in (
            ("学不进去，先专注十分钟吧。", 10),
            ("我现在有点没状态，帮我先专注十五分钟", 15),
            ("走神了，开个计时5分钟", 5),
            ("现在专注七分钟", 7),
        ):
            with self.subTest(phrase=phrase):
                receipt = self.turn(phrase, channel="wechat")
                self.assertEqual(receipt["gesture"], "timer", receipt)
                active = store.workspace(self.db, self.uid, "focus", {})[0]
                self.assertTrue(active["running"])
                self.assertEqual((active["duration"], active["taskId"]), (length * 60, ""))
                self.assertEqual(self.state()["preferences"]["focusMinutes"], 30)
                self.turn("结束专注")
        self.replace([task("named", "学不进去")])
        self.turn("《学不进去》，先专注十分钟吧")
        self.assertEqual(store.workspace(self.db, self.uid, "focus", {})[0]["taskId"], "named")

    def test_undo_question_does_not_change_the_account_or_leave_a_confirmation(self):
        receipt = self.turn("读书笔记改到 12 月 24 日")
        before = self.business()
        for phrase in (
            "撤回？",
            "撤回刚才那次改时间？",
            "能不能撤回",
            "可以撤回刚才那个操作",
            "先别撤回刚才那次改时间。",
            "撤销上次改提醒时间",
        ):
            for ref in ({}, dict(replyTo=receipt["id"])):
                with self.subTest(phrase=phrase, ref=ref):
                    self.turn(phrase, **ref)
                    self.turn("确认", channel="wechat")
                    self.assertEqual(self.business(), before)
        self.turn("撤回", replyTo=receipt["id"])
        self.assertEqual(self.tasks()["notes"]["due"]["date"], NOW.date().isoformat())

    def test_named_time_undo_cannot_fall_back_to_an_unrelated_or_mixed_write(self):
        for phrase in (
            "新建任务《英语周报》12月20日截止",
            "明早七点半提醒我带卡",
            "取消刚才的提醒",
            "开启每日开场",
            "把实验报告改到明天下午五点，设为高优先级，提前半小时提醒我",
            "读书笔记改到明天晚上七点，提前一小时提醒我",
            "完成实验报告",
            "把调研计划优先级设成低",
            "新建任务",
        ):
            with self.subTest(phrase=phrase):
                self.turn(phrase)
                before = self.business()
                self.assertEqual(self.turn("撤回刚才那次改时间。", channel="wechat")["kind"], "ask")
                self.assertEqual(self.business(), before)
        old = self.turn("读书笔记改到明天下午一点")
        latest = self.turn("读书笔记改到后天下午两点")
        before = self.business()
        self.turn("撤销刚才的改期", replyTo=old["id"])
        self.assertEqual(self.business(), before)
        self.turn("撤回刚才那次改时间。")
        self.assertEqual(self.business(), before)
        self.turn("撤回", replyTo=latest["id"])
        self.assertEqual(self.tasks()["notes"]["due"]["time"], "13:00")
        receipt = self.turn("读书笔记改到后天上午十点")
        self.db.execute("UPDATE butler_messages SET created=created-601 WHERE id=?", (receipt["id"],))
        self.db.commit()
        before = self.business()
        self.assertEqual(self.turn("撤回刚才那次改时间。")["kind"], "ask")
        self.assertEqual(self.business(), before)


class LearningReviewTests(ButlerCase):
    def segment(self, version, start, end, task_id="alg", name="数算 A", *, uid="student", round_id=None):
        values = (
            uid,
            version,
            round_id or version,
            task_id,
            name,
            int(start.timestamp() * 1000),
            int(end.timestamp() * 1000),
        )
        self.db.execute("INSERT INTO focus_segments VALUES (?,?,?,?,?,?,?)", values)
        self.db.commit()

    def seed_learning(self):
        day = NOW.replace(hour=0)
        self.segment(1, day - timedelta(minutes=7), day + timedelta(minutes=3))
        self.segment(2, day + timedelta(minutes=8), day + timedelta(minutes=12), round_id=1)
        self.segment(3, day + timedelta(hours=1), day + timedelta(hours=1, minutes=18), "lin", "线代")
        self.segment(4, day + timedelta(hours=3), day + timedelta(hours=3, minutes=5), None, None)
        self.segment(5, NOW - timedelta(seconds=69), NOW + timedelta(minutes=25))
        self.segment(6, NOW + timedelta(minutes=45), NOW + timedelta(hours=1))
        self.segment(1, day, day + timedelta(hours=2), uid="other")

    def test_day_edges_rounds_pauses_and_remaining_time(self):
        self.seed_learning()
        before = self.business()
        recap = self.turn("昨天专注多久了")
        self.assertIn("7 分钟", recap["text"])
        self.assertIn("2026-12-14", recap["links"][0]["date"])
        now = self.turn("那今天呢", channel="wechat")
        self.assertIn("31 分钟 9 秒", now["text"])
        self.assertIn("4 轮", now["text"])
        self.assertIn("未关联", str(now["details"]))
        scoped = self.turn("数算呢")
        self.assertIn("8 分钟 9 秒", scoped["text"])
        self.assertIn("2 轮", scoped["text"])
        for phrase in (
            "本周我在数算上花了多长时间",
            "这周我在数算上花了多久",
            "最近两天数算一共专注了几分钟",
        ):
            self.assertIn("15 分钟 9 秒", self.turn(phrase)["text"], phrase)
        self.assertEqual(before, self.business())
        self.assertIn("没有进行中的专注", self.turn("本轮专注还剩多久")["text"])

    def test_daily_breakdown_and_completion_questions_use_the_intended_clock(self):
        self.seed_learning()
        self.assertIn("38 分钟 9 秒", self.turn("最近两天专注多久")["text"])
        daily = self.turn("按天列出来", channel="wechat")
        self.assertIn("12月14日 · 7 分钟 · 完成 1 项", daily["details"])
        self.assertIn("12月15日 · 31 分钟 9 秒 · 完成 0 项", daily["details"])
        for text in (
            "这周有哪些任务完成了",
            "最近一周做了哪些作业",
            "这周一共做完了几件事",
            "这周我一共完成了几项",
        ):
            self.assertItems(self.turn(text), "done")
        self.assertItems(self.turn("明天要完成的任务有哪些"), "lin", "eighth")
        self.assertIn("课表", store.encode(self.turn("本周有多少学习时间可用")))
        self.assertIn("没有进行中的专注", self.turn("这一轮还剩多长时间")["text"])

    def test_feedback_does_not_add_to_timer_and_week_links_match_the_requested_week(self):
        self.seed_learning()
        self.assertEqual(self.turn("自测练习实际用了半小时")["kind"], "done")
        before = self.business()
        reply = self.turn("这周的学习回顾")
        self.assertIn("完成了 1 项", reply["text"])
        self.assertIn("38 分钟 9 秒", reply["text"])
        self.assertIn("补记", store.encode(reply))
        self.assertIn("30 分钟", store.encode(reply))
        recap = self.turn("回顾一下上周", channel="wechat")
        self.assertEqual(recap["links"][0]["date"], "2026-12-07")
        self.assertIn("没有专注记录", store.encode(recap))
        self.assertEqual(self.business(), before)

    def test_named_scope_uses_only_linked_time_ask_when_ambiguous_or_unknown(self):
        self.seed_learning()
        before = self.business()
        self.assertIn("18 分钟", self.turn("今天线代第六次作业用了多少时间")["text"])
        self.assertEqual(self.turn("第六次作业今天专注了多久")["kind"], "ask")
        self.assertEqual(self.turn("昨天地质学专注了多久")["kind"], "ask")
        self.assertIn("线代", self.turn("这周我在哪门课上花的时间最多")["text"])
        self.assertEqual(self.turn("明天我专注了多久")["kind"], "ask")
        self.assertEqual(self.turn("过去两天的专注时长按课程统计")["kind"], "answer")
        self.assertEqual(self.turn("新建任务《昨天专注了多久》")["kind"], "done")
        self.turn("撤回")
        self.assertEqual(before[1:], self.business()[1:])

    def test_explicit_actions_and_reminders_keep_priority_over_reports(self):
        self.assertEqual(self.turn("以后专注一结束就告诉我")["kind"], "done")
        self.assertEqual(self.turn("以后每次专注三十五分钟")["kind"], "done")
        self.assertEqual(self.state()["preferences"]["focusMinutes"], 35)
        self.assertEqual(self.turn("开始专注")["kind"], "done")
        self.assertEqual(self.turn("昨天专注多久了")["kind"], "answer")
        self.assertIn("已计时", self.turn("这一轮专注了多久")["text"])
        self.assertTrue(store.workspace(self.db, self.uid, "focus", {})[0]["running"])
        self.assertEqual(self.turn("暂停专注")["kind"], "done")
        self.assertEqual(self.turn("继续专注")["kind"], "done")
        self.assertEqual(self.turn("结束专注")["kind"], "done")


class CombinedChangeTests(ButlerCase):
    def test_priority_and_estimate_have_one_receipt_independent_of_word_order(self):
        original = self.tasks()
        for sentence in (
            "把实验报告标成高优先级，估计要做90分钟",
            "把实验报告的优先级改为高，预计用时改成1个半小时",
            "把《实验报告》预计用时调整为一个半小时，优先级改高",
            "实验报告改成高优先级，预计要花一个半小时",
        ):
            revision = store.version(self.db, self.uid)
            m = self.turn(sentence)
            self.assertEqual(m["kind"], "done", sentence)
            self.assertIn("90", store.encode(m))
            self.assertIn("优先级", store.encode(m))
            row = self.tasks()["report"]
            self.assertEqual(row["priority"], "high")
            self.assertEqual(row["estimatedMinutes"], 90)
            self.assertEqual(store.version(self.db, self.uid), revision + 1)
            self.assertEqual(self.turn("撤回", channel="wechat")["kind"], "done")
            self.assertEqual(self.tasks(), original)
        self.assertEqual(self.tasks("other"), original)

    def test_date_priority_estimate_and_lead_share_one_version_and_inverse(self):
        before = self.tasks()
        push = push_schedule.read(self.db, self.uid)
        answer = self.turn("把实验报告改到明天下午五点，设置高优先级，预估40分钟，提前半小时提醒我")
        self.assertEqual(answer["kind"], "done", answer)
        self.assertIn("16:30", store.encode(answer))
        self.assertIn("17:00", store.encode(answer))
        self.assertIn("40", store.encode(answer))
        self.assertCountEqual(answer["changed"], ["tasks", "rules"])
        row = self.tasks()["report"]
        self.assertEqual(row["due"]["date"], "2026-12-16")
        self.assertEqual(row["due"]["time"], "17:00")
        self.assertEqual(row["priority"], "high")
        self.assertEqual(row["estimatedMinutes"], 40)
        self.assertEqual(len(self.state()["rules"]), 1)
        self.assertEqual(self.turn(undo=answer["id"], channel="wechat")["kind"], "done")
        self.assertEqual(self.tasks(), before)
        self.assertEqual(self.state()["rules"], [])
        self.assertEqual(push_schedule.read(self.db, self.uid), push)

    def test_alarms_also_work_with_a_stable_due_date_and_do_not_drop_ambiguous_directions(self):
        before = self.tasks()
        high = self.turn("把实验报告标为高优先级，提前15分钟提醒我")
        self.assertIn("15:45", high["text"])
        self.assertEqual(self.tasks()["report"]["priority"], "high")
        self.assertCountEqual(high["changed"], ["tasks", "rules"])
        self.turn("撤回")
        estimate = self.turn("把实验报告的预估耗时改为30分钟，提前一小时提醒我")
        self.assertIn("15:00", estimate["text"])
        self.assertEqual(self.tasks()["report"]["estimatedMinutes"], 30)
        self.assertEqual(self.tasks()["report"]["due"], before["report"]["due"])
        self.turn("撤回")
        prompt = self.turn("把读书笔记提前到明天，再提前一刻钟提醒我")
        self.assertIn("更晚", prompt["text"])
        self.assertFalse(self.state()["rules"])
        self.assertEqual(self.tasks(), before)
        self.turn("取消")
        earlier = self.turn("把实验报告提前到明天，再提前一刻钟提醒我")
        self.assertIn("15:45", earlier["text"])
        self.turn("撤回")
        self.assertFalse(self.state()["rules"])
        self.assertEqual(self.tasks(), before)
        self.assertEqual(self.turn("提前45分钟提醒我交实验报告")["kind"], "done")
        self.assertEqual(self.tasks(), before)

    def test_multi_step_reminders_and_existing_offsets(self):
        result = self.turn("把实验报告改到周五晚上，提前30分钟提醒我")
        self.assertEqual(result["kind"], "ask")
        self.assertFalse(self.state()["rules"])
        done = self.turn("八点", channel="wechat")
        self.assertIn("19:30", done["text"])
        prior = self.state()["rules"]
        self.assertEqual(len(prior), 1)
        self.assertEqual(self.turn("实验报告延期到周六晚上八点，设个提前30分钟的提醒")["kind"], "done")
        self.assertEqual(self.state()["rules"], prior)
        self.turn("撤回")
        self.assertEqual(self.state()["rules"], prior)
        self.assertEqual(self.tasks()["report"]["due"]["date"], "2026-12-18")
        self.turn("撤回")
        self.assertFalse(self.state()["rules"])
        second = self.turn("实验报告截止时间往后推一天，并在截止前一小时通知我")
        self.assertIn("2026-12-23 15:00", second["text"])
        self.turn("撤回")
        third = self.turn("把读书笔记改期到明天下午五点，十分钟前提醒我")
        self.assertIn("16:50", third["text"])
        self.assertIn("17:00", third["text"])

    def test_one_estimate_and_alarm_can_accompany_a_new_task(self):
        answer = self.turn("新建任务《写报告》周四下午三点截止，高优先级，预计一小时，提前半小时提醒我")
        self.assertEqual(answer["kind"], "done", answer)
        entry = self.tasks()[answer["items"][0]["id"]]
        self.assertEqual(
            (entry["title"], entry["estimatedMinutes"], entry["priority"]), ("写报告", 60, "high")
        )
        self.assertEqual(entry["due"]["time"], "15:00")
        self.assertIn("14:30", answer["text"])
        self.assertEqual(len(self.state()["rules"]), 1)
        self.turn("撤销")
        self.assertFalse(self.state()["rules"])
        self.assertTrue(self.tasks()[entry["id"]]["recycleBin"])
        saved = self.turn("新建任务《预计1小时》周五")
        quoted = self.tasks()[saved["items"][0]["id"]]
        self.assertNotIn("estimatedMinutes", quoted)
        self.assertEqual(quoted["title"], "预计1小时")

    def test_elapsed_minutes_and_short_followups_are_bound_to_the_displayed_task(self):
        self.turn("查看实验报告")
        self.assertEqual(self.turn("我快做完啦")["kind"], "ask")
        self.assertEqual(self.tasks()["report"]["status"], "not_started")
        self.assertEqual(self.turn("我做完啦", channel="wechat")["kind"], "done")
        original = self.tasks()
        self.assertEqual(self.turn("记下实际用时20分钟")["changed"], ["feedback"])
        minutes = store.workspace(self.db, self.uid, "feedback", [])[0]
        self.assertEqual(minutes[0]["taskId"], "report")
        self.assertEqual(self.tasks(), original)
        self.assertEqual(self.turn("撤回")["kind"], "done")
        self.assertFalse(store.workspace(self.db, self.uid, "feedback", [])[0])
        self.turn("查看读书笔记")
        before = self.business()
        ask = self.turn("录入实际耗时半小时")
        self.assertIn("30 分钟", ask["text"])
        self.assertEqual(ask["kind"], "ask")
        self.assertItems(ask, "notes")
        self.assertEqual(self.business(), before)
        self.assertCountEqual(self.turn("确认", channel="wechat")["changed"], ["tasks", "feedback"])
        self.assertEqual(self.tasks()["notes"]["status"], "completed")
        self.turn("撤回")
        self.assertEqual(self.tasks(), original)
        before = self.business()
        self.turn("记一下实际用时20分钟还是半小时")
        self.turn("确认")
        self.assertEqual(self.business(), before)
        self.assertEqual(self.turn("新建任务《实际用时20分钟》")["items"][0]["title"], "实际用时20分钟")

    def test_keep_reminders_previews_the_new_deadline_and_does_not_change_the_schedule(self):
        self.turn("提前两小时提醒我交实验报告")
        self.turn("每天早上八点提醒我带书")
        before = self.business()
        tasks = self.tasks()
        ask = self.turn("帮我把实验报告挪一天，提醒时间保持不变")
        self.assertEqual(ask["kind"], "ask")
        self.assertItems(ask, "report")
        self.assertIn("12月22日 16:00 → 12月23日 16:00", ask["items"][0]["dateChange"])
        self.assertIn("12-22 14:00 → 12-23 14:00", ask["details"][0])
        self.assertIn("独立定时和账号设置不变", ask["text"])
        self.assertEqual(self.business(), before)
        receipt = self.turn("确认", channel="wechat")
        self.assertEqual(receipt["changed"], ["tasks"])
        self.assertEqual(self.tasks()["report"]["due"]["date"], "2026-12-23")
        self.assertEqual(before[1:], self.business()[1:])
        self.turn("撤回")
        self.assertEqual(self.tasks(), tasks)
        self.assertEqual(before[1:], self.business()[1:])
        for text in (
            "把实验报告挪一天",
            "提醒时间不变，把实验报告改到周五",
            "把实验报告推迟两天，系统作业提醒保持原样",
            "把《实验报告》往后挪一天，提醒不要改",
            "读书笔记的截止日期后延两天，提醒照旧",
            "实验报告推迟一天，提醒也一起顺延",
        ):
            with self.subTest(text):
                before = self.business()
                question = self.turn(text, channel="wechat")
                self.assertEqual(question["kind"], "ask", question)
                self.assertIn("dateChange", question["items"][0])
                self.turn("取消")
                self.assertEqual(before, self.business())

    def test_named_lead_query_replacement_and_cancellation_exclude_other_rules(self):
        self.turn("每天七点提醒我带书")
        self.turn("提前半小时提醒我交实验报告")
        before = self.business()
        entry = self.turn("实验报告的作业提醒设置")
        self.assertEqual(len(entry["details"]), 1)
        self.assertIn("30 分钟", entry["details"][0])
        question = self.turn("实验报告的提醒时间改成一天")
        self.assertEqual(question["kind"], "ask")
        self.assertItems(question, "report")
        self.assertIn("账号设置不变", question["text"])
        self.assertEqual(before, self.business())
        answer = self.turn("确认", channel="wechat")
        self.assertEqual(answer["changed"], ["rules"])
        self.assertIn("12-21 16:00", answer["text"])
        self.assertEqual(len(self.state()["rules"]), 2)
        self.assertEqual(self.business()[3], before[3])
        self.turn("撤回")
        self.assertEqual(before, self.business())
        for text in ("取消实验报告的作业提醒", "实验报告的作业提醒关闭", "把实验报告的提醒关掉"):
            with self.subTest(text):
                ask = self.turn(text)
                self.assertEqual(ask["kind"], "ask")
                self.assertIn("截止前 30 分钟", ask["text"])
                self.assertEqual(before, self.business())
                self.turn("确认", channel="wechat")
                self.assertEqual(self.state()["rules"], before[2][:1])
                self.assertEqual(self.business()[3], before[3])
                self.turn("撤回")
                self.assertEqual(before, self.business())

    def test_past_questions_and_negated_clock_edits_do_not_arm_a_change(self):
        before = self.business()
        for prefix in ("昨天", "听说你已经", "不是叫你", "不要", "别", "我不希望你", "我不想"):
            with self.subTest(prefix):
                self.turn(prefix + "把每日开场调到十点")
                self.turn("确认", channel="wechat")
                self.assertEqual(before, self.business())
        for request in ("我周末的每日开场不要了", "关闭明天的每日收尾", "关闭周二的作业提醒"):
            self.turn(request)
            self.assertEqual(before, self.business())
        self.assertEqual(self.turn("把每日开场调到十点")["kind"], "done")
        self.assertEqual(self.state()["preferences"]["morningAt"], "10:00")
        self.turn("撤销")
        self.assertEqual(before, self.business())

    def test_a_course_filter_creates_one_subscription_without_changing_global_leads(self):
        before = self.business()
        receipt = self.turn("所有英语作业的作业提醒提前一天")
        self.assertEqual(receipt["changed"], ["rules"])
        self.assertIn("英语任务截止前 1 天", receipt["text"])
        spec = json.loads(
            self.db.execute("SELECT spec FROM butler_rules WHERE user_id=?", (self.uid,)).fetchone()[0]
        )
        self.assertEqual(spec, dict(event="deadline", courseAliases=["英语"], lead=1440))
        rows = [task("one", "新作文", "英语"), task("two", "新作文", "文学")]
        self.assertEqual(
            [t["id"] for t in events.targets(self.db, self.uid, rows, NOW, spec).values()], ["one"]
        )
        self.assertEqual(self.business()[3], before[3])
        self.turn("撤回")
        self.assertEqual(self.business(), before)

    def test_scoped_or_negated_offsets_can_never_become_account_defaults(self):
        before = self.business()
        for text in (
            "把我周末的作业提醒关了",
            "线代作业的提醒时间改到早上八点",
            "关掉实验报告的作业提醒",
            "不要把实验报告挪一天，提醒时间不动",
            "实验报告推迟一天，提前一小时不要提醒",
            "推迟实验报告一天，别开作业提醒",
            "微信作业提醒调到提前两小时",
            "我在微信上收尾调八点",
            "周末作业提醒改成提前两天",
            "如果我说把实验报告推迟两天，系统作业提醒保持原样",
            "作业提醒设成一小时，但只限数算",
            "打开微信的提醒设置页面",
        ):
            with self.subTest(text):
                self.turn(text)
                self.assertEqual(before, self.business())
        self.assertEqual(self.turn("新建任务名字叫“关闭作业提醒”")["items"][0]["title"], "关闭作业提醒")
        self.assertEqual(before[1:], self.business()[1:])
        for words, expected in (
            ("关闭作业提醒", []),
            ("把账号的作业提醒打开", [60]),
            ("我的作业改成提前半个小时提醒", [30]),
            ("提前一天通知我交作业", [1440]),
            ("把作业提醒改成只提前两小时", [120]),
            ("作业截止前一小时和15分钟提醒我", [15, 60]),
            ("帮忙把作业提醒时间改成提前两小时和十分钟", [10, 120]),
        ):
            with self.subTest(words):
                receipt = self.turn(words)
                self.assertEqual(receipt.get("changed"), ["pushSchedule"], receipt)
                self.assertCountEqual(push_schedule.read(self.db, self.uid)["timedMinutes"], expected)

    def test_short_reminder_uses_task_context_and_explicit_global_rule_still_works(self):
        self.turn("查看实验报告")
        self.assertItems(self.turn("那就往后推一天吧", channel="wechat"), "report")
        self.assertEqual(self.tasks()["report"]["due"]["date"], "2026-12-23")
        self.assertItems(self.turn("截止前半小时提醒我"), "report")
        self.turn("以后所有作业都提前一小时提醒我")
        rules = [
            json.loads(r[0])
            for r in self.db.execute("SELECT spec FROM butler_rules WHERE user_id=?", (self.uid,))
        ]
        self.assertCountEqual([(r.get("taskId"), r["lead"]) for r in rules], [("report", 30), (None, 60)])
        self.turn("查看第六次作业")
        self.assertEqual(self.turn("提前一小时提醒我")["kind"], "ask")
        self.assertEqual(len(self.state()["rules"]), 2)
        self.assertItems(self.turn("线代的", channel="wechat"), "lin")

    def test_quotes_check_account_version_and_keep_scope_across_confirmation(self):
        original = self.turn("查看第六次作业")
        other_id = store.save_message(
            self.db, "other", "web", store.reply("其他账号", items=[store.item(self.tasks("other")["lin"])])
        )
        self.db.commit()
        before = self.business()
        for target in [other_id, original["id"] - 1, 999999]:
            answer = self.turn("把它勾掉", replyTo=target)
            self.assertEqual(answer["kind"], "ask")
            self.assertNotIn("replyTo", self.state()["messages"][-2])
        self.turn("查看实验报告")
        ask = self.turn("全部往后推一天", replyTo=original["id"])
        self.assertEqual(ask["kind"], "ask")
        self.assertItems(ask, "alg", "lin")
        self.assertEqual(before, self.business())
        self.assertItems(self.turn("确认", channel="wechat"), "alg", "lin")
        changed = self.business()
        self.turn("删除第二项", replyTo=original["id"])
        self.turn("确认")
        self.assertEqual(changed, self.business())
        for extra in [dict(undo=1), dict(files=["photo"]), dict(timetable="AAAA"), dict(replyTo=0)]:
            self.assertFalse(store.VALIDATORS["turn"].is_valid(dict(self.body("测试", replyTo=1), **extra)))

    def test_complete_and_record_actual_minutes_is_not_an_estimate(self):
        for text, key in (
            ("英语作文做完了，花了四十五分钟", "english"),
            ("我把读书笔记写好了，一共用了45分钟", "notes"),
            ("完成物理实验报告并记录用时四十五分钟", "report"),
            ("把实验报告标成已完成，用时45分钟", "report"),
        ):
            initial = self.tasks()
            reply = self.turn(text)
            self.assertEqual(reply["kind"], "done", text)
            self.assertCountEqual(reply["changed"], ["tasks", "feedback"])
            self.assertEqual(self.tasks()[key]["status"], "completed")
            self.assertNotIn("estimatedMinutes", self.tasks()[key])
            self.assertIn("45 分钟", store.encode(self.turn("今天学习回顾", channel="wechat")))
            self.assertEqual(self.turn("撤回")["kind"], "done")
            self.assertEqual(self.tasks(), initial)
            self.assertEqual(store.workspace(self.db, self.uid, "feedback", [])[0], [])
        choice = self.turn("把第六次作业标完成，实际花了15分钟")
        self.assertItems(choice, "alg", "lin")
        self.assertIn("15", choice["text"])
        self.assertEqual(self.turn("线代那份", channel="wechat")["kind"], "done")
        self.assertEqual(store.workspace(self.db, self.uid, "feedback", [])[0][0]["taskId"], "lin")
        self.turn("线代第六次作业实际用了25分钟")
        before = self.business()
        self.assertEqual(self.turn(undo=self.state()["messages"][-3]["id"])["kind"], "error")
        self.assertEqual(self.business(), before)

    def test_selective_minutes_undo_safely_preserves_other_tasks_and_later_corrections(self):
        first = self.turn("英语作文做完了，花了45分钟")
        changed = self.turn("英语作文实际用时一个小时")
        separate = self.turn("自测练习用了20分钟")
        self.assertEqual(self.turn(undo=first["id"])["kind"], "error")
        self.assertEqual(self.tasks()["english"]["status"], "completed")
        self.assertEqual(self.turn(undo=changed["id"])["kind"], "done")
        self.assertEqual(self.turn(undo=first["id"])["kind"], "done")
        self.assertEqual(self.tasks()["english"]["status"], "not_started")
        entries, _ = store.workspace(self.db, self.uid, "feedback", [])
        self.assertEqual([(r["taskId"], r["actualMinutes"]) for r in entries], [("done", 20)])
        self.assertEqual(self.turn(undo=separate["id"])["kind"], "done")
        self.assertEqual(store.workspace(self.db, self.uid, "feedback", [])[0], [])

    def test_unrelated_read_and_opt_out_phrases_never_change_the_workload(self):
        self.turn("实验报告预计需要二十分钟")
        self.turn("每周二晚上八点提醒我写实验报告")
        before = self.business()
        for phrase in (
            "预计用时半小时内完成的任务",
            "查看未完成预计用时不超过1小时的任务",
            "哪些任务半小时能够搞定",
            "预计用时在半小时以内的任务",
            "预计时间不到40分钟可以完成的任务",
        ):
            self.assertItems(self.turn(phrase), "report")
        self.assertEqual(self.turn("以后不要提醒我写实验报告了")["kind"], "ask")
        self.assertEqual(self.business(), before)
        self.turn("确认", channel="wechat")
        self.assertFalse(self.state()["rules"])
        self.turn("撤回")
        self.assertEqual(self.business(), before)
        self.assertEqual(self.turn("以后每次完成后问我用时")["kind"], "done")
        self.assertTrue(store.workspace(self.db, self.uid, "preferences", {})[0]["askCompletionMinutes"])

    def test_unknown_target_or_invalid_field_never_commits_half_a_sentence(self):
        for sentence in (
            "把实验报告的优先级设为高，英语作文的优先级改为低",
            "实验报告的优先级改成高，英语作文预估20分钟",
            "把实验报告改到周五，物理第六次作业提前两天提醒",
            "把实验报告改到周五，别提前一小时提醒",
            "把所有过期的任务改到下周一，别再提醒我",
            "把实验报告改到周五，提前半小时提醒我，再删掉英语作文",
            "把读书笔记改到周三，提前100天提醒我",
            "把实验报告改到今天上午十一点，提前半小时提醒我",
            "把实验报告改为高优先级，预计10分钟到20分钟",
            "把英语作文改为低优先级，记得明早叫我起床",
            "把实验报告的优先级改为高，预计0分钟",
            "英语作文做完了，花了0分钟",
            "我可能没完成英语作文，花了半小时",
        ):
            with self.subTest(sentence=sentence):
                initial = self.business()
                self.turn(sentence)
                self.turn("确认", channel="wechat")
                self.assertEqual(self.business(), initial, sentence)

    def test_multiple_deadlines_preview_every_change_and_cancel_the_entire_transaction(self):
        before = self.tasks()
        m = self.turn("把所有过期的任务改到明天，提前一小时提醒我")
        self.assertItems(m, "english", "outline")
        self.assertIn("提醒", m["text"])
        self.assertEqual(self.tasks(), before)
        self.assertEqual(self.turn("确认", channel="wechat")["kind"], "done")
        self.assertEqual(len(self.state()["rules"]), 2)
        self.assertEqual(self.turn("撤销")["kind"], "done")
        self.assertEqual(self.tasks(), before)
        self.assertFalse(self.state()["rules"])
        rows = fixtures()
        rows[4]["due"]["time"] = "08:00"
        self.replace(rows)
        self.turn("把所有过期的任务改到明天，提前十小时提醒我")
        self.assertEqual(self.turn("确认")["kind"], "done")
        self.turn("撤回")
        before = self.business()
        self.turn("把所有过期的任务改到明天，提前22小时提醒我")
        self.assertEqual(self.turn("确认")["kind"], "error")
        self.assertEqual(self.business(), before)


class TaskQueryTests(ButlerCase):
    def test_history_looks_back_with_second_precision_and_workload_looks_at_pending_tasks(self):
        entries = fixtures()
        entries[2]["estimatedMinutes"] = 25
        for name, delta in (("old", 1801), ("edge", 1800), ("within", 1799), ("now", 0), ("later", -1)):
            stamp = NOW - timedelta(seconds=delta)
            entries.append(task(name, "记录" + name, status="completed", completedAt=stamp.isoformat()))
        self.replace(entries)
        before = self.business()
        self.assertItems(self.turn("预计用时半小时内完成的任务"), "report")
        for text in ("过去半小时内完成的任务", "最近30分钟内完成了哪些作业", "过去30分钟完成了几项"):
            self.assertItems(self.turn(text), "within", "now")
        self.assertItems(self.turn("未来五小时内到期的任务"), "alg", "notes")
        self.assertEqual(before, self.business())
        self.turn("把英语作文勾掉")
        answer = self.turn("过去半小时内完成的任务")
        self.assertItems(answer, "within", "now")
        self.assertIn("只有日期", store.encode(answer))
        self.assertIn("english", [item["id"] for item in self.turn("今天完成的任务")["items"]])

    def test_everyday_counts_keep_the_actual_deadline_filter(self):
        before = self.business()
        for phrase, keys in (
            ("这周作业多吗", {"english", "alg", "notes", "eighth", "lin"}),
            (
                "现在一共有多少事没做",
                {"outline", "english", "alg", "notes", "eighth", "lin", "report", "survey"},
            ),
            ("昨天忘了交的有哪些", {"english"}),
            ("给我看看哪些事已经超时了", {"outline", "english"}),
            ("这礼拜二跟周三的事放一起看一下", {"alg", "notes", "eighth", "lin"}),
            ("有哪些活儿没动过", {"alg", "outline", "english", "eighth", "lin", "report", "survey"}),
            ("今天该写什么作业呀", {"alg", "notes"}),
            ("我这周还有几份没交的作业", {"english", "alg", "notes", "eighth", "lin"}),
            (
                "从教学网来的课业还有哪些没有碰",
                {"alg", "outline", "english", "eighth", "lin", "report", "survey"},
            ),
            ("数算还有多少份作业没写完啊", {"alg", "eighth"}),
            ("下周的事都有哪些？按天归一下", {"report"}),
            ("本周几门课有作业没交", {"english", "alg", "notes", "eighth", "lin"}),
            ("手上有没有要紧的事", {"survey"}),
        ):
            with self.subTest(phrase=phrase):
                answer = self.turn(phrase)
                self.assertItems(answer, *keys)
                self.assertEqual(answer["kind"], "answer")
                self.assertEqual(before, self.business())

    def estimates(self):
        rows = self.tasks()
        for key, duration in [("alg", 40), ("lin", 15), ("eighth", 90), ("notes", 30), ("report", 60)]:
            rows[key]["estimatedMinutes"] = duration
        rows["lin"]["priority"] = "high"
        self.replace(list(rows.values()))

    def test_workload_unknown_estimates_and_deadline_ranges_are_distinct(self):
        self.estimates()
        before = self.business()
        for phrase, keys in (
            ("还有哪些预计不到半小时能做完？", {"lin"}),
            ("预计耗时在半小时以内的任务有哪些", {"lin", "notes"}),
            ("哪些活预计超过一小时", {"eighth"}),
            ("预计用时至少一小时的有哪些", {"report", "eighth"}),
            ("列出估计30到60分钟的作业", {"alg", "notes", "report"}),
            ("预计要做半小时到一个小时的任务", {"alg", "notes", "report"}),
            ("哪些任务还没填预计用时", {"survey", "english", "outline"}),
            ("今天一小时以内能搞定的任务", {"alg", "notes"}),
            ("未来一小时内到期的任务", set()),
            ("未来五小时内到期的任务", {"alg", "notes"}),
        ):
            with self.subTest(phrase=phrase):
                out = self.turn(phrase)
                self.assertItems(out, *keys)
                self.assertEqual(out["kind"], "answer")
                self.assertEqual(before, self.business())
        work = self.turn("所有未完成的任务预计一共要多久？")
        info = work["text"] + "".join(work.get("details", []))
        self.assertIn("235 分钟", info)
        self.assertIn("3 项", info)
        self.assertEqual(before, self.business())

    def test_time_budget_is_a_suggestion_not_a_booking(self):
        self.estimates()
        before = self.business()
        out = self.turn("我今天只有一小时，干点啥好？")
        self.assertEqual(out["kind"], "answer")
        self.assertLessEqual(sum(self.tasks()[i["id"]]["estimatedMinutes"] for i in out["items"]), 60)
        self.assertIn(out["items"][0]["id"], ("notes", "alg"))
        self.assertIn("60 分钟", out["text"])
        self.assertEqual(before, self.business())
        self.assertNotIn("inverse", out)
        self.assertNotIn("changed", out)
        self.assertItems(self.turn("只有十分钟，先干什么？"))
        self.assertEqual(before, self.business())

    def test_grouping_and_sorting_remember_full_scope_on_another_channel(self):
        self.estimates()
        self.turn("明天要交什么")
        order = self.turn("按优先级倒序", channel="wechat")
        self.assertEqual([i["id"] for i in order["items"]], ["lin", "eighth"])
        self.assertItems(self.turn("第二份什么时间交"), "eighth")
        self.turn("这周作业多吗")
        out = self.turn("按天归一下")
        self.assertItems(out, "english", "alg", "notes", "eighth", "lin")
        self.assertIn("12-16", "".join(out["details"]))
        out = self.turn("按预计耗时从长到短", channel="wechat")
        self.assertEqual([i["id"] for i in out["items"]], ["eighth", "alg", "notes", "lin", "english"])
        self.assertItems(self.turn("第二个的详情"), "alg")

    def test_largest_day_counts_the_whole_list_and_reports_ties(self):
        rows = [
            task(str(i), "合成课业" + str(i), "课程甲" if i < 9 else "课程乙", int(i >= 7)) for i in range(14)
        ]
        self.replace(rows)
        out = self.turn("哪天最忙啊")
        self.assertIn("12-15", out["text"])
        self.assertIn("12-16", out["text"])
        self.assertIn("7", out["text"])
        self.assertEqual(len(out["items"]), 8)
        summary = self.turn("按课程统计", channel="wechat")
        self.assertIn("课程甲 9 项", "".join(summary["details"]))
        self.assertIn("课程乙 5 项", "".join(summary["details"]))
        self.assertEqual(len(self.turn("下一页")["items"]), 6)
        result = self.turn("按日期排序")
        self.assertIn("14", result["text"])

    def test_a_new_question_does_not_inherit_an_old_date_or_drop_a_name(self):
        self.estimates()
        self.turn("明天要交什么")
        self.assertItems(self.turn("今天的任务按优先级排一下"), "alg", "notes")
        self.assertItems(self.turn("只看进行中的"), "notes")
        unknown = self.turn("这周的事按论文相似度排序")
        self.assertEqual(unknown["kind"], "ask")
        self.assertNotIn("没有符合条件", unknown["text"])
        self.assertItems(self.turn("这周有数算大作业吗"))
        self.assertItems(self.turn("有哪些任务包含电路"))
        self.assertItems(self.turn("数算还有几个作业"), "alg", "eighth")
        self.assertItems(self.turn("只看明天要交的"), "eighth")
        self.replace(fixtures())
        self.assertEqual(self.turn("再按耗时从短到长")["kind"], "ask")

    def test_queries_cannot_become_edit_or_bulk_actions(self):
        self.estimates()
        before = self.business()
        for phrase in (
            "我这周要完成的有哪些，按耗时排序",
            "我只有30分钟，别改任务，帮我看看能做点什么",
            "看看把任务按难度排有什么用",
            "估计要1小时的任务有几件",
            "把预计少于30分钟的任务全删了",
            "帮我把实验报告和英语作文按时长排个序",
            "有哪些事没估时",
        ):
            with self.subTest(phrase=phrase):
                answer = self.turn(phrase)
                self.assertNotIn(answer["kind"], ("done", "queued"))
                self.assertEqual(before, self.business(), phrase)
        self.turn("新建任务《优先级从高到低》下周一下午三点")
        named = self.turn("看看《优先级从高到低》")
        self.assertEqual([i["title"] for i in named["items"]], ["优先级从高到低"])

    def test_short_orders_apply_to_filtered_results_and_ordinary_query_stays_empty(self):
        self.estimates()
        self.assertItems(self.turn("按预计耗时从短到长的前三项任务"), "lin", "notes", "alg")
        self.assertItems(self.turn("这周哪门课的作业最多"), "alg", "eighth")
        self.assertItems(self.turn("查查三天内到期的任务"), "alg", "notes", "eighth", "lin")
        self.assertItems(self.turn("这周日程"), "english", "alg", "notes", "eighth", "lin")
        self.assertItems(self.turn("这周日有什么日程"))
        self.assertEqual(self.turn("查查法语作业")["kind"], "answer")
        self.assertItems(self.turn("下周作业多吗"), "report")
        self.assertIn("课表", self.turn("后天有没有考试")["text"])

    def test_books_are_different_from_time_available(self):
        booked = self.turn("明天下午三点到四点写《实验报告》")
        if booked["kind"] == "ask":
            self.turn("确认")
        before = self.business()
        answer = self.turn("我明天安排了哪些学习时间")
        self.assertItems(answer, "report")
        self.assertNotIn("空档", answer["text"])
        self.assertIn("空档", self.turn("周三我哪段时间空着，够我腾出两个小时吗")["text"])
        self.assertEqual(self.business(), before)


class StudyTimeTests(ButlerCase):
    def timetable(self):
        table = json.loads((ROOT / "contracts/timetable/examples.json").read_text())["value"]
        table[0].update(firstMonday="2026-12-07", lastDate="2026-12-27")
        table[0]["meetings"][0].update(weekday=3, exam=dict(date="2026-12-25", period="上午"))
        self.db.execute(
            "INSERT INTO workspace VALUES (?,?,?,?)", (self.uid, "timetable", store.encode(table), 1)
        )
        self.db.commit()

    def add_block(self, key="report", start=14, end=15, **values):
        rows = self.tasks()
        plans = rows[key]["plans"]
        plans.append(
            dict(
                dict(
                    id="b" + str(len(plans)),
                    taskId=key,
                    origin="manual",
                    isLocked=False,
                    startAt=f"2026-12-16T{start:02d}:00:00+08:00",
                    endAt=f"2026-12-16T{end:02d}:00:00+08:00",
                ),
                **values,
            )
        )
        self.replace(list(rows.values()))

    def test_daily_calendar_unites_planned_and_due_work_but_keeps_deadline_search_separate(self):
        self.timetable()
        self.add_block("report", 12, 13)
        self.add_block("report", 15, 16)
        self.add_block("lin", 13, 14)
        self.add_block("done", 14, 15)
        self.add_block("notice", 14, 15)
        self.add_block("survey", 14, 15, stepId="done")
        rows = self.tasks()
        rows["survey"]["subtasks"] = [dict(id="done", title="起草", status="completed")]
        self.replace(list(rows.values()))
        baseline = self.business()
        for question in (
            "明天要做什么",
            "我明天要干什么",
            "明天的安排",
            "查看明天的日历",
            "明天日历上有几件事",
            "明天的课和任务有哪些",
        ):
            with self.subTest(question=question):
                m = self.turn(question)
                self.assertIn("3 项待办", m["text"])
                self.assertIn("1 节课", m["text"])
                self.assertIn("2 项截止，2 项排了学习时间", m["text"])
                self.assertEqual([i["id"] for i in m["items"]], ["report", "lin", "eighth"])
                self.assertEqual(m["items"][0]["annotation"], "学习 12:00–13:00、15:00–16:00")
                self.assertEqual(m["items"][0]["date"], "2026-12-22")
                self.assertEqual(m["links"][0]["date"], "2026-12-16")
        self.assertItems(self.turn("明天要交什么"), "lin", "eighth")
        self.assertItems(self.turn("明天有哪些截止"), "lin", "eighth")
        self.assertItems(self.turn("明天有多少项待办"), "report", "lin", "eighth")
        self.assertItems(self.turn("明天上午有哪些待完成事项"))
        self.assertItems(self.turn("明天物理有哪些待办"), "report")
        self.assertItems(self.turn("后天呢", channel="wechat"))
        self.assertItems(self.turn("明天呢"), "report")
        self.assertEqual(self.business(), baseline)
        self.turn("明天的待办")
        self.assertEqual(self.turn("把第一项勾掉", channel="wechat")["kind"], "done")
        self.assertEqual(self.tasks()["report"]["status"], "completed")
        self.assertItems(self.turn("明天的待办"), "lin", "eighth")
        self.turn("撤回")
        self.assertItems(self.turn("明天的待办"), "report", "lin", "eighth")

    def test_later_pages_keep_study_times_and_midnight_only_counts_once(self):
        self.replace([task(str(i), f"活动{i}", days=5) for i in range(10)])
        for i in range(9):
            self.add_block(str(i), 8 + i, 9 + i)
        self.add_block("9", 23, 23, endAt="2026-12-17T00:00:00+08:00")
        self.assertIn("10 项待办", self.turn("明天的任务")["text"])
        page = self.turn("下一页", channel="wechat")
        self.assertEqual([t["id"] for t in page["items"]], ["8", "9"])
        self.assertEqual(page["items"][1]["annotation"], "学习 23:00–24:00")
        self.assertEqual(page["links"][0]["date"], "2026-12-16")
        self.turn("勾掉第二项")
        self.assertEqual(self.tasks()["9"]["status"], "completed")
        self.assertItems(self.turn("后天的任务"))
        self.assertItems(self.turn("明天截止的任务"))

    def test_scheduled_work_counts_tasks_and_minutes_separately_across_channels(self):
        self.add_block("lin", 12, 13)
        self.add_block("report", 13, 14)
        self.add_block("lin", 15, 16, isLocked=True)
        self.add_block("notice", 15, 16)
        before = self.business()
        for question in (
            "明天有哪些学习安排",
            "我这周都排了哪些任务",
            "最近三天的复习安排",
            "明天安排了几次学习",
            "明天学习安排表",
        ):
            with self.subTest(question=question):
                all_rows = self.turn(question)
                self.assertIn("2 项任务、3 段学习时间，合计 180 分钟", all_rows["text"])
                self.assertEqual([i["id"] for i in all_rows["items"]], ["lin", "report"])
                self.assertIn("线代", all_rows["details"][0])
                self.assertIn("物理", all_rows["details"][1])
                self.assertIn("锁定", all_rows["details"][2])
                self.assertEqual(all_rows["links"][0]["date"], "2026-12-16")
        only = self.turn("那线代呢", channel="wechat")
        self.assertItems(only, "lin")
        self.assertIn("1 项任务、2 段学习时间，合计 120 分钟", only["text"])
        self.assertItems(self.turn("后天呢"))
        self.assertItems(self.turn("明天呢"), "lin")
        self.assertItems(self.turn("我这周安排了多少时间给线代"), "lin")
        self.assertItems(self.turn("明天线代有多少学习时段"), "lin")
        self.assertItems(self.turn("明天《实验报告》的学习计划"), "report")
        self.assertIn("空档", self.turn("明天有多久拿来学习")["text"])
        self.assertEqual(self.business(), before)
        self.turn("明天的学习时段")
        self.assertEqual(self.turn("勾掉第二项", channel="wechat")["kind"], "done")
        self.assertEqual(self.tasks()["report"]["status"], "completed")
        self.assertEqual(self.tasks()["lin"]["status"], "not_started")

    def test_study_scope_masks_names_and_never_falls_back_to_previous_cards(self):
        rows = self.tasks()
        rows["lin"]["title"] = "周日的约定"
        self.replace(list(rows.values()))
        self.add_block("lin", 12, 13)
        self.add_block("alg", 14, 15)
        before = self.business()
        for phrase in ("明天周日的约定有哪些学习安排", "明天《周日的约定》的学习安排"):
            self.assertItems(self.turn(phrase), "lin")
        for query in ("明天日语有多少学习时段", "明天《没有的任务》的学习计划", "明天物理有哪些学习安排"):
            self.turn("明天的复习计划")
            answer = self.turn(query, channel="wechat")
            self.assertItems(answer)
            self.assertNotIn("合计", answer["text"])
            self.assertNotEqual(self.turn("勾掉第一项")["kind"], "done")
            self.assertEqual(self.business(), before)
        self.turn("明天有哪些学习安排")
        self.turn("查看实验报告")
        self.assertNotIn("学习时间", self.turn("后天呢")["text"])

    def test_calendar_clips_partial_and_overnight_intervals_to_the_requested_time(self):
        self.add_block("report", 23, 23, endAt="2026-12-17T00:30:00+08:00")
        self.add_block("lin", 12, 13)
        self.add_block("alg", 14, 15)
        before = self.business()
        for phrase, count, duration in (
            ("明天12:30到14:15有哪些学习安排", 2, 45),
            ("明天线代12:30之后还有哪些学习时段", 1, 30),
            ("接下来26小时有哪些学习安排", 1, 60),
            ("接下来37小时有哪些学习安排", 3, 180),
            ("明晚学习安排", 1, 60),
            ("后天的复习计划", 1, 30),
            ("明天和后天的学习安排", 4, 210),
        ):
            with self.subTest(query=phrase):
                result = self.turn(phrase)
                self.assertIn(f"{count} 段学习时间", result["text"])
                self.assertIn(f"合计 {duration} 分钟", result["text"])
        self.assertIn("00:00–00:30", self.turn("后天学习安排")["details"][0])
        self.assertItems(self.turn("明天13:00有什么学习安排"))
        self.assertItems(self.turn("明天12:00有什么学习安排"), "lin")
        self.assertEqual(self.business(), before)

    def test_asking_for_a_gap_does_not_replace_weekly_preferences(self):
        before = self.business()
        for text in (
            "周五晚上想写物理实验报告，帮我找一段一个小时的空闲时间",
            "我今天下午几点有空",
            "这周空余时间统计",
            "周三上午九点到十一点有空吗",
            "周五学习时间有多少",
            "下周哪天晚上没课",
        ):
            m = self.turn(text)
            self.assertEqual(before, self.business(), text)
            self.assertEqual(m["kind"], "answer", text)
            self.assertIn("课表", m["text"] + str(m.get("details")), text)
        self.assertEqual(self.turn("周一到周五晚上七点半到十点是我的学习时间")["kind"], "done")
        self.assertEqual(store.workspace(self.db, self.uid, "availability", {})[0]["startTime"], "19:30")

    def test_calendar_question_filters_tasks_by_clock_without_creating_a_watch(self):
        self.timetable()
        before = self.business()
        m = self.turn("明天上午有哪些安排")
        self.assertIn("示例原理", m["details"][0])
        self.assertItems(m)
        self.assertItems(self.turn("明天下午有什么安排"), "eighth", "lin")
        self.assertItems(self.turn("能不能告诉我明天下午有什么ddl"), "eighth", "lin")
        self.assertItems(self.turn("告诉我明天上午有哪些截止"))
        self.assertIn("示例原理", self.turn("明早九点有什么安排")["details"][0])
        self.assertEqual(self.business(), before)

    def test_find_slots_across_study_timetable_and_exam_without_early_rounding(self):
        self.timetable()
        self.add_block()
        self.add_block("lin", 13, 14)
        before = self.business()
        found = self.turn("明天下午有没有连续两个小时空闲")
        self.assertEqual(len(found["details"]), 1)
        self.assertIn("15:00–18:00", found["details"][0])
        self.assertIn("09:50–12:00", str(self.turn("明天上午我什么时候有空")["details"]))
        self.assertNotIn("details", self.turn("12月25日有什么空档"))
        now = NOW.replace(hour=18, minute=2, second=29)
        m = self.turn("我今晚什么时候有空", now=now)
        self.assertIn("18:03–18:40", m["details"][0])
        self.assertIn("20:30–22:00", m["details"][1])
        self.assertEqual(before, self.business())

    def test_one_off_time_does_not_move_deadline_or_change_routine(self):
        before = self.tasks()
        m = self.turn("给实验报告在明天下午三点到四点留一个小时")
        self.assertEqual((m["kind"], m["gesture"]), ("done", "calendar"), m)
        row = self.tasks()["report"]
        block = row["plans"][0]
        self.assertEqual(block["startAt"], "2026-12-16T15:00:00+08:00")
        self.assertEqual(block["endAt"], "2026-12-16T16:00:00+08:00")
        self.assertEqual(row["due"], before["report"]["due"])
        self.assertIn("15:00–16:00", str(self.turn("明天下午有什么安排", channel="wechat")["details"]))
        self.turn("把物理实验报告的计划改到明天下午四点", channel="wechat")
        after = self.tasks()["report"]
        self.assertEqual(after["due"], before["report"]["due"])
        self.assertEqual(after["plans"][0]["endAt"], "2026-12-16T17:00:00+08:00")
        self.assertEqual(after["plans"][0]["id"], block["id"])
        self.turn("撤回")
        self.assertEqual(self.tasks()["report"], row)
        self.turn("撤回")
        self.assertEqual(self.tasks(), before)
        self.assertEqual(self.tasks("other"), before)
        self.assertEqual(store.version(self.db, self.uid, "availability"), 0)

    def test_moves_do_not_fall_back_to_changing_due_or_title(self):
        before = self.business()
        for text in (
            "把物理实验报告的计划改到明天下午四点",
            "取消物理实验报告的学习安排",
            "把周五晚上的学习取消",
            "我想明天下午三点写实验报告",
            "周五下午3点到4点做实验报告可以吗？",
        ):
            self.turn(text)
            self.assertEqual(self.business(), before, text)
        self.assertEqual(self.turn("把调研计划改到明天")["kind"], "done")
        self.assertEqual(self.tasks()["survey"]["due"]["date"], "2026-12-16")

    def test_relative_block_shift_is_not_a_deadline_change(self):
        self.assertEqual(self.turn("明晚八点到九点写《实验报告》")["kind"], "done")
        original = self.tasks()["report"]
        self.assertEqual(original["plans"][0]["startAt"], "2026-12-16T20:00:00+08:00")
        for text, want in [
            ("把《实验报告》的学习时段推迟2小时", "2026-12-16T22:00"),
            ("把它的计划往后推一天", "2026-12-17T22:00"),
            ("把实验报告的学习时间设为周六晚上7点到9点", "2026-12-19T19:00"),
        ]:
            self.assertEqual(self.turn(text, channel="wechat")["kind"], "done", text)
            row = self.tasks()["report"]
            self.assertEqual(row["plans"][0]["startAt"][:16], want, text)
            self.assertEqual(row["due"], original["due"])
            self.assertEqual(store.version(self.db, self.uid, "availability"), 0)
        before = self.business()
        for text in (
            "周五有空是哪个时间段",
            "我明天早上七点到九点有空",
            "周四有空",
            "不要把实验报告的学习时间推迟两天",
            "把实验报告的计划改到下午",
        ):
            self.turn(text)
            self.assertEqual(before, self.business(), text)
        self.assertEqual(self.turn("明晚七点半写开题报告，帮忙记一下")["kind"], "done")

    def test_find_time_for_a_named_task_then_select_on_the_other_channel(self):
        self.timetable()
        self.add_block()
        old = self.tasks()
        before = self.business()
        result = self.turn("我想给实验报告留一小时，我明天下午几点方便？")
        self.assertIn("12:00–14:00", result["details"][0])
        self.assertIn("15:00–18:00", result["details"][1])
        self.assertIn("前 60 分钟", result["text"])
        self.assertIn("选第2段", result["suggestions"])
        preview = self.turn("就第二段吧", channel="wechat")
        self.assertItems(preview, "report")
        self.assertIn("15:00–16:00", preview["text"])
        self.assertEqual(self.business(), before)
        self.turn("确认")
        self.assertEqual(self.tasks()["report"]["plans"][-1]["startAt"], "2026-12-16T15:00:00+08:00")
        self.assertEqual(self.tasks()["report"]["plans"][-1]["endAt"], "2026-12-16T16:00:00+08:00")
        self.turn("撤回", channel="wechat")
        self.assertEqual(self.tasks(), old)

    def test_named_window_asks_about_daytime_and_never_extends_a_deadline(self):
        self.timetable()
        before = self.business()
        prior = self.tasks()
        phrase = "我明天从三点到五点有空，把线代第六次作业安排进去"
        proposed = self.turn(phrase, channel="wechat")
        self.assertEqual(proposed["kind"], "ask")
        self.assertItems(proposed, "lin")
        self.assertIn("先按下午", str(proposed["details"]))
        self.assertIn("15:00–16:00", proposed["text"])
        self.assertIn("线代", proposed["text"])
        self.assertEqual(proposed["links"][0]["date"], "2026-12-16")
        self.assertEqual(before, self.business())
        self.turn("取消")
        self.turn("确认")
        self.assertEqual(before, self.business())
        explicit = self.turn("我明天从03:00到05:00有空，把实验报告安排进去")
        self.assertIn("03:00–05:00", explicit["text"])
        self.assertNotIn("先按下午", str(explicit))
        self.turn("取消")
        self.turn(phrase)
        self.turn("确认", channel="wechat")
        saved = self.tasks()
        self.assertEqual(saved["alg"], prior["alg"])
        self.assertEqual(saved["lin"]["due"], prior["lin"]["due"])
        self.assertEqual(saved["lin"]["plans"][0]["endAt"], "2026-12-16T16:00:00+08:00")
        self.assertEqual(self.tasks("other"), prior)

    def test_appointment_inquiries_denials_and_conflicts_cannot_be_confirmed(self):
        self.timetable()
        before = self.business()
        for phrase, detail in (
            ("我明天上午八点到九点有空，把实验报告安排进去", "没找到空档"),
            ("我明天从三点到五点有空，先不要把线代第六次作业安排进去", ""),
            ("我想给第六次作业留一小时，我明天下午几点方便", "课程和完整任务名"),
            ("明天下午三点到四点能不能写《实验报告》", "空档"),
            ("明天下午三点到四点可以写实验报告吗", "空档"),
            ("我明天从17:00到18:00有空，把线代第六次作业安排进去", "没找到空档"),
            ("我明天下午几点方便", "空档"),
        ):
            self.assertIn(detail, self.turn(phrase)["text"])
            self.turn("确认", channel="wechat")
            self.assertEqual(self.business(), before, phrase)
        self.assertEqual(self.turn("明天下午三点到四点写《实验报告》")["kind"], "done")

    def test_named_gap_choice_checks_elapsed_time_and_calendar_revisions(self):
        phrase = "想给实验报告留一小时，明天上午几点有空"
        self.turn(phrase)
        self.timetable()
        self.assertIn("课表有变化", self.turn("选第一段")["text"])
        self.turn(phrase)
        self.assertIn("过期", self.turn("第一段", now=NOW + timedelta(minutes=11))["text"])
        self.turn(phrase)
        self.add_block("lin", 10, 11)
        self.assertIn("清单或课表有变化", self.turn("用第一段")["text"])
        self.turn("确认")
        self.assertFalse(self.tasks()["report"]["plans"])

    def test_named_gap_keeps_date_precision_distinct_from_a_real_last_minute_deadline(self):
        phrase = "我想给实验报告留一小时，明天上午几点方便？"
        day = dict(precision="date", date="2026-12-17")
        self.replace([task("report", "实验报告", due=day)])
        before = self.business()
        for query in (phrase, "我明天从三点到五点有空，把实验报告安排进去"):
            answer = self.turn(query, channel="wechat")
            self.assertIn("12月17日截止，未设具体时间", str(answer))
            self.assertNotIn("23:59", str(answer))
            self.assertEqual(self.business(), before)
        self.turn("取消")
        for clock in ("23:59", "10:40"):
            exact = dict(day, precision="datetime", date="2026-12-16", time=clock)
            self.replace([task("report", "实验报告", due=exact)])
            message = self.turn(phrase)
            self.assertIn(f"12月16日 {clock} 截止", message["text"])
            self.assertNotIn("未设具体时间", str(message))
            if clock == "10:40":
                self.assertIn("08:00–10:40", str(message["details"]))
            self.assertEqual(self.tasks()["report"]["due"], exact)
        self.replace([task("report", "实验报告", due=None, eventAt=day)])
        event = self.turn(phrase)
        self.assertIn("12月17日开始，未设具体时间", event["text"])
        self.assertNotIn("截止", event["text"])

    def test_named_booking_confirmation_rechecks_new_classes(self):
        before = self.tasks()
        self.assertEqual(self.turn("我明天上午八点到十点有空，帮我安排实验报告")["kind"], "ask")
        self.timetable()
        self.assertIn("冲突", self.turn("确认", channel="wechat")["text"])
        self.assertEqual(before, self.tasks())

    def test_slot_selection_across_channels_revalidates_task_and_time(self):
        self.timetable()
        self.add_block()
        before = self.tasks()
        m = self.turn("明天下午有哪些空档")
        self.assertIn("12:00–14:00", m["details"][0])
        self.assertIn("15:00–18:00", m["details"][1])
        m = self.turn("第二段用一个小时写《实验报告》", channel="wechat")
        self.assertEqual(m["kind"], "ask", m)
        self.assertIn("15:00–16:00", m["text"])
        self.assertEqual(before, self.tasks())
        self.turn("确认")
        self.assertEqual(len(self.tasks()["report"]["plans"]), 2)
        self.assertEqual(self.tasks()["report"]["plans"][-1]["startAt"], "2026-12-16T15:00:00+08:00")
        self.turn("明天下午有哪些空档")
        self.add_block("lin", 12, 13)
        m = self.turn("第一段用30分钟做《实验报告》", channel="wechat")
        self.assertNotEqual(m["kind"], "done")
        self.turn("确认")
        self.assertEqual(len(self.tasks()["report"]["plans"]), 2)

    def test_reservation_checks_classes_locks_other_bookings_and_deadlines(self):
        self.timetable()
        self.add_block(isLocked=True)
        before = self.business()
        for text in (
            "明天上午9点到10点做实验报告",
            "明天13:30到14:30写实验报告",
            "把实验报告的学习计划改到周五下午三点",
            "删除实验报告的第一段学习时间",
            "周五下午三点到四点写线代第六次作业",
            "今天上午八点到九点写实验报告",
        ):
            answer = self.turn(text)
            self.assertNotEqual(answer["kind"], "done", text)
            self.turn("确认")
            self.assertEqual(self.business(), before, text)
        m = self.turn("明天下午三点到四点做实验报告")
        self.assertEqual(m["kind"], "done", m)
        self.assertEqual(len(self.tasks()["report"]["plans"]), 2)

    def test_removing_a_single_block_preserves_task_and_undo_does_not_double_book(self):
        self.add_block()
        self.add_block(start=16, end=17)
        before = self.tasks()
        m = self.turn("取消《实验报告》的第2段学习安排")
        self.assertEqual(m["kind"], "ask", m)
        self.assertIn("16:00–17:00", m["text"])
        self.assertEqual(before, self.tasks())
        self.turn("确认", channel="wechat")
        after = self.tasks()["report"]
        self.assertEqual(len(after["plans"]), 1)
        self.assertEqual(after["due"], before["report"]["due"])
        self.assertFalse(after.get("recycleBin"))
        self.add_block("lin", 16, 17)
        self.assertEqual(self.turn("撤回")["kind"], "error")
        self.assertEqual(self.tasks()["report"], after)


class CalendarAndSettingsTests(ButlerCase):
    def test_date_precision_priority_and_time_boundaries(self):
        rows = fixtures()
        rows.append(task("day", "上传 slides", due=dict(date="2026-12-15", precision="date")))
        rows.append(
            task("midday", "小组演示", due=dict(date="2026-12-15", time="12:15", precision="datetime"))
        )
        self.replace(rows)
        for text, keys in [
            ("今天只有日期的作业", ["day"]),
            ("今天下午3点前有哪些截止", ["midday"]),
            ("今天下午三点到五点截止的任务", ["alg", "notes"]),
            ("接下来48小时要交哪些作业", ["alg", "notes", "lin", "eighth", "midday"]),
            ("未来90分钟有哪些截止", ["midday"]),
            ("下周截止的优先级为中等的作业", ["report"]),
            ("今天晚上要交的作业", []),
            ("明天以后还有哪些任务", ["report"]),
        ]:
            with self.subTest(text=text):
                self.assertItems(self.turn(text), *keys)
        result = self.turn("下周二晚上九点交论文")
        self.assertEqual(result["kind"], "ask")
        self.assertEqual(len(self.tasks()), len(rows))
        self.assertEqual(self.turn("确认")["items"][0]["time"], "21:00")

    def test_refine_search_across_pages_and_ordinal_scope(self):
        rows = [task(f"lab-{i}", f"第{i + 1}次实验", "物理" if i < 9 else "化学", i) for i in range(12)]
        self.replace(rows)
        self.assertEqual(len(self.turn("查看任务清单")["items"]), 8)
        self.assertItems(self.turn("只看化学"), "lab-9", "lab-10", "lab-11")
        self.turn("把第一项勾掉")
        self.assertEqual(self.tasks()["lab-9"]["status"], "completed")
        self.assertEqual(self.tasks()["lab-0"]["status"], "not_started")
        self.turn("查看全部任务")
        self.assertItems(self.turn("下一页"), "lab-8", "lab-9", "lab-10", "lab-11")
        result = self.turn("打开《第六次实验》")
        self.assertEqual(result["links"][0]["taskId"], "lab-5")
        self.assertItems(self.turn("把它的优先级改为高"), "lab-5")
        self.assertEqual(self.tasks()["lab-5"]["priority"], "high")

    def test_preferences_are_shared_and_user_editable(self):
        self.turn("以后叫我小汪", channel="wechat")
        self.turn("以后说话简短点")
        self.turn("默认专注半小时")
        self.turn("每步拆成15分钟")
        self.turn("周一到周五晚上七点半到十点是我的学习时间")
        self.turn("记住我周六要回家")
        self.turn("关闭每日开场")
        self.turn("收尾改到晚上十点")
        self.turn("关闭微信推送")
        prefs = self.state()["preferences"]
        self.assertEqual(
            (prefs["address"], prefs["tone"], prefs["focusMinutes"], prefs["stepMinutes"]),
            ("小汪", "简短", 30, 15),
        )
        self.assertFalse(prefs["morning"] or prefs["wechat"])
        self.assertEqual(prefs["eveningAt"], "22:00")
        self.assertIn("周六要回家", prefs["notes"][0])
        self.assertEqual(store.workspace(self.db, self.uid, "availability", {})[0]["startTime"], "19:30")
        self.assertEqual(self.state("other")["preferences"], store.DEFAULTS)
        body = self.body("", update=dict(preferences=dict(prefs, tone="温柔", notes=[])))
        del body["text"]
        edited = engine.execute(self.db, self.uid, body, app.ApiError, kind="change", now=NOW)
        self.assertEqual(edited["preferences"]["notes"], [])
        self.assertEqual(edited["preferences"]["tone"], "温柔")
        self.turn("撤销", channel="wechat")
        self.assertEqual(self.state()["preferences"], prefs)
        self.assertIn("小汪", self.turn("你记住了什么")["text"])

    def test_reminders_and_scheduled_sync(self):
        self.turn("作业提前一天和一小时提醒")
        self.turn("只有日期的作业当天早上八点提醒")
        saved = push_schedule.read(self.db, self.uid)
        self.assertEqual(
            (saved["timedMinutes"], saved["dateDays"], saved["dateTime"]), ([1440, 60], [0], "08:00")
        )
        self.turn("关闭作业提醒")
        self.assertEqual(push_schedule.read(self.db, self.uid)["timedMinutes"], [])
        self.turn("撤回")
        self.assertEqual(push_schedule.read(self.db, self.uid)["timedMinutes"], [1440, 60])
        self.assertIn("还没启用", self.turn("开启定时同步")["text"])
        self.assertEqual(self.turn("触发教学网同步")["links"][0]["target"], "credentials")
        self.assertIn("没有找到", self.turn("重试失败项")["text"])

    def test_focus_starts_links_pauses_and_ends_using_the_same_workspace(self):
        self.turn("默认专注半小时")
        self.turn("开始专注", channel="wechat")

        def timer():
            return store.workspace(self.db, self.uid, "focus", {})[0]

        self.assertTrue(timer()["running"])
        self.assertEqual(timer()["duration"], 1800)
        self.turn("关联专注到读书笔记")
        self.assertEqual(timer()["taskId"], "notes")
        self.turn("暂停专注", channel="wechat")
        self.assertFalse(timer()["running"])
        self.turn("继续专注")
        self.assertTrue(timer()["running"])
        self.turn("请帮我结束专注了吗")
        self.assertTrue(timer()["running"])
        self.turn("结束专注")
        self.assertFalse(timer()["running"])
        self.assertEqual(timer()["remaining"], 0)
        self.assertIn("没有", self.turn("查看专注计时")["text"])
        self.assertEqual(self.turn("这周学习回顾")["links"][0]["target"], "review")

    def test_notices_keep_auditable_copy_and_undo_together(self):
        for word, kind in [("延期", "postpone"), ("取消", "cancel"), ("更新", "update")]:
            with self.subTest(word=word):
                base = fixtures()
                base[8].update(
                    title="第八次作业" + word + "通知",
                    description="见新材料",
                    recognitionHistory=[dict(noticeType=kind)],
                )
                self.replace(base)
                before = self.tasks()
                prompt = self.turn("处理" + word + "通知")
                self.assertItems(prompt, "notice", "eighth")
                self.assertEqual(prompt["kind"], "ask")
                self.assertEqual(self.tasks(), before)
                self.turn("确认")
                changed = self.tasks()
                self.assertEqual(changed["notice"]["status"], "completed")
                if kind == "cancel":
                    self.assertTrue(changed["eighth"]["recycleBin"])
                if kind == "postpone":
                    self.assertEqual(changed["eighth"]["due"]["date"], "2026-12-21")
                if kind == "update":
                    self.assertIn("见新材料", changed["eighth"]["description"])
                self.turn("撤销")
                self.assertEqual(self.tasks(), before)


class ProactiveTests(ButlerCase):
    def tick(self, when, opened=False):
        with patch.object(time, "time", return_value=when.timestamp()):
            events.tick(self.db, self.uid, now=when, opened=opened, force=True)
            self.db.commit()
        return [m for m in self.state()["messages"] if m["channel"] == "system"]

    def quiet_defaults(self):
        prefs = dict(store.DEFAULTS, morning=False, evening=False, tips=False, deadline=False)
        self.db.execute(
            "UPDATE butler_accounts SET preferences=? WHERE user_id=?", (store.encode(prefs), self.uid)
        )
        self.db.commit()

    def focus_at(self, words, elapsed=0, channel="web"):
        now = NOW + timedelta(seconds=elapsed)
        with (
            patch.object(time, "time", return_value=now.timestamp()),
            patch("focus_history.now_ms", return_value=int(now.timestamp() * 1000)),
        ):
            return self.turn(words, channel=channel, now=now)

    def test_one_round_alert_tracks_a_pause_and_survives_a_restart(self):
        self.quiet_defaults()
        other = self.tasks("other")
        start = self.focus_at("开始专注二十五分钟，结束时提醒我交卷")
        self.assertEqual(start["focusMinutes"], 25)
        self.assertEqual(start["changed"], ["focus", "rules"])
        self.assertTrue(start["undo"])
        self.assertEqual(self.focus_at("暂停专注", 60, "wechat")["kind"], "done")
        self.assertEqual(self.focus_at("关联到《实验报告》专注", 90)["kind"], "done")
        self.assertFalse(self.tick(NOW + timedelta(minutes=26)))
        self.focus_at("继续专注", 1620)
        with store.connect(self.path) as fresh:
            events.tick(fresh, self.uid, now=NOW + timedelta(seconds=3059), force=True)
        self.assertTrue(self.state()["rules"])
        finished = self.tick(NOW + timedelta(seconds=3060))
        self.assertEqual(len(finished), 1)
        self.assertIn("交卷", finished[0]["text"])
        self.assertEqual(finished[0]["gesture"], "stretch")
        self.assertFalse(self.state()["rules"])
        self.assertFalse(any(m.get("undo") for m in self.state()["messages"] if m["id"] == start["id"]))
        self.assertEqual(len(self.tick(NOW + timedelta(minutes=59))), 1)
        self.assertEqual(self.tasks("other"), other)
        self.assertFalse(self.state("other")["messages"])

    def test_short_timer_followups_cross_channels_and_keep_the_round_and_task(self):
        self.quiet_defaults()
        began = self.focus_at("现在开始专注30分钟写实验报告")
        self.assertItems(began, "report")
        self.assertEqual(began["focusMinutes"], 30)
        pause = self.focus_at("暂停一下，我要下楼拿外卖", 65, "wechat")
        self.assertIn("还剩 28 分 55 秒", pause["text"])
        paused, version = store.workspace(self.db, self.uid, "focus", {})
        self.assertEqual((paused["remaining"], paused["running"], paused["taskId"]), (1735, False, "report"))
        resume = self.focus_at("回来了，继续吧", 180)
        self.assertIn("已继续", resume["text"])
        current, revision = store.workspace(self.db, self.uid, "focus", {})
        self.assertTrue(current["running"])
        self.assertEqual(
            (current["endsAt"], revision), (int(NOW.timestamp() + 180 + 1735) * 1000, version + 1)
        )
        self.assertEqual(self.focus_at("结束吧", 200, "wechat")["kind"], "ask")
        self.assertEqual(store.workspace(self.db, self.uid, "focus", {})[1], revision)
        self.assertIn("1 分 35 秒", self.focus_at("确认", 210)["text"])
        self.assertEqual(self.tasks()["report"]["status"], "not_started")
        self.focus_at("以后每天专注默认都是40分钟", 214)
        self.assertEqual(self.focus_at("现在开始", 215, "wechat")["focusMinutes"], 40)

    def test_short_timer_controls_expire_and_cannot_affect_a_different_round(self):
        self.quiet_defaults()
        self.focus_at("专注30分钟")
        self.focus_at("暂停一下", 15)
        paused, revision = store.workspace(self.db, self.uid, "focus", {})
        self.assertEqual(self.focus_at("我回来了，继续", 820, "wechat")["kind"], "ask")
        self.assertEqual(store.workspace(self.db, self.uid, "focus", {})[1], revision)
        # The timer page can replace this round after a question without changing the chat.
        self.db.execute(
            "UPDATE workspace SET version=version+1 WHERE name='focus' AND user_id=?", (self.uid,)
        )
        self.db.commit()
        self.assertIn("另一处", self.focus_at("确认", 822)["text"])
        self.assertEqual(store.workspace(self.db, self.uid, "focus", {}), (paused, revision + 1))
        self.focus_at("查看专注计时", 825)
        self.focus_at("查查明天的作业", 826, "wechat")
        self.focus_at("继续", 827)
        self.assertEqual(store.workspace(self.db, self.uid, "focus", {}), (paused, revision + 1))
        self.assertEqual(self.focus_at("继续专注", 830)["kind"], "done")
        self.focus_at("不要暂停", 833)
        self.assertTrue(store.workspace(self.db, self.uid, "focus", {})[0]["running"])

    def test_round_finish_is_not_lost_if_the_next_timer_starts_before_the_tick(self):
        self.quiet_defaults()
        self.focus_at("给《实验报告》开个半小时的计时器，结束后提醒我交到 BlackBoard")
        self.focus_at("结束专注", 17, "wechat")
        self.focus_at("开始专注30分钟", 18)
        result = self.tick(NOW + timedelta(seconds=25))
        self.assertEqual(len(result), 1)
        self.assertIn("交到 BlackBoard", result[0]["text"])
        self.assertFalse(self.state()["rules"])
        self.assertEqual(len(self.tick(NOW + timedelta(seconds=1819))), 1)
        self.focus_at("开个一分钟的番茄钟，到点提醒我休息", 1820)
        self.focus_at("开始专注1分钟", 1881)
        self.assertIn("休息", self.tick(NOW + timedelta(seconds=1885))[1]["text"])
        self.assertEqual(len(self.tick(NOW + timedelta(seconds=1950))), 2)

    def test_round_reminder_can_be_added_while_paused_and_undone_independently(self):
        self.quiet_defaults()
        before = self.business()
        self.assertEqual(self.focus_at("本轮专注结束时提醒我交卷")["kind"], "ask")
        self.assertEqual(self.business(), before)
        self.focus_at("开个20分钟的专注，结束时提醒我读论文", 0, "wechat")
        timer = store.workspace(self.db, self.uid, "focus", {})
        self.assertIn("计时状态不变", self.focus_at("撤回", 10)["text"])
        self.assertEqual(store.workspace(self.db, self.uid, "focus", {}), timer)
        self.focus_at("暂停专注", 20)
        for n in (25, 26):
            self.focus_at("这轮结束时提醒我去上课", n, "wechat")
        self.assertEqual(len(self.state()["rules"]), 1)
        self.assertIn("已暂停", self.focus_at("查看专注计时", 27)["text"])
        self.focus_at("取消第1条提醒", 28)
        self.assertFalse(self.state()["rules"])
        self.focus_at("结束专注", 29)
        self.focus_at("开始专注", 30)
        self.assertEqual(self.focus_at("撤回", 31)["kind"], "error")
        self.assertFalse(self.state()["rules"])
        self.assertFalse(self.tick(NOW + timedelta(minutes=26)))

    def test_round_reminders_respect_negation_questions_permission_and_quota(self):
        self.quiet_defaults()
        before = self.business()
        for phrase in (
            "如果开始专注25分钟，结束时提醒我交卷",
            "先别开始专注，结束时提醒我交卷",
            "开个半小时专注，结束后提醒我喝水，顺便删掉实验报告",
            "开个20分钟的专注，下次结束时提醒我休息",
            "本轮专注结束时提醒我",
            "我刚才说过开始专注，结束时提醒我交卷吗",
        ):
            self.focus_at(phrase)
            self.focus_at("确认")
            self.assertEqual(self.business(), before, phrase)
        prompt = "开个25分钟的专注，结束时提醒我交卷"
        with patch.dict(os.environ, NIUMA_PUSH_TEST_USERS="other"):
            self.assertEqual(self.focus_at(prompt)["kind"], "guide")
            self.assertEqual(self.business(), before)
        self.focus_at("暂停自定义提醒")
        paused = self.business()
        self.assertEqual(self.focus_at(prompt)["kind"], "ask")
        self.assertEqual(self.business(), paused)
        self.focus_at("恢复自定义提醒")
        for i in range(30):
            self.db.execute(
                "INSERT INTO butler_rules VALUES(?,?,?,?,?)",
                (self.uid, "more" + str(i), "保留", store.encode(dict(event="focus")), "[]"),
            )
        self.db.commit()
        full = self.business()
        self.assertEqual(self.focus_at(prompt)["kind"], "ask")
        self.assertEqual(self.business(), full)

    def test_approved_round_notice_is_scoped_and_does_not_replace_recurring_reminders(self):
        self.quiet_defaults()
        self.focus_at("每次专注结束时提醒我休息")
        before = self.business()
        self.assertEqual(self.focus_at("可以开个25分钟的专注，结束时提醒我交卷吗？")["kind"], "ask")
        self.assertEqual(self.business(), before)
        self.assertEqual(self.focus_at("确认", 2, "wechat")["kind"], "done")
        self.assertEqual(len(self.state()["rules"]), 2)
        self.focus_at("结束专注", 120)
        messages = self.tick(NOW + timedelta(seconds=121))
        self.assertEqual(len(messages), 2)
        self.assertIn("交卷。", messages[1]["text"])
        self.assertEqual(len(self.state()["rules"]), 1)
        self.focus_at("开始专注", 130)
        self.focus_at("结束专注", 140)
        self.assertEqual(len(self.tick(NOW + timedelta(seconds=142))), 3)

    def test_lead_belongs_to_remaining_minutes_and_does_not_fire_after_early_stop(self):
        self.quiet_defaults()
        before = self.business()
        for phrase in (
            "专注五分钟，结束前十分钟提醒我保存",
            "如果我没有完成专注就告诉我",
            "今天结束时提醒我专注",
            "快结束时提醒我保存",
            "如果专注没完成就提醒我",
        ):
            answer = self.focus_at(phrase)
            self.assertNotIn(answer["kind"], ("done", "queued"), phrase)
            self.assertEqual(self.business(), before)
        result = self.focus_at("专注25分钟，结束前5分钟提醒我保存")
        self.assertEqual(result["kind"], "done")
        self.assertIn("还剩 5 分钟", result["text"])
        self.focus_at("暂停专注", 600, "wechat")
        self.assertFalse(self.tick(NOW + timedelta(seconds=1500)))
        self.focus_at("继续专注", 1800)
        self.assertFalse(self.tick(NOW + timedelta(seconds=2399)))
        self.assertIn("保存", self.tick(NOW + timedelta(seconds=2400))[0]["text"])
        self.assertFalse(self.state()["rules"])
        self.focus_at("结束专注", 2600)
        self.focus_at("开20分钟番茄钟", 2700)
        added = self.focus_at("本轮专注还剩五分钟的时候提醒我复查", 2750)
        self.assertEqual(added["kind"], "done")
        self.focus_at("结束专注", 3100)
        self.assertEqual(len(self.tick(NOW + timedelta(seconds=4000))), 1)
        self.assertFalse(self.state()["rules"])

    def test_no_clock_in_a_recurring_focus_message_replaces_the_actual_trigger(self):
        self.quiet_defaults()
        msg = self.focus_at("每次专注结束后提醒我看下明天8点的课")
        self.assertIn("每轮专注", msg["text"])
        self.assertNotIn("reminderTime", msg)
        self.focus_at("开个专注")
        self.focus_at("结束专注", 30)
        self.focus_at("开个20分钟的专注", 31)
        events_now = self.tick(NOW + timedelta(seconds=35))
        self.assertEqual(len(events_now), 1)
        self.assertIn("看下明天8点的课", events_now[0]["text"])
        self.assertEqual(len(self.tick(NOW + timedelta(seconds=1232))), 2)
        self.focus_at("开始专注", 1233)
        self.assertEqual(len(self.tick(NOW + timedelta(seconds=1234))), 2)
        self.assertEqual(len(self.state()["rules"]), 1)

    def test_task_offset_is_bound_to_one_task_not_the_account(self):
        self.quiet_defaults()
        original = self.business()
        self.assertEqual(self.turn("提醒我提前一天交英语作文")["kind"], "error")  # already overdue
        for phrase in (
            "给《不存在的报告》设个提前一天的提醒",
            "初等几何作业提前十分钟提醒我",
            "除了周五的早报，其他提醒全关闭",
            "打开管家提醒，不要在上课期间",
        ):
            self.assertIn(self.turn(phrase)["kind"], ("ask", "error"))
            self.assertEqual(self.business(), original, phrase)
        self.assertEqual(self.turn("第六次作业提前两小时提醒我")["kind"], "ask")
        self.assertEqual(self.business(), original)
        answer = self.turn("线代那份", channel="wechat")
        self.assertIn("14:00", answer["text"])
        self.assertItems(answer, "lin")
        self.assertEqual(push_schedule.read(self.db, self.uid), original[3])
        self.assertFalse(self.tick(NOW.replace(hour=14)))
        self.turn("把线代第六次作业改到周五晚上七点")
        self.assertFalse(self.tick(NOW.replace(hour=14) + timedelta(days=1)))
        actual = self.tick(NOW.replace(hour=17) + timedelta(days=3))
        self.assertEqual(len(actual), 1)
        self.assertItems(actual[-1], "lin")
        self.assertEqual(self.tick(NOW.replace(hour=18) + timedelta(days=3)), actual)
        self.turn("完成线代第六次作业")
        self.assertEqual(self.tick(NOW.replace(hour=20) + timedelta(days=3)), actual)
        self.assertEqual(self.state()["rules"], [])
        self.turn("作业提前一小时和十分钟提醒")
        self.assertEqual(push_schedule.read(self.db, self.uid)["timedMinutes"], [60, 10])

    def test_creating_a_task_and_lead_is_one_reversible_change(self):
        self.quiet_defaults()
        before = self.business()
        failed = self.turn("新建任务《实验预习》明天九点截止，提前两天提醒我")
        self.assertEqual(failed["kind"], "error")
        self.assertEqual(self.business(), before)
        self.assertEqual(self.turn("新建任务《算法报告》下周四交，提前两小时提醒我")["kind"], "ask")
        self.assertEqual(self.business(), before)
        created = self.turn("下午三点", channel="wechat")
        self.assertIn("2026-12-24 13:00", created["text"])
        self.assertEqual(created["changed"], ["tasks", "rules"])
        task_id = created["items"][0]["id"]
        self.assertEqual(self.tasks()[task_id]["title"], "算法报告")
        self.assertEqual(len(self.state()["rules"]), 1)
        self.turn("撤回", channel="wechat")
        self.assertTrue(self.tasks()[task_id]["recycleBin"])
        self.assertEqual(self.state()["rules"], [])
        self.assertFalse(self.tick(NOW.replace(hour=13) + timedelta(days=9)))

    def test_edit_a_specific_offset_and_undo_without_replacing_global_schedule(self):
        self.quiet_defaults()
        self.turn("给《实验报告》设个提前一天的提醒")
        prior = self.state()["rules"]
        self.assertEqual(len(prior), 1)
        self.assertIn("15:00", self.turn("《实验报告》的提醒改为提前一小时")["text"])
        self.assertEqual(len(self.state()["rules"]), 1)
        self.turn("撤回")
        self.assertEqual(self.state()["rules"], prior)
        received = self.tick(NOW.replace(hour=16) + timedelta(days=6))
        self.assertEqual(len(received), 1)
        self.assertItems(received[0], "report")

    def test_quiet_hours_keep_alarms_in_history_and_resume_without_replay(self):
        self.quiet_defaults()
        before = self.business()
        self.assertEqual(self.turn("记住我习惯早睡，晚上十一点以后别打扰我")["kind"], "ask")
        self.assertEqual(self.business(), before)
        self.turn("确认", channel="wechat")
        prefs = self.state()["preferences"]
        self.assertTrue(prefs["quiet"])
        self.assertTrue(prefs["custom"])
        for hour in (23, 0, 7):
            self.assertTrue(store.muted(prefs, NOW.replace(hour=hour)))
        for hour in (8, 19, 22):
            self.assertFalse(store.muted(prefs, NOW.replace(hour=hour)))
        self.turn("每天晚上十一点半提醒我喝水")
        self.turn("每天早上八点提醒我去晨跑")
        night = self.tick(NOW.replace(hour=23, minute=31))
        self.assertEqual(len(night), 1)
        self.assertTrue(night[-1]["silent"])
        self.assertEqual(self.state()["unread"], 0)
        tomorrow = NOW + timedelta(days=1)
        early = self.tick(tomorrow.replace(hour=8))
        self.assertEqual(len(early), 2)
        self.assertNotIn("silent", early[-1])
        self.assertIn("晨跑", early[-1]["text"])
        self.assertEqual(self.state()["unread"], 1)
        self.assertTrue(self.turn("接下来两小时别打扰我", now=tomorrow)["undo"])
        self.assertTrue(store.muted(self.state()["preferences"], tomorrow + timedelta(hours=1)))
        self.assertFalse(store.muted(self.state()["preferences"], tomorrow + timedelta(hours=2)))
        self.turn("撤回", now=tomorrow)
        self.assertEqual(self.state()["preferences"]["snoozeUntil"], 0)
        self.assertTrue(self.state()["preferences"]["quiet"])

    def test_two_live_briefings_share_one_confirmation_and_one_undo(self):
        self.quiet_defaults()
        before = self.business()
        request = "以后早上 8 点半告诉我今天有什么要交的，晚上十点给我总结完成情况"
        prompt = self.turn(request)
        self.assertIn("08:30 每日开场", prompt["text"])
        self.assertIn("22:00 每日收尾", prompt["text"])
        self.assertEqual(before, self.business())
        self.turn("取消", channel="wechat")
        self.turn("确认")
        self.assertEqual(before, self.business())
        self.turn(request, channel="wechat")
        receipt = self.turn("确认")
        self.assertIn("每日开场 08:30、每日收尾 22:00", receipt["text"])
        prefs = self.state()["preferences"]
        self.assertTrue(prefs["morning"] and prefs["evening"])
        self.assertEqual((prefs["morningAt"], prefs["eveningAt"]), ("08:30", "22:00"))
        self.assertEqual(self.state()["rules"], [])
        self.turn("撤回", channel="wechat")
        self.assertEqual(before, self.business())

    def test_daily_subject_uses_real_task_data_and_retains_personal_alarms(self):
        self.quiet_defaults()
        for ask, description in (
            ("我需要你每天早上八点跟我说今天要交的", "08:00 每日开场"),
            ("每天晚上九点帮我看看还有哪些没做", "21:00 每日收尾"),
            ("以后睡前10点告诉我还有哪些没做的", "22:00 每日收尾"),
        ):
            self.assertIn(description, self.turn(ask)["text"])
            self.turn("确认", channel="wechat")
        self.assertFalse(self.state()["rules"])
        self.assertEqual(self.turn("每天早上八点提醒我交作业")["kind"], "done")
        self.assertEqual(self.turn("以后睡前十点提醒我刷牙")["kind"], "done")
        self.assertEqual(len(self.state()["rules"]), 2)
        tomorrow = NOW + timedelta(days=1)
        first = self.tick(tomorrow.replace(hour=8))
        self.assertEqual(len(first), 2)
        self.assertTrue(any("交作业" in m["text"] for m in first))
        morning = next(m for m in first if "截止" in m["text"])
        self.assertItems(morning, "lin", "eighth")
        self.assertIn("4 项过期", morning["text"])
        self.replace([task("fresh", "临时作业", days=1)])
        self.assertEqual(len(self.tick(tomorrow.replace(hour=21, minute=59))), 2)
        latest = self.tick(tomorrow.replace(hour=22))[2:]
        self.assertEqual(len(latest), 2)
        self.assertTrue(any("刷牙" in m["text"] for m in latest))
        self.assertItems(next(m for m in latest if "做完" in m["text"]), "fresh")

    def test_today_only_quiet_request_does_not_disable_or_replay_recurring_alerts(self):
        self.quiet_defaults()
        self.turn("每天晚上九点提醒我背单词")
        before = self.state()["preferences"]
        self.assertIn("明天零点恢复", self.turn("今天先别催我，明天再提醒")["text"])
        self.assertEqual(before, self.state()["preferences"])
        self.turn("确认", channel="wechat")
        midnight = (NOW + timedelta(days=1)).replace(hour=0)
        self.assertEqual(self.state()["preferences"], dict(before, snoozeUntil=int(midnight.timestamp())))
        self.assertTrue(self.tick(NOW.replace(hour=21))[0]["silent"])
        self.assertEqual(len(self.tick(midnight)), 1)
        self.assertFalse(self.tick(midnight.replace(hour=21))[1].get("silent"))

    def test_live_report_rechecks_classes_and_distinguishes_no_timetable_from_an_empty_day(self):
        self.quiet_defaults()
        self.replace([])
        prompt = self.turn("每晚九点告诉我明天有哪些课")
        self.assertIn("次日课表", prompt["text"])
        self.assertFalse(self.state()["rules"])
        self.turn("确认", channel="wechat")
        self.turn("每天晚上九点告诉我明天有哪些课")
        self.turn("确认")
        self.assertEqual(len(self.state()["rules"]), 1)
        self.lesson_table(dict(title="数算", location="理教一楼"))
        self.assertFalse(self.tick(NOW.replace(hour=20, minute=59)))
        self.lesson_table(dict(title="数算", location="理教二楼"))
        due = NOW.replace(hour=21)
        report = self.tick(due)[0]
        self.assertIn("明天有 1 节课", report["text"])
        self.assertIn("理教二楼", str(report["details"]))
        self.assertNotIn("理教一楼", str(report))
        self.assertEqual(report["links"][0]["date"], "2026-12-16")
        self.assertEqual(len(self.tick(due)), 1)
        next_day = self.tick(due + timedelta(days=1))
        self.assertEqual(len(next_day), 2)
        self.assertIn("明天没有课", next_day[-1]["text"])
        self.assertEqual(next_day[-1]["links"][0]["date"], "2026-12-17")
        self.db.execute("DELETE FROM workspace WHERE user_id=? AND name='timetable'", (self.uid,))
        empty = self.tick(due + timedelta(days=2))[-1]
        self.assertIn("还没导入课表", empty["text"])
        self.assertEqual(empty["links"][0]["target"], "timetable")
        self.assertFalse(self.state("other")["messages"])

    def test_tomorrow_deadline_report_uses_the_live_list_after_retime_and_undo(self):
        self.quiet_defaults()
        request = "每天晚上九点微信告诉我明天有哪些任务"
        self.assertIn("次日截止且未完成", self.turn(request)["text"])
        self.assertFalse(self.state()["rules"])
        self.assertIn("先在网页提醒", self.turn("确认", channel="wechat")["text"])
        self.turn("改成晚上十点")
        self.turn("确认", channel="wechat")
        self.assertIn("22:00", str(self.state()["rules"]))
        self.turn("撤回")
        self.replace(
            [
                task("written", "已交", days=1, status="completed"),
                task("new", "临时展示", days=1),
                task("later", "演示", days=4),
            ]
        )
        due = NOW.replace(hour=21)
        event = self.tick(due)[0]
        self.assertItems(event, "new")
        self.assertIn("明天有 1 项", event["text"])
        self.assertEqual(event["links"][0]["date"], "2026-12-16")
        next_day = self.tick(due + timedelta(days=1))[-1]
        self.assertItems(next_day)
        self.assertIn("没有明天到期的", next_day["text"])
        self.assertEqual(next_day["links"][0]["date"], "2026-12-17")

    def test_once_only_report_and_conditional_alert_have_different_empty_results(self):
        self.quiet_defaults()
        self.use_timetable(day=6)
        before = self.business()
        for text in (
            "我昨天对你说每天晚上十点告诉我明天有哪些课吗",
            "以后睡前十二点告诉我还有哪些没做",
            "上午九点告诉我明天有哪些课",
        ):
            self.turn(text)
            self.turn("确认", channel="wechat")
            self.assertEqual(before, self.business(), text)
        self.turn("今晚九点如果明天有课就提醒我备好书")
        self.assertIn("只在今天", self.turn("今晚九点告诉我明天有哪些课")["text"])
        self.turn("确认")
        self.assertEqual(len(self.state()["rules"]), 2)
        report = self.tick(NOW.replace(hour=21))
        self.assertEqual(len(report), 1)
        self.assertIn("明天没有课", report[0]["text"])
        self.assertFalse(self.state()["rules"])
        self.assertEqual(len(self.tick(NOW.replace(hour=21) + timedelta(days=1))), 1)

    def test_daily_brief_observes_selected_time_even_when_opened_early(self):
        self.turn("把开场时间改到上午十点")
        self.assertFalse(self.tick(NOW.replace(hour=9), opened=True))
        self.assertEqual(len(self.tick(NOW.replace(hour=10), opened=True)), 1)
        self.assertEqual(len(self.tick(NOW, opened=True)), 1)

    def test_class_reminder_resolves_time_and_place_from_the_imported_timetable(self):
        from test_timetable import xls

        self.quiet_defaults()
        self.turn(timetable=xls())
        self.turn("确认")
        sunday = NOW + timedelta(days=5)
        message = self.turn("明天上课前10分钟提醒我拿书", now=sunday)
        self.assertIn("2026-12-21", message["text"])
        monday = (sunday + timedelta(days=1)).replace(hour=7, minute=48)
        self.assertFalse(self.tick(monday))
        first = self.tick(monday + timedelta(minutes=2))
        self.assertEqual(len(first), 1)
        for text in ["示例原理", "示例楼101", "08:00", "拿书"]:
            self.assertIn(text, first[-1]["text"])
        self.assertEqual(self.tick(monday + timedelta(minutes=3)), first)
        self.assertFalse(self.state()["rules"])

    def test_paused_rules_keep_their_schedule_and_skip_missed_reminders(self):
        self.turn("每天中午十二点提醒我吃饭")
        self.turn("关闭所有主动消息", channel="wechat")
        self.assertFalse(self.state()["preferences"]["custom"])
        self.assertIn("暂停", self.turn("每晚八点提醒我复习")["text"])
        self.assertEqual(len(self.state()["rules"]), 2)
        self.assertFalse(self.tick(NOW.replace(hour=15)))
        self.turn("恢复自定义提醒", now=NOW.replace(hour=16))
        self.assertFalse(self.tick(NOW.replace(hour=16, minute=5)))
        evening = self.tick(NOW.replace(hour=20))
        self.assertEqual(len(evening), 1)
        self.assertIn("复习", evening[0]["text"])
        self.assertIn("吃饭", self.tick((NOW + timedelta(days=1)).replace(hour=12))[-1]["text"])
        self.turn("暂停自定义提醒")
        self.turn("撤回")
        self.assertTrue(self.state()["preferences"]["custom"])

    def test_bad_order_and_missing_class_do_not_promise_a_notification(self):
        before = self.business()
        self.assertEqual(self.turn("把晚报改到凌晨两点")["kind"], "error")
        self.assertIn("没有设提醒", self.turn("明天上课前半小时提醒我拿材料")["text"])
        self.assertEqual(before, self.business())
        self.assertIn("等有课", self.turn("每次上课前15分钟提醒我拿书")["text"])

    def test_ambiguous_unsubscribe_uses_last_displayed_subset(self):
        self.quiet_defaults()
        self.turn("每天八点提醒我喝水")
        self.turn("每晚九点提醒我背单词")
        self.turn("每晚十点提醒我背单词")
        self.assertEqual(len(self.state()["rules"]), 3)
        choice = self.turn("取消背单词的提醒")
        self.assertEqual(choice["kind"], "ask")
        self.assertEqual(len(choice["details"]), 2)
        self.turn("取消第2条提醒", channel="wechat")
        rules = self.state()["rules"]
        self.assertEqual([r["label"] for r in rules], ["每天八点提醒我喝水", "每晚九点提醒我背单词"])
        self.assertIn("九点", self.turn("取消每晚9点背单词的提醒")["text"])
        self.turn("确认")
        self.assertEqual(len(self.state()["rules"]), 1)
        self.assertIn("喝水", self.state()["rules"][0]["label"])

    def test_daily_briefs_show_planned_work_without_offering_to_move_its_deadline(self):
        self.replace([task("p", "报告", days=5), task("a", "阅读"), task("b", "听力")])
        rows = self.tasks()
        for key in ("p", "b"):
            rows[key]["plans"] = [
                dict(id=key, startAt="2026-12-15T12:00:00+08:00", endAt="2026-12-15T13:00:00+08:00")
            ]
        self.replace(list(rows.values()))
        first = self.tick(NOW, opened=True)[0]
        self.assertItems(first, "p", "a", "b")
        self.assertIn("3 项待办，其中 2 项截止", first["text"])
        late = self.tick(NOW.replace(hour=22))[-1]
        self.assertItems(late, "p", "a", "b")
        self.assertIn("另有 1 项", late["text"])
        review = self.turn(late["suggestions"][1], now=NOW.replace(hour=22), channel="wechat")
        self.assertEqual(review["kind"], "ask")
        self.assertItems(review, "a", "b")
        self.turn("确认", now=NOW.replace(hour=22))
        self.assertEqual(self.tasks()["p"], rows["p"])
        for key in ("a", "b"):
            self.assertEqual(self.tasks()[key]["due"]["date"], "2026-12-16")

    def test_open_twice_intermittent_restart_and_deadline(self):
        first = self.tick(NOW, opened=True)
        self.assertEqual(len(first), 1)
        self.assertItems(first[0], "alg", "notes")
        again = self.tick(NOW + timedelta(minutes=2), opened=True)
        self.assertEqual(first, again)
        imminent = self.tick(NOW.replace(hour=15, minute=1))
        self.assertEqual(len(imminent), 2)
        self.assertItems(imminent[-1], "alg")
        self.assertEqual(imminent, self.tick(NOW.replace(hour=15, minute=2)))
        evening = self.tick(NOW.replace(hour=21, minute=31))
        self.assertEqual(len(evening), 3)
        self.assertIn("今天做完", evening[-1]["text"])
        self.assertFalse(self.state("other")["messages"])

    def test_reply_to_imminent_reminder_targets_the_visible_task(self):
        self.turn("看看《实验报告》")
        at = NOW.replace(hour=15, minute=1)
        self.tick(NOW, opened=True)
        msg = self.tick(at)[-1]
        self.assertItems(msg, "alg")
        self.assertIn("开始专注", msg["suggestions"])
        started = self.turn("开始专注", channel="wechat", now=at)
        self.assertItems(started, "alg")
        self.assertEqual(store.workspace(self.db, self.uid, "focus", {})[0]["taskId"], "alg")

    def test_reminder_does_not_confirm_an_old_decision(self):
        self.tick(NOW, opened=True)
        question = self.turn("把过期任务都删掉")
        self.assertEqual(question["kind"], "ask")
        before = self.tasks()
        at = NOW.replace(hour=15, minute=1)
        self.tick(at)
        self.turn("好", channel="wechat", now=at)
        self.assertEqual(self.tasks(), before)
        self.assertFalse(store.workspace(self.db, self.uid, "focus", {})[0])

    def test_reminder_multi_match_requires_choice_and_expired_context_is_inert(self):
        self.replace(fixtures() + [task("other-alg", "随堂练习", "微积分")])
        self.tick(NOW, opened=True)
        at = NOW.replace(hour=15, minute=2)
        self.assertItems(self.tick(at)[-1], "alg", "other-alg")
        choose = self.turn("开始专注", now=at)
        self.assertEqual(choose["kind"], "ask")
        self.assertItems(choose, "alg", "other-alg")
        self.assertFalse(store.workspace(self.db, self.uid, "focus", {})[0])
        self.assertItems(self.turn("微积分", now=at), "other-alg")
        self.turn("结束专注", now=at)
        self.tick(NOW.replace(hour=21, minute=35))
        before = self.business()
        reply = self.turn("删除它", now=NOW.replace(hour=22, minute=15))
        self.assertIn("核对", reply["text"])
        self.assertEqual(self.business(), before)

    def test_ask_to_be_reminded_later_keeps_the_task_not_just_the_clock(self):
        self.tick(NOW, opened=True)
        start = NOW.replace(hour=15, minute=1, second=45)
        alarm = self.tick(start)[-1]
        self.assertIn("10 分钟后再提醒我", alarm["suggestions"])
        before = self.tasks()
        receipt = self.turn("10 分钟后再提醒我", now=start, channel="wechat")
        self.assertItems(receipt, "alg")
        self.assertEqual(receipt["changed"], ["rules"])
        self.assertEqual(receipt["reminderTime"], "15:11")
        self.assertEqual(before, self.tasks())
        self.assertNotIn("changed", self.turn("十分钟后再催我", now=start))
        self.assertEqual(len(self.state()["rules"]), 1)
        self.turn("查看实验报告", now=start)
        self.assertEqual(self.tick(start + timedelta(minutes=10, seconds=-1))[-1]["id"], alarm["id"])
        later = self.tick(start + timedelta(minutes=10))[-1]
        self.assertNotEqual(later["id"], alarm["id"])
        self.assertItems(later, "alg")
        self.assertIn("第六次作业", later["text"])
        self.assertIn("开始专注", later["suggestions"])
        self.assertEqual(self.tick(start + timedelta(minutes=12))[-1]["id"], later["id"])
        self.assertFalse(self.state()["rules"])
        old = next(m for m in self.state()["messages"] if m["id"] == receipt["id"])
        self.assertNotIn("undo", old)
        self.assertItems(self.turn("我做完啦", now=start + timedelta(minutes=12)), "alg")

    def test_snooze_checks_completion_trash_undo_and_missed_window(self):
        self.quiet_defaults()
        for action in ("完成实验报告", "删除实验报告", "撤回"):
            self.replace(fixtures())
            self.turn("查看实验报告")
            self.assertItems(self.turn("再过一刻钟提醒我"), "report")
            self.assertEqual(self.turn(action)["kind"], "done")
            self.assertFalse(self.tick(NOW + timedelta(minutes=16)))
            self.assertFalse(self.state()["rules"])
        self.replace(fixtures())
        receipt = self.turn("如果《实验报告》还没做完，今晚七点提醒我")
        self.assertItems(receipt, "report")
        self.assertFalse(self.tick(NOW.replace(hour=20, minute=1)))
        self.assertFalse(self.state()["rules"])

    def test_nudge_asks_for_target_or_time_and_uses_the_confirmed_period(self):
        self.quiet_defaults()
        self.assertEqual(self.turn("十分钟后再提醒我")["kind"], "ask")
        self.turn("查看第六次作业")
        choice = self.turn("半小时后再叫我")
        self.assertItems(choice, "lin", "alg")
        self.assertEqual(choice["kind"], "ask")
        self.assertFalse(self.state()["rules"])
        self.assertItems(self.turn("线代的", channel="wechat"), "lin")
        self.turn("撤回")
        self.turn("查看读书笔记")
        self.assertIn("过了截止时间", self.turn("下午五点再提醒我")["text"])
        self.turn("取消")
        self.turn("查看实验报告")
        self.assertIn("几点", self.turn("明晚再提醒我")["text"])
        self.assertFalse(self.state()["rules"])
        self.assertIn("2026-12-16 20:00", self.turn("八点", channel="wechat")["text"])
        self.assertIn("20:00", self.state()["rules"][0]["label"])
        self.turn("撤回")
        self.turn("查看实验报告")
        self.assertEqual(self.turn("等会儿再提醒我")["kind"], "ask")
        self.assertIn("11:15", self.turn("一刻钟")["text"])

    def test_spoken_unfinished_task_is_exact_and_does_not_reuse_the_previous_subject(self):
        self.quiet_defaults()
        self.turn("查看读书笔记")
        for text in (
            "如果实验报告还没做完，今晚九点提醒我",
            "如果我还没写完实验报告的话，今晚九点再提醒我",
        ):
            receipt = self.turn(text)
            self.assertItems(receipt, "report")
            self.assertEqual(receipt["reminderTime"], "21:00")
            self.turn("撤回")
        self.assertEqual(self.turn("如果科研报告没写完，今晚九点提醒我")["kind"], "ask")
        self.assertFalse(self.state()["rules"])
        choice = self.turn("要是第六次作业没做完，下午三点提醒我")
        self.assertEqual(choice["kind"], "ask")
        self.assertItems(choice, "alg", "lin")
        self.assertFalse(self.state()["rules"])
        receipt = self.turn("数算的", channel="wechat")
        self.assertItems(receipt, "alg")
        self.assertEqual(receipt["reminderTime"], "15:00")

    def test_nudge_tentative_clock_preserves_the_proposal_until_confirmed(self):
        self.quiet_defaults()
        self.turn("查看实验报告")
        self.turn("明晚再提醒我")
        proposed = self.turn("八点？", channel="wechat")
        self.assertEqual(proposed["kind"], "ask")
        self.assertIn("2026-12-16 20:00", proposed["text"])
        self.assertFalse(self.state()["rules"])
        self.assertEqual(self.turn("确认")["reminderTime"], "20:00")
        self.turn("撤回")
        self.turn("查看实验报告")
        self.assertEqual(self.turn("明天八点再提醒我")["kind"], "ask")
        self.turn("取消")
        self.assertFalse(self.state()["rules"])

    def test_confirm_a_delay_at_the_shown_time_or_ask_again_if_it_has_passed(self):
        self.quiet_defaults()
        start = NOW.replace(hour=15, minute=55)
        for delay in (2, 11):
            self.turn("查看读书笔记", now=start)
            prompt = self.turn("十分钟后再提醒我", now=start)
            self.assertIn("16:05", prompt["text"])
            result = self.turn("确认", channel="wechat", now=start + timedelta(minutes=delay))
            if delay == 2:
                self.assertEqual(result["reminderTime"], "16:05")
                self.turn("撤回", now=start + timedelta(minutes=delay))
            else:
                self.assertEqual(result["kind"], "ask")
                self.assertFalse(self.state()["rules"])

    def test_series_preview_shared_hours_and_first_fire_then_undo_is_scoped(self):
        self.quiet_defaults()
        self.turn("每周三下午两点提醒我看邮件")
        baseline = self.state()["rules"]
        proposed = self.turn("1小时、25小时、73小时后分别提醒我核对微信")
        self.assertEqual(proposed["kind"], "ask")
        self.assertEqual(proposed["details"], ["2026-12-15 12:00", "2026-12-16 12:00", "2026-12-18 12:00"])
        self.assertEqual(self.state()["rules"], baseline)
        done = self.turn("确认", channel="wechat", now=NOW + timedelta(minutes=2))
        self.assertEqual(done["kind"], "done")
        self.assertNotIn("reminderTime", done)
        self.assertEqual(len(self.state()["rules"]), 4)
        self.assertFalse(self.tick(NOW + timedelta(minutes=59, seconds=59)))
        when = NOW + timedelta(hours=1)
        first = self.tick(when + timedelta(minutes=2))[0]
        self.assertIn("第 1/3 次提醒", first["text"])
        self.assertEqual(first["reminderTime"], "12:00")
        self.assertIn("剩余的 2 次", self.turn("撤回", now=when)["text"])
        self.assertEqual(self.state()["rules"], baseline)
        self.assertEqual(len(self.tick(NOW + timedelta(hours=25))), 1)

    def test_series_clocks_dates_and_lengths_are_never_silently_shortened(self):
        self.quiet_defaults()
        for text, times in (
            ("今晚八点和九点分别提醒我取快递", ["12-15 20:00", "12-15 21:00"]),
            ("下午四点、六点半各提醒我去打印", ["12-15 16:00", "12-15 18:30"]),
            ("明早七点和明晚八点提醒我备课", ["12-16 07:00", "12-16 20:00"]),
            ("周一和周四晚上九点提醒我背单词", ["12-17 21:00", "12-21 21:00"]),
            ("10分钟后、半小时后分别提醒我去图书馆", ["12-15 11:10", "12-15 11:30"]),
        ):
            proposed = self.turn(text)
            self.assertEqual(proposed.get("details"), ["2026-" + v for v in times], text)
            self.assertEqual(proposed["kind"], "ask")
            self.turn("取消")
            self.assertFalse(self.state()["rules"])
        for text in (
            "一小时后或者两小时后提醒我写作业",
            "分别在上课前十分钟和二十分钟提醒我",
            "如果《实验报告》没做完，明晚九点和后天晚上八点提醒我",
            "今晚八点提醒我取快递，明早九点提醒我上课",
            "开始专注二十五分钟或五十分钟，结束时提醒我交卷",
            "十分钟和10分钟后提醒我交表",
            "如果下雨，1小时后提醒我带伞",
            "如果下雨，1小时后提醒我去图书馆",
            "今晚八点和明早提醒我收拾行李",
        ):
            self.assertEqual(self.turn(text)["kind"], "ask", text)
            self.assertFalse(self.state()["rules"], text)
        self.assertEqual(self.turn("再过1小时20分钟提醒我去食堂")["reminderTime"], "12:20")
        self.assertEqual(self.turn("半小时后提醒我还有一个小时要交表")["reminderTime"], "11:30")

    def test_delay_keeps_its_condition_and_does_not_use_the_time_in_the_body(self):
        self.quiet_defaults()
        answer = self.turn("如果还有没做完的作业就一小时后提醒我检查清单")
        self.assertEqual(answer["reminderTime"], "12:00")
        self.replace([])
        self.assertFalse(self.tick(NOW + timedelta(hours=1)))
        self.assertEqual(self.turn("如果今天没专注就一小时后提醒我去自习")["reminderTime"], "12:00")
        self.assertIn("自习", self.tick(NOW + timedelta(hours=1))[0]["text"])

    def test_series_passing_the_first_target_or_hitting_quota_aborts_everything(self):
        self.quiet_defaults()
        text = "两分钟和五分钟后提醒我出门"
        self.assertEqual(self.turn(text)["kind"], "ask")
        self.assertEqual(self.turn("确认", now=NOW + timedelta(minutes=3))["kind"], "ask")
        self.assertFalse(self.state()["rules"])
        for i in range(29):
            self.db.execute(
                "INSERT INTO butler_rules VALUES(?,?,?,?,?)",
                (self.uid, str(i), "样例" + str(i), '{"event":"sync_ok"}', "[]"),
            )
        self.db.commit()
        self.assertIn("还可以设 1 条", self.turn(text)["text"])
        self.turn("确认")
        self.assertEqual(len(self.state()["rules"]), 29)

    def test_series_deduplicates_and_final_fire_retires_its_undo(self):
        self.quiet_defaults()
        text = "今晚七点和八点提醒我打印《九点有课》"
        self.turn(text)
        done = self.turn("确认")
        self.assertEqual(done["kind"], "done")
        self.assertIn("相同", self.turn(text)["text"])
        self.assertEqual(len(self.state()["rules"]), 2)
        for hour in (19, 20):
            moment = NOW.replace(hour=hour)
            self.tick(moment)
            self.tick(moment)
        self.assertFalse(self.state()["rules"])
        self.assertIn("暂时没有可撤回", self.turn("撤回", now=moment)["text"])
        self.assertEqual(len(self.tick(moment)), 2)

    def test_nudge_rolls_over_midnight_and_preserves_generic_reminder_content(self):
        self.quiet_defaults()
        start = NOW.replace(hour=23, minute=56, second=7)
        self.turn("查看实验报告", now=start)
        self.assertIn("12-16 00:06", self.turn("过十分钟再提醒我", now=start)["text"])
        self.assertEqual(self.turn("半小时后提醒我明天下午三点有班会", now=start)["kind"], "done")
        self.assertEqual(self.turn("明早八点提醒我晚上七点开会", now=start)["kind"], "done")
        self.assertItems(self.tick(start + timedelta(minutes=10))[-1], "report")
        ordinary = self.tick(start + timedelta(minutes=30))[-1]
        self.assertIn("明天下午三点有班会", ordinary["text"])
        self.assertIn("12月15日", ordinary["text"])
        self.assertNotIn("items", ordinary)
        morning = self.tick((start + timedelta(days=1)).replace(hour=8, minute=0))[-1]
        self.assertIn("晚上七点开会", morning["text"])
        self.assertFalse(self.state()["rules"])

    def test_suppression_and_backlog(self):
        self.turn("关掉所有主动消息")
        self.assertEqual(self.tick(NOW, opened=True), [])
        self.assertEqual(self.tick(NOW.replace(hour=15)), [])
        self.assertEqual(self.tick(NOW.replace(hour=23)), [])
        self.replace(fixtures() + [task("late", "错题订正", days=-5)])
        self.turn("打开主动建议")
        messages = self.tick(NOW + timedelta(days=1))
        self.assertIn("过期", messages[-1]["text"])
        self.assertEqual(messages, self.tick(NOW + timedelta(days=1, minutes=2)))

    def test_watch_course_is_edge_triggered_and_reversible(self):
        self.quiet_defaults()
        self.turn("以后数算有新作业时告诉我", channel="wechat")
        self.assertEqual(self.tick(NOW), [])
        rows = fixtures() + [task("paper", "小组论文", "线代")]
        self.replace(rows)
        self.assertEqual(self.tick(NOW), [])
        self.replace(rows + [task("lab", "程序设计练习", "数算 A")])
        first = self.tick(NOW)
        self.assertEqual(len(first), 1)
        self.assertItems(first[0], "lab")
        self.assertEqual(self.tick(NOW + timedelta(minutes=1)), first)
        self.turn("取消第1条提醒")
        self.assertFalse(self.state()["rules"])
        self.turn("撤回")
        self.assertEqual(len(self.state()["rules"]), 1)
        self.assertEqual(self.tick(NOW + timedelta(minutes=2)), first)

    def test_time_rules_weekdays_relative_intervals_and_expiry(self):
        self.quiet_defaults()
        self.turn("每周一和周三晚上7点提醒我选课")
        self.turn("明天早上七点提醒我带书")
        self.turn("半小时后提醒我离开图书馆")
        self.assertEqual(self.tick(NOW + timedelta(minutes=29)), [])
        self.assertIn("离开图书馆", self.tick(NOW + timedelta(minutes=30))[-1]["text"])
        self.assertEqual(len(self.state()["rules"]), 2)
        self.assertEqual(len(self.tick(NOW.replace(hour=19))), 1)  # Tuesday
        self.assertIn("带书", self.tick(NOW.replace(hour=7) + timedelta(days=1))[-1]["text"])
        self.assertEqual(len(self.state()["rules"]), 1)
        self.assertIn("选课", self.tick(NOW.replace(hour=19) + timedelta(days=1))[-1]["text"])
        self.assertEqual(len(self.tick(NOW.replace(hour=21) + timedelta(days=1))), 3)
        self.turn("每隔2小时提醒我喝水", now=NOW + timedelta(days=2))
        self.assertEqual(len(self.tick(NOW + timedelta(days=2, hours=1))), 3)
        self.assertIn("喝水", self.tick(NOW + timedelta(days=2, hours=2))[-1]["text"])

    def test_relative_reminders_never_fire_before_the_requested_elapsed_time(self):
        self.quiet_defaults()
        start = NOW.replace(hour=23, minute=59, second=58)
        self.turn("一分钟以后提醒我查看日历", now=start)
        self.assertFalse(self.tick(start + timedelta(seconds=59)))
        self.assertIn("查看日历", self.tick(start + timedelta(seconds=60))[0]["text"])
        self.assertFalse(self.state()["rules"])
        self.turn("一刻钟之后提醒我带水", now=NOW)
        self.assertEqual(len(self.tick(NOW + timedelta(minutes=14, seconds=59))), 1)
        self.assertEqual(len(self.tick(NOW + timedelta(minutes=15))), 2)

    def test_condition_and_time_are_both_required(self):
        self.quiet_defaults()
        self.turn("如果明天有课就今晚九点提醒我备好书")
        self.assertFalse(self.tick(NOW.replace(hour=21)))
        self.assertFalse(self.state()["rules"])  # a one-off check is spent even when the condition is false
        self.assertFalse(self.state("other")["messages"])
        self.turn("今晚9点如果还有没做完的作业就提醒我补作业")
        self.assertFalse(self.tick(NOW.replace(hour=20)))
        first = self.tick(NOW.replace(hour=21))
        self.assertEqual(len(first), 1)
        self.assertIn("补作业", first[0]["text"])
        self.assertEqual(first, self.tick(NOW.replace(hour=21, minute=15)))
        self.assertEqual(self.turn("如果天气晴就每天上午9点提醒我出去跑步")["kind"], "ask")
        self.assertFalse(self.state()["rules"])

    def use_timetable(self, *, day=6, parity="all", exam=None):
        tables = json.loads((ROOT / "contracts/timetable/examples.json").read_text())["value"]
        first = tables[0]["meetings"][0]
        first.update(weekday=day, parity=parity, exam=exam)
        tables[0].update(firstMonday="2026-12-07", lastDate="2026-12-27", meetings=[first])
        self.db.execute(
            "INSERT OR REPLACE INTO workspace VALUES(?,?,?,?)",
            (self.uid, "timetable", store.encode(tables), 1),
        )
        self.db.commit()

    def lesson_table(self, *meetings):
        tables = json.loads((ROOT / "contracts/timetable/examples.json").read_text())["value"]
        base = tables[0]["meetings"][0]
        lessons = [
            dict(dict(base, id=f"{i:020x}", weekday=3, title=f"课程{i}"), **fields)
            for i, fields in enumerate(meetings, 1)
        ]
        tables[0].update(firstMonday="2026-12-07", lastDate="2026-12-27", meetings=lessons)
        self.db.execute(
            "INSERT INTO workspace VALUES(?,?,?,1) ON CONFLICT(user_id,name) DO UPDATE SET "
            "value=excluded.value,version=workspace.version+1",
            (self.uid, "timetable", store.encode(tables)),
        )
        self.db.commit()

    def test_recurring_early_alarm_tracks_teaching_days_exclusively_and_can_be_retimed(self):
        self.quiet_defaults()
        self.lesson_table(dict(title="线代"), dict(startTime="09:00", weekday=4, title="数算"))
        self.turn("明天早八是什么课")
        saved = self.turn("每次早八前二十分钟叫我带书。", channel="wechat")
        self.assertEqual(saved["reminderTime"], "07:40")
        self.assertIn("每次有早八", saved["text"])
        original = self.business()
        self.turn("把刚才的提醒改到九点")
        self.assertEqual(self.business(), original)
        self.turn("以后有早8的时候，提前20分钟提醒我带书")
        self.assertEqual(self.business(), original)
        changed = self.turn("改成提前十小时", replyTo=saved["id"])
        self.assertEqual(changed["reminderTime"], "22:00")
        self.assertIn("前一天", changed["text"])
        self.assertEqual(self.turn("撤销上次改提醒时间")["reminderTime"], "07:40")
        self.assertEqual(self.business(), original)
        first = (NOW + timedelta(days=1)).replace(hour=7, minute=40)
        self.assertFalse(self.tick(first - timedelta(seconds=1)))
        note = self.tick(first)
        self.assertEqual(len(note), 1)
        self.assertIn("带书", note[0]["text"])
        self.assertIn("线代", note[0]["details"][0])
        self.assertEqual(len(self.tick(first + timedelta(days=1))), 1)
        self.assertEqual(len(self.tick(first + timedelta(days=7))), 2)
        self.assertEqual(len(self.state()["rules"]), 1)
        self.assertEqual(self.business()[1:], original[1:])

    def test_early_rule_needs_explicit_repetition_and_obeys_corrections(self):
        self.quiet_defaults()
        self.lesson_table(dict())
        before = self.business()
        for phrase in (
            "早八前一刻钟叫我带卡",
            "我不打算每次早八前二十分钟叫我带书",
            "每次早八前半小时别叫我",
            "我没让你每次早八前半小时提醒我",
            "不要每次早八前半小时提醒我",
            "每次早八前半小时提醒我，除非我已经到教室了",
            "每次早八前两天提醒我",
            "每次早八前零分钟叫我",
        ):
            with self.subTest(phrase=phrase):
                self.turn(phrase)
                self.turn("确认")
                self.assertEqual(self.business(), before)
        self.turn("每次有早八都提前半小时叫我起床？")
        self.assertEqual(self.business(), before)
        self.assertEqual(self.turn("确认", channel="wechat")["reminderTime"], "07:30")
        self.lesson_table(dict(startTime="09:00"))
        first = (NOW + timedelta(days=1)).replace(hour=7, minute=30)
        self.assertFalse(self.tick(first))
        self.lesson_table(dict())
        self.assertFalse(self.tick(first + timedelta(seconds=30)))
        self.assertFalse(self.tick(first + timedelta(days=7, minutes=30)))
        self.assertEqual(len(self.state()["rules"]), 1)

    def test_evening_before_early_sessions_targets_only_the_next_day(self):
        self.quiet_defaults()
        self.lesson_table(dict())
        saved = self.turn("每逢早八提前十小时提醒我查班车")
        self.assertEqual(saved["reminderTime"], "22:00")
        self.assertIn("前一天", saved["text"])
        moment = NOW.replace(hour=22)
        self.assertFalse(self.tick(moment - timedelta(seconds=1)))
        first = self.tick(moment)
        self.assertIn("明天有早八，查班车", first[0]["text"])
        self.assertIn("12-16　08:00", first[0]["details"][0])
        self.assertEqual(first[0]["links"][0]["date"], "2026-12-16")
        self.assertEqual(len(self.tick(moment + timedelta(days=1))), 1)

    def test_early_date_question_keeps_the_lead_and_note_through_weixin(self):
        self.quiet_defaults()
        self.lesson_table(dict(title="线代"))
        ask = self.turn("早八前二十分钟叫我带书")
        self.assertIn("哪天", ask["text"])
        self.assertIn("每次早八", ask["suggestions"])
        self.assertEqual(self.turn("确认", channel="wechat")["kind"], "ask")
        self.assertFalse(self.state()["rules"])
        self.assertIn("没查到", self.turn("后天")["text"])
        self.assertFalse(self.state()["rules"])
        saved = self.turn("不是每次，就明天", channel="wechat")
        self.assertEqual(saved["reminderTime"], "07:40")
        self.assertIn("带书", saved["reminderLabel"])
        self.assertIn("2026-12-16", saved["reminderLabel"])
        first = (NOW + timedelta(days=1)).replace(hour=7, minute=40)
        self.assertIn("带书", self.tick(first)[-1]["text"])
        self.assertFalse(self.state()["rules"])
        self.assertEqual(len(self.tick(first + timedelta(days=7))), 1)

    def test_early_date_can_be_revised_or_cancelled_but_never_inferred_from_a_new_question(self):
        self.quiet_defaults()
        self.lesson_table(dict())
        for follow in ("取消", "不用了", "明天有早八吗", "先别设", "我先不改", "查看提醒规则"):
            with self.subTest(follow=follow):
                self.turn("早八前20分钟提醒我带书")
                self.turn(follow, channel="wechat")
                self.turn("明天")
                self.turn("确认")
                self.assertFalse(self.state()["rules"])
        self.turn("后天早八前半小时提醒我带卡？")
        check = self.turn("那换成下周三")
        self.assertEqual(check["kind"], "ask", check)
        self.assertIn("带卡", check["text"])
        self.assertIn("2026-12-23 07:30", check["text"])
        self.assertFalse(self.state()["rules"])
        self.assertEqual(self.turn("确认")["reminderTime"], "07:30")
        self.turn("撤回")
        self.turn("早八前十五分钟喊我拿电脑", channel="wechat")
        check = self.turn("每次早八？")
        self.assertEqual(check["kind"], "ask")
        self.assertFalse(self.state()["rules"])
        saved = self.turn("确认", channel="wechat")
        self.assertIn("每次有早八", saved["text"])
        self.assertEqual(saved["reminderTime"], "07:45")
        self.assertIn("拿电脑", saved["reminderLabel"])

    def test_early_day_is_freshly_resolved_but_the_question_expires(self):
        self.quiet_defaults()
        with patch("time.time", return_value=NOW.timestamp()):
            self.turn("早八前半小时提醒我拿卡")
        self.lesson_table(dict(title="新课程"))
        with patch("time.time", return_value=NOW.timestamp() + 610):
            self.assertIn("过期", self.turn("明天", channel="wechat")["text"])
        self.assertFalse(self.state()["rules"])
        self.turn("早八前半小时提醒我拿卡")
        self.lesson_table(dict(title="新课程", startTime="09:00"))
        self.assertIn("没查到", self.turn("明天")["text"])
        self.assertFalse(self.state()["rules"])
        self.lesson_table(dict(title="新课程"))
        saved = self.turn("12 月 23 日")
        self.assertIn("新课程", saved["text"])
        self.assertIn("2026-12-23 07:30", saved["text"])

    def test_early_follow_up_across_channels_is_one_specific_lesson(self):
        self.quiet_defaults()
        self.lesson_table(dict(title="线代"), dict(startTime="09:00", title="数算"))
        self.turn("以后就叫我小雨")
        prefs = self.state()["preferences"]
        push = push_schedule.read(self.db, self.uid)
        self.assertEqual(self.turn("明天早八是什么课")["lessonTime"]["at"], "08:00")
        saved = self.turn("早八前二十分钟叫我带书。", channel="wechat")
        self.assertEqual(saved["reminderTime"], "07:40")
        self.assertIn("带书", saved["reminderLabel"])
        self.turn("明天有哪些课", channel="wechat")
        self.assertEqual(self.turn("早8课前一刻钟提醒我拿卡")["reminderTime"], "07:45")
        self.assertEqual(len(self.state()["rules"]), 2)
        self.assertEqual(self.state()["preferences"], prefs)
        self.assertEqual(push_schedule.read(self.db, self.uid), push)
        moment = (NOW + timedelta(days=1)).replace(hour=7, minute=40)
        self.assertFalse(self.tick(moment - timedelta(seconds=1)))
        self.assertIn("带书", self.tick(moment)[0]["text"])
        self.assertIn("拿卡", self.tick(moment + timedelta(minutes=5))[-1]["text"])
        self.assertFalse(self.state()["rules"])
        self.assertEqual(len(self.tick(moment + timedelta(days=7))), 2)

    def test_early_follow_up_uses_only_the_displayed_date_and_matching_choices(self):
        self.quiet_defaults()
        self.lesson_table(dict(title="线代"), dict(startTime="09:00", title="数算"))
        lead = "早八前二十分钟叫我带书。"
        self.assertIn("哪天", self.turn(lead)["text"])
        self.turn("明天最后一节课是什么")
        self.assertIn("没有早八", self.turn(lead)["text"])
        self.turn("明天早八是什么课")
        self.assertEqual(self.turn(lead, now=NOW + timedelta(seconds=601))["kind"], "ask")
        self.turn("明天早八是什么课")
        self.lesson_table(dict(location="西楼"))
        self.assertIn("变化", self.turn(lead)["text"])
        self.turn("明天早八是什么课")
        self.assertEqual(self.turn("早八前二十分钟叫我带书？")["kind"], "ask")
        self.turn("取消")
        self.turn("明天早八是什么课")
        self.turn("你能做什么")
        self.assertEqual(self.turn(lead)["kind"], "ask")
        self.turn("取消")
        self.turn("明天早八是什么课")
        self.turn("不要早八前二十分钟叫我带书")
        self.turn("确认")
        self.assertFalse(self.state()["rules"])
        self.lesson_table(dict(title="线代"), dict(startTime="09:00", title="数算"))
        self.turn("未来14天有哪些课")
        pick = self.turn(lead)
        self.assertEqual(len(pick["details"]), 2)
        self.assertTrue(all("线代" in row and "数算" not in row for row in pick["details"]))
        saved = self.turn("第二节", channel="wechat")
        self.assertEqual(saved["reminderTime"], "07:40")
        self.assertIn("2026-12-23", saved["text"])
        self.assertEqual(len(self.state()["rules"]), 1)

    def test_time_undo_with_two_simultaneous_reminders_keeps_the_other_rule(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        self.turn("明天早八前20分钟提醒我带卡")
        self.turn("明天早八是什么课")
        self.turn("早八前二十分钟叫我带书。", channel="wechat")
        before = self.business()
        moved = self.turn("把刚才的提醒改到七点十分")
        self.assertEqual(moved["reminderTime"], "07:10")
        self.assertIn("带书", moved["reminderLabel"])
        restored = self.turn("撤回刚才那次改时间。", channel="wechat")
        self.assertEqual(restored["reminderTime"], "07:40")
        self.assertEqual(restored["gesture"], "undo")
        self.assertEqual(self.business(), before)
        self.assertEqual(self.turn("撤销上次改提醒时间")["kind"], "ask")
        self.assertEqual(self.business(), before)
        self.turn("每天九点提醒我喝水")
        before = self.business()
        changed = self.turn("把刚才的提醒改到十点")
        self.assertEqual(changed["reminderTime"], "10:00")
        self.turn("撤销上次改提醒时间", replyTo=changed["id"])
        self.assertEqual(self.business(), before)

    def test_lesson_alarms_do_not_set_or_forget_my_name(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        self.turn("以后就叫我小青")
        self.assertEqual(self.state()["preferences"]["address"], "小青")
        before = self.business()
        self.turn("明天第一节课在哪上")
        answer = self.turn("那你记得课前20分钟叫我一下", channel="wechat")
        self.assertEqual(answer["kind"], "ask")
        self.assertIn("07:40", answer["text"])
        self.assertEqual(before, self.business())
        self.assertEqual(self.turn("确认")["reminderTime"], "07:40")
        self.assertEqual(self.state()["preferences"]["address"], "小青")
        before = self.business()
        for word in (
            "每天七点别叫我",
            "上课前20分钟别叫我",
            "明天别叫我出门",
            "不要每次上课前叫我",
            "我不想每天课前10分钟叫我",
            "你忘了叫我了",
            "叫我一下",
            "以后叫我喝水",
            "以前叫我什么",
            "明天上课前20分钟不要叫我带书",
            "以后不要叫我别的名字",
            "这节课前20分钟叫我，其他作业也改到明天",
        ):
            with self.subTest(word=word):
                self.turn(word)
                self.assertEqual(before, self.business())
        self.turn("以后别叫我小青")
        self.assertEqual(self.state()["preferences"]["address"], "")
        self.assertEqual(len(self.state()["rules"]), 1)

    def test_weixin_wording_keeps_the_selected_lesson_and_separate_recurrence(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        direct = self.turn("明天早八前20分钟给我发微信提醒我拿书")
        self.assertEqual(direct["reminderTime"], "07:40")
        self.assertIn("先在网页提醒", direct["text"])
        self.assertEqual(direct["links"][0]["target"], "wechat")
        self.assertEqual(self.turn("明天第一节课在哪上")["lessonTime"]["at"], "08:00")
        question = self.turn("上课前半小时给我发微信")
        self.assertEqual(question["kind"], "ask")
        self.assertIn("只给", question["text"])
        self.assertIn("07:30", question["text"])
        self.assertEqual(len(self.state()["rules"]), 1)
        self.assertEqual(self.turn("确认", channel="wechat")["reminderTime"], "07:30")
        recurring = self.turn("每节课前15分钟发微信给我")
        self.assertIn("每次", recurring["text"])
        self.assertEqual(len(self.state()["rules"]), 3)
        when = (NOW + timedelta(days=1)).replace(hour=7, minute=30)
        self.assertFalse(self.tick(when - timedelta(seconds=1)))
        self.assertEqual(len(self.tick(when)), 1)
        self.assertEqual(len(self.state()["rules"]), 2)
        self.assertIn("拿书", self.tick(when + timedelta(minutes=10))[-1]["text"])
        self.assertEqual(len(self.state()["rules"]), 1)
        self.assertEqual(len(self.tick(when + timedelta(minutes=15))), 3)
        self.assertEqual(len(self.state()["rules"]), 1)

    def test_empty_wake_calls_do_not_repeat_a_filler_or_change_an_address(self):
        self.quiet_defaults()
        self.turn("以后叫我小雨")
        self.assertEqual(self.turn("十分钟后叫我一下")["reminderTime"], "11:10")
        self.assertEqual(self.turn("每过两个小时叫我一声", channel="wechat")["kind"], "done")
        self.assertEqual(self.turn("半小时后给我发微信提醒我拿水杯")["kind"], "done")
        self.assertEqual(self.state()["preferences"]["address"], "小雨")
        self.assertFalse(self.tick(NOW + timedelta(minutes=9)))
        for minutes, message in ((10, "到时间了。"), (30, "到时间了，拿水杯。"), (120, "到时间了。")):
            with self.subTest(minutes=minutes):
                alert = self.tick(NOW + timedelta(minutes=minutes))[-1]
                self.assertTrue(alert["text"].endswith(message), alert)
        self.assertEqual(len(self.state()["rules"]), 1)

    def test_retime_one_class_from_weixin_and_undo_the_change_without_losing_the_note(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        original = self.turn("明天早八前20分钟给我发微信提醒我拿书")
        self.assertEqual(original["reminderTime"], "07:40")
        self.assertTrue(original["reminderLabel"].startswith("2026-12-16 07:40 · 拿书"))
        before = self.business()
        prompt = self.turn("改成提前半小时", channel="wechat")
        self.assertEqual(prompt["kind"], "ask")
        self.assertIn("07:30", prompt["text"])
        self.assertEqual(self.business(), before)
        saved = self.turn("确认")
        self.assertEqual(saved["reminderTime"], "07:30")
        self.assertTrue(saved["reminderLabel"].startswith("2026-12-16 07:30 · 拿书"))
        self.assertIn("07:40", saved["text"])
        after = self.state()["rules"]
        self.assertEqual(len(after), 1)
        self.assertIn("拿书", after[0]["label"])
        self.assertNotEqual(after, before[2])
        self.assertEqual(self.turn("撤回", channel="wechat")["reminderTime"], "07:40")
        self.assertEqual(self.business(), before)
        when = (NOW + timedelta(days=1)).replace(hour=7, minute=40)
        self.assertFalse(self.tick(when - timedelta(seconds=1)))
        self.assertIn("拿书", self.tick(when)[0]["text"])
        self.assertEqual(len(self.tick(when + timedelta(days=7))), 1)

    def test_lesson_cancellation_resolves_the_date_offset_not_digits_from_the_date(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        self.turn("明天早八前20分钟给我发微信")
        self.turn("明天早八前10分钟提醒我拿书")
        self.turn("每天晚上八点提醒我背单词")
        before = self.state()["rules"]
        ask = self.turn("明天早八前20分钟别给我发微信", channel="wechat")
        self.assertEqual(ask["kind"], "ask")
        self.assertIn("07:40", ask["text"])
        self.assertEqual(self.state()["rules"], before)
        self.turn("确认")
        self.assertEqual(self.state()["rules"], before[1:])
        self.assertIn("07:50", self.turn("取消拿书的提醒")["text"])
        self.turn("取消")
        self.assertEqual(self.state()["rules"], before[1:])
        self.assertIn("八点", self.turn("取消每天20:00背单词的提醒")["text"])
        self.turn("确认")
        self.assertEqual(self.state()["rules"], before[1:2])

    def test_only_the_last_single_receipt_or_displayed_rule_can_be_changed(self):
        self.quiet_defaults()
        self.turn("明天下午三点提醒我带卡")
        self.turn("明天下午四点提醒我带卡")
        saved = self.state()["rules"]
        self.assertIn("相同提醒", self.turn("把刚才的提醒改到15:00")["text"])
        self.assertEqual(saved, self.state()["rules"])
        self.turn("取消刚刚的提醒")
        self.assertEqual(saved, self.state()["rules"])
        self.turn("取消带卡的提醒")
        out = self.turn("把第2条提醒改到下午五点", channel="wechat")
        self.assertEqual(out["reminderTime"], "17:00")
        self.assertEqual(len(self.state()["rules"]), 2)
        self.assertEqual(self.turn("取消刚才的提醒")["kind"], "done")
        self.assertEqual(self.state()["rules"], saved[:1])
        self.turn("撤回")
        self.assertEqual(self.turn("撤回")["reminderTime"], "16:00")
        self.assertEqual(self.state()["rules"], saved)
        self.assertFalse(self.state("other")["messages"])

    def test_class_retiming_rechecks_the_timetable_before_saving_or_restoring(self):
        self.quiet_defaults()
        self.lesson_table(dict())
        self.turn("明天早八前20分钟提醒我")
        before = self.state()["rules"]
        self.assertEqual(self.turn("改到七点半叫我")["kind"], "ask")
        self.lesson_table(dict(startTime="08:20"))
        self.assertIn("课表", self.turn("确认", channel="wechat")["text"])
        self.assertEqual(self.state()["rules"], before)
        self.turn("查看提醒规则")
        self.assertIn("课表", self.turn("把第一条提醒改到七点半")["text"])
        self.assertEqual(self.state()["rules"], before)
        self.lesson_table(dict())
        self.turn("查看提醒规则")
        self.assertEqual(self.turn("把第一条提醒改成提前十五分钟")["reminderTime"], "07:45")
        newer = self.state()["rules"]
        self.lesson_table(dict(title="另一门课"))
        self.assertEqual(self.turn("撤回")["kind"], "error")
        self.assertEqual(self.state()["rules"], newer)
        self.assertFalse(self.tick((NOW + timedelta(days=1)).replace(hour=7, minute=46)))

    def test_an_unconfirmed_lesson_clock_can_be_corrected_without_creating_both(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        self.turn("明天早八在哪上")
        self.assertIn("07:40", self.turn("提前20分钟提醒我带书")["text"])
        question = self.turn("改成提前半小时", channel="wechat")
        self.assertEqual(question["kind"], "ask")
        self.assertIn("07:30", question["text"])
        self.assertIn("带书", question["text"])
        self.assertFalse(self.state()["rules"])
        self.assertIn("07:20", self.turn("七点二十分？")["text"])
        self.assertFalse(self.state()["rules"])
        self.assertEqual(self.turn("确认", channel="wechat")["reminderTime"], "07:20")
        self.assertEqual(len(self.state()["rules"]), 1)
        previous = self.business()
        self.assertEqual(self.turn("改到七点")["kind"], "ask")
        self.assertIn("07:15", self.turn("改成提前45分钟")["text"])
        self.assertEqual(self.business(), previous)
        self.assertEqual(self.turn("确认")["reminderTime"], "07:15")
        self.turn("撤回")
        self.assertEqual(self.business(), previous)
        when = (NOW + timedelta(days=1)).replace(hour=7, minute=20)
        self.assertFalse(self.tick(when - timedelta(seconds=1)))
        self.assertIn("带书", self.tick(when)[0]["text"])
        self.assertEqual(len(self.tick(when + timedelta(minutes=20))), 1)

    def test_invalid_or_expired_proposal_corrections_cannot_be_confirmed(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        before = self.business()
        for word in ("改到八点半", "改成提前两天", "改成提前0分钟", "先不要改成提前半小时"):
            self.turn("明天早八在哪上")
            self.assertIn("07:40", self.turn("提前20分钟叫我")["text"])
            self.turn(word, channel="wechat")
            self.turn("确认")
            self.assertEqual(self.business(), before, word)
        self.focus_at("明天早八在哪上")
        self.focus_at("提前20分钟叫我")
        self.assertIn("过期", self.focus_at("改到七点半", 601)["text"])
        self.assertEqual(self.business(), before)

    def test_earlier_time_expiring_does_not_erase_the_replacement_during_undo(self):
        self.quiet_defaults()
        self.turn("十分钟后叫我一下")
        self.assertEqual(self.turn("还是改成十五分钟后吧")["kind"], "ask")
        self.assertEqual(self.turn("确认")["reminderTime"], "11:15")
        after = self.state()["rules"]
        self.assertFalse(self.tick(NOW + timedelta(minutes=10)))
        late = self.turn("撤回", now=NOW + timedelta(minutes=11))
        self.assertEqual(late["kind"], "error")
        self.assertIn("过去", late["text"])
        self.assertEqual(self.state()["rules"], after)
        self.assertEqual(len(self.tick(NOW + timedelta(minutes=15))), 1)
        self.assertFalse(self.state()["rules"])

    def test_retime_keeps_weekdays_and_does_not_infer_hour_digits_from_the_day(self):
        self.quiet_defaults()
        self.assertEqual(self.turn("每周一七点提醒我背单词")["reminderTime"], "07:00")
        changed = self.turn("把刚刚的提醒改成七点半")
        self.assertEqual(changed["reminderTime"], "07:30")
        self.assertEqual(changed["reminderLabel"], "周一 07:30 · 背单词")
        self.assertEqual(self.turn("周五七点提醒我带卡")["reminderTime"], "07:00")
        self.assertEqual(self.turn("每周三和周四七点半提醒我跑步")["reminderTime"], "07:30")
        self.assertEqual(self.turn("每周一三五晚上八点提醒我运动")["reminderTime"], "20:00")
        wed = (NOW + timedelta(days=1)).replace(hour=7, minute=30)
        self.assertFalse(self.tick(wed - timedelta(seconds=1)))
        self.assertIn("跑步", self.tick(wed)[-1]["text"])
        self.assertIn("运动", self.tick(wed.replace(hour=20, minute=0))[-1]["text"])
        self.assertIn("带卡", self.tick((wed + timedelta(days=2)).replace(minute=0))[-1]["text"])
        monday = wed + timedelta(days=5)
        self.assertNotIn("背单词", self.tick(monday - timedelta(seconds=1))[-1]["text"])
        self.assertIn("背单词", self.tick(monday)[-1]["text"])

    def test_retime_blocks_stale_ambiguous_negative_and_non_matching_requests(self):
        self.quiet_defaults()
        self.turn("每天七点叫我")
        self.assertEqual(self.turn("把刚才的提醒改到每天七点半")["reminderTime"], "07:30")
        before = self.business()
        self.turn("取消刚才的课前提醒")
        self.turn("确认", channel="wechat")
        self.assertEqual(self.business(), before)
        for word in (
            "把第1条提醒改到周末七点",
            "不要把第1条提醒改到六点",
            "如果把第一条提醒改到六点",
            "把第1条提醒改到七点还是八点",
        ):
            with self.subTest(word=word):
                self.turn("查看提醒规则")
                self.turn(word)
                self.turn("确认", channel="wechat")
                self.assertEqual(self.business(), before)
        with patch.object(time, "time", return_value=NOW.timestamp()):
            self.turn("明天上午九点提醒我发邮件")
        before = self.business()
        with patch.object(time, "time", return_value=NOW.timestamp() + 601):
            self.turn("把刚才的提醒改成八点")
            self.turn("确认")
            self.assertEqual(self.business(), before)

    def test_negative_or_recounted_alert_cannot_be_armed_by_a_clock(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        before = self.business()
        for word in (
            "每天七点不是让你叫我",
            "暂不每天七点提醒我",
            "上课前20分钟先不要通知我",
            "我没说过要明天八点提醒我拿书",
            "不可以每周日晚上十点喊我带书",
            "你之前每天七点提醒我拿书",
            "比如明天早八前半小时提醒我拿书",
            "不是让你明天上课前半小时给我发微信",
            "先不每过两小时提醒我喝水",
            "十分钟后别叫我一下",
            "我没让你下节课前15分钟发微信给我",
        ):
            with self.subTest(word=word):
                self.turn(word)
                self.turn("确认", channel="wechat")
                self.assertEqual(before, self.business())

    def test_when_classes_overlap_day_end_uses_the_last_actual_finish(self):
        self.quiet_defaults()
        self.lesson_table(
            dict(title="大实验", startTime="08:00", endTime="12:00", location="南楼"),
            dict(title="小讨论", startTime="10:00", endTime="10:50", location="北楼"),
        )
        start = self.turn("明天几点上课")
        self.assertEqual(start["lessonTime"], dict(edge="start", at="08:00"))
        last = self.turn("明天最后一节课几点下课")
        self.assertEqual(last["lessonTime"], dict(edge="end", at="10:50"))
        finish = self.turn("明天几点下课")
        self.assertEqual(finish["lessonTime"], dict(edge="end", at="12:00"))
        self.assertIn("大实验", finish["text"])
        self.assertNotIn("08:00", finish["text"])
        self.assertEqual(self.turn("下周三呢", channel="wechat")["lessonTime"], finish["lessonTime"])
        self.assertIn("南楼", self.turn("在几教")["text"])
        self.assertFalse(self.state()["rules"])

    def test_single_turn_timetable_alarm_only_selects_one_of_the_upcoming_classes(self):
        self.quiet_defaults()
        self.lesson_table(
            dict(title="国史", startTime="08:00", endTime="09:50"),
            dict(title="法语", startTime="10:10", endTime="11:50"),
        )
        before = self.business()
        choice = self.turn("明天上课前十分钟叫我带笔记")
        self.assertEqual(choice["kind"], "ask")
        self.assertEqual(len(choice["details"]), 2)
        self.assertEqual(before, self.business())
        saved = self.turn("第二节", channel="wechat")
        self.assertEqual(saved["reminderTime"], "10:00")
        self.assertIn("法语", saved["text"])
        self.assertEqual(len(self.state()["rules"]), 1)
        self.turn("撤回")
        self.assertEqual(before, self.business())
        self.assertEqual(self.turn("明天早上第一节课前半小时叫我出门")["reminderTime"], "07:30")
        self.assertEqual(self.turn("明天早八前20分钟提醒我拿书")["reminderTime"], "07:40")
        self.assertEqual(self.turn("下一节课前15分钟提醒我")["reminderTime"], "07:45")
        for t in (
            "后天第一节课前二十分钟叫我",
            "明天上课前20分钟如果下雨提醒我带伞",
            "明天第一节课前二十分钟叫我好吗？",
            "明晚课前二十分钟叫我",
        ):
            self.assertEqual(self.turn(t)["kind"], "ask")
        self.assertEqual(len(self.state()["rules"]), 3)

    def test_missing_day_needs_consent_to_repeat_while_a_note_can_say_do_not(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        one = self.turn("别忘了上课前二十分钟叫我带书")
        self.assertEqual(one["kind"], "ask")
        self.assertIn("每次", one["text"])
        self.assertFalse(self.state()["rules"])
        self.turn("确认", channel="wechat")
        self.assertEqual(len(self.state()["rules"]), 1)
        self.turn("每晚十点提醒我不要再刷手机")
        self.assertEqual(len(self.state()["rules"]), 2)
        self.assertIn("不要再刷手机", self.tick(NOW.replace(hour=22))[-1]["text"])
        alert = self.tick((NOW + timedelta(days=1)).replace(hour=7, minute=40))[-1]["text"]
        self.assertIn("带书", alert)
        self.assertIn("示例楼101", alert)
        self.assertNotIn("别忘了", alert)

    def test_early_course_cross_channel_never_changes_homework_leads(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        before = self.business()
        self.assertIn("示例楼101", self.turn("明天早八吗")["text"])
        check = self.turn("提前二十分钟提醒我", channel="wechat")
        self.assertEqual(check["kind"], "ask")
        self.assertIn("2026-12-16 07:40", check["text"])
        self.assertEqual(self.business(), before)
        saved = self.turn("确认")
        self.assertEqual(saved["reminderTime"], "07:40")
        self.assertEqual(len(self.state()["rules"]), 1)
        when = (NOW + timedelta(days=1)).replace(hour=7, minute=40)
        self.assertFalse(self.tick(when - timedelta(seconds=1)))
        alert = self.tick(when)[0]
        self.assertEqual(alert["reminderTime"], "07:40")
        self.assertIn("示例楼101", alert["details"][0])
        self.assertEqual(alert["links"][0]["date"], "2026-12-16")
        self.assertEqual(len(self.tick(when + timedelta(days=7))), 1)
        self.assertEqual(self.business(), before)
        self.assertFalse(self.state("other")["messages"])

    def test_room_question_and_follow_up_use_only_the_visible_meeting(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        for q in ("我明天有什么课，在哪上？", "明天上什么课，教室在哪儿", "我明天有几节课，各在哪个教室？"):
            answer = self.turn(q)
            self.assertIn("示例楼101", answer["details"][0])
            self.assertEqual(answer["lessonTime"], dict(at="08:00", edge="start"))
        ask = self.turn("提前十分钟喊我", channel="wechat")
        self.assertEqual(ask["kind"], "ask")
        self.assertIn("07:50", ask["text"])
        self.assertFalse(self.state()["rules"])
        self.assertEqual(self.turn("确认")["reminderTime"], "07:50")
        prior = self.business()
        proposal = self.turn("明天不上课，先取消这个", channel="wechat")
        self.assertEqual(proposal["kind"], "ask")
        self.assertIn("课表不变", proposal["text"])
        self.assertEqual(prior, self.business())
        self.turn("确认")
        self.assertEqual(self.state()["rules"], [])
        self.assertEqual(self.business()[0], prior[0])
        self.turn("撤回")
        self.assertEqual(self.business(), prior)
        self.turn("明天下午两点提醒我拿快递")
        two = self.business()
        self.turn("明天不上课，先取消这个")
        self.turn("确认")
        self.assertEqual(two, self.business())

    def test_preceding_evening_uses_the_next_day_and_does_not_repeat_after_a_timetable_change(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        saved = self.turn("以后只要明天有早八，头天晚上十点提醒我收拾书包")
        self.assertEqual(saved["kind"], "done")
        self.assertIn("前一天 22:00", saved["text"])
        self.assertFalse(self.tick(NOW.replace(hour=21, minute=59)))
        first = self.tick(NOW.replace(hour=22))
        self.assertEqual(len(first), 1)
        self.assertIn("明天有早八，收拾书包", first[0]["text"])
        self.assertEqual(self.tick(NOW.replace(hour=22) + timedelta(days=1)), first)
        self.lesson_table(dict(startTime="09:00"))
        self.assertEqual(self.tick(NOW.replace(hour=22) + timedelta(days=7)), first)
        before = self.business()
        for question in (
            "每次早八，前一天七点喊我",
            "以后明天有早八，前一天早上六点叫我",
            "每次早八，前一晚十点不要提醒我",
        ):
            self.turn(question)
            self.assertEqual(before, self.business())
        self.turn("每次早八，前一晚十点提醒我带卡")
        self.assertEqual(len(self.state()["rules"]), 2)

    def test_lesson_first_last_and_next_use_actual_times_and_keep_ties(self):
        self.quiet_defaults()
        self.lesson_table(
            dict(title="晚课", startTime="18:00", endTime="19:30"),
            dict(title="晨读", startTime="08:30", endTime="09:00", location="北厅"),
            dict(title="导论", startTime="10:00", endTime="11:30", location=""),
            dict(title="讨论", startTime="18:00", endTime="20:00"),
        )
        before = self.business()
        self.assertIn("没查到", self.turn("我明天有早八吗")["text"])
        first = self.turn("明天第一节课在哪上")
        self.assertEqual(first["gesture"], "point")
        self.assertIn("北厅", first["text"])
        self.assertIn("晨读", first["text"])
        self.assertEqual(first["lessonTime"], dict(edge="start", at="08:30"))
        ends = self.turn("它几点结束", channel="wechat")
        self.assertIn("09:00", ends["text"])
        self.assertEqual(ends["lessonTime"], dict(edge="end", at="09:00"))
        last = self.turn("最后一节课呢")
        self.assertNotIn("lessonTime", last)
        tied = last["details"]
        self.assertEqual(len(tied), 2)
        self.assertTrue(all("18:00" in row for row in tied))
        self.assertIn("北厅", self.turn("我下节课在哪儿上")["text"])
        tomorrow = NOW + timedelta(days=1)
        current = self.turn("我现在上什么课", now=tomorrow)
        self.assertIn("导论", current["text"])
        self.assertIn("没有教室", current["text"])
        self.assertEqual(len(self.turn("下堂课几点开始", now=tomorrow)["details"]), 2)
        self.assertIn("没查到", self.turn("现在有课吗", now=tomorrow.replace(minute=30))["text"])
        self.assertEqual(before, self.business())

    def test_reading_a_lesson_does_not_swallow_tasks_navigation_or_recurring_settings(self):
        self.quiet_defaults()
        self.assertIn("课表", self.turn("明天有早八吗")["text"])
        self.assertEqual(self.turn("课表在哪里导入")["kind"], "guide")
        self.assertEqual(self.turn("新建任务《早八做展示》明晚八点交")["kind"], "done")
        self.assertIn("早八做展示", self.turn("查看《早八做展示》")["items"][0]["title"])
        self.use_timetable(day=3)
        self.turn("明天第一节课在哪")
        self.assertEqual(self.turn("每次课前半小时提醒我")["kind"], "done")
        self.assertEqual(self.turn("以后所有作业提前两小时提醒我")["kind"], "done")
        self.assertEqual(push_schedule.read(self.db, self.uid)["timedMinutes"], [120])
        self.assertIn("示例", self.tick((NOW + timedelta(days=1)).replace(hour=7, minute=35))[0]["text"])
        self.assertEqual(len(self.state()["rules"]), 1)

    def test_cross_day_lesson_alarm_is_not_tomorrow_by_default_and_can_be_undone(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        self.turn("下周三有早八吗")
        ask = self.turn("那七点提醒我起床", channel="wechat")
        self.assertIn("2026-12-23 07:00", ask["text"])
        self.assertFalse(self.state()["rules"])
        self.turn("确认")
        self.assertEqual(len(self.state()["rules"]), 1)
        self.turn("撤回", channel="wechat")
        self.assertFalse(self.state()["rules"])
        self.turn("明天第一节课在哪上")
        direct = self.turn("这节课提前十小时提醒我装教材", channel="wechat")
        self.assertEqual(direct["reminderTime"], "22:00")
        alert = self.tick(NOW.replace(hour=22))[0]
        self.assertIn("明天 08:00", alert["text"])
        self.assertEqual(alert["text"].count("装教材"), 1)

    def test_several_lessons_ask_about_only_shown_rows_and_allow_cancel(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        self.turn("未来14天有早八吗")
        question = self.turn("上课前十分钟提醒我")
        self.assertEqual(question["kind"], "ask")
        self.assertEqual(len(question["details"]), 2)
        self.assertEqual(self.turn("确认")["kind"], "ask")
        self.assertEqual(self.turn("第三节")["kind"], "ask")
        self.assertEqual(self.turn("第二节？", channel="wechat")["kind"], "ask")
        self.assertFalse(self.state()["rules"])
        self.turn("取消")
        self.assertFalse(self.state()["rules"])
        self.turn("这周有哪些课")
        self.turn("未来14天有早八吗")
        self.turn("提前十分钟提醒我", channel="wechat")
        selected = self.turn("第二节")
        self.assertEqual(selected["reminderTime"], "07:50")
        self.assertIn("2026-12-23", selected["text"])
        self.assertFalse(self.tick(NOW + timedelta(days=1)))
        self.assertEqual(len(self.tick((NOW + timedelta(days=8)).replace(hour=7, minute=50))), 1)

    def test_missing_stale_ambiguous_or_rescheduled_lessons_do_not_set_a_global_alarm(self):
        self.quiet_defaults()
        push = push_schedule.read(self.db, self.uid)
        self.assertEqual(self.turn("提前十分钟提醒我")["kind"], "ask")
        self.lesson_table(dict())
        self.turn("后天有早八吗")
        self.assertEqual(self.turn("提前十分钟提醒我")["kind"], "ask")
        self.turn("明天早八吗")
        self.assertEqual(self.turn("提前十分钟提醒我，除非我已经到了")["kind"], "ask")
        self.assertEqual(self.turn("提前半小时提醒我", now=NOW + timedelta(seconds=601))["kind"], "ask")
        self.turn("明天有早八吗")
        self.turn("提前半小时提醒我")
        self.lesson_table(dict(location="西楼"))
        self.assertIn("变化", self.turn("确认", channel="wechat")["text"])
        self.assertFalse(self.state()["rules"])
        self.turn("明天最早几点上课")
        self.assertEqual(self.turn("这节课前十五分钟提醒我")["kind"], "done")
        self.lesson_table(dict(startTime="08:20"))
        self.assertFalse(self.tick((NOW + timedelta(days=1)).replace(hour=7, minute=45)))
        self.assertFalse(self.state()["rules"])
        self.assertEqual(push_schedule.read(self.db, self.uid), push)

    def test_timed_lesson_notices_match_exact_start_time_section_and_exam(self):
        self.quiet_defaults()
        self.lesson_table(
            dict(title="微观经济学(一)", location="上课楼", startTime="08:45"),
            dict(title="听力", startTime="08:00", location="东楼"),
            dict(title="建筑史", weekday=5, exam=dict(date="2026-12-16", period="上午")),
        )
        self.turn("如果明天有微观经济学课，今晚提醒我带书")
        self.turn("八点", channel="wechat")
        self.turn("明天有早八就今晚十点提醒我早点睡")
        self.turn("如果明天有建筑史考试，今晚九点提醒我带证件")
        self.assertEqual(len(self.state()["rules"]), 3)
        notices = self.tick(NOW.replace(hour=22))
        self.assertEqual(len(notices), 3)
        self.assertIn("上课楼", notices[0]["details"][0])
        self.assertIn("早点睡", notices[1]["text"])
        self.assertIn("东楼", notices[1]["details"][0])
        self.assertEqual(len(notices[1]["details"]), 1)
        self.assertIn("建筑史", notices[2]["text"])
        self.assertNotIn("上课楼", str(notices[2]))
        self.assertFalse(self.state()["rules"])

    def test_empty_or_ambiguous_course_does_not_become_a_day_with_any_class(self):
        self.quiet_defaults()
        self.lesson_table(
            dict(title="物理(A)", startTime="08:15"),
            dict(title="物理(B)", startTime="10:00"),
        )
        for request in (
            "如果明天有物理课，今晚九点提醒我",
            "假如明天有化学课，今晚提醒我",
            "如果明天下午有早八，今晚提醒我",
        ):
            self.assertEqual(self.turn(request)["kind"], "ask")
            self.turn("确认")
            self.assertFalse(self.state()["rules"])
        self.turn("明天有早八的话，今晚十点提醒我早点睡")
        self.turn("有早八的日子，六点半提醒我出门")
        self.assertFalse(self.tick(NOW.replace(hour=22)))
        self.assertFalse(self.tick((NOW + timedelta(days=1)).replace(hour=7)))
        self.lesson_table(dict(weekday=4))
        self.assertIn("出门", self.tick((NOW + timedelta(days=2)).replace(hour=7))[0]["text"])

    def test_tomorrow_due_work_matches_open_tasks_and_keeps_the_ordinary_eight_am_clock(self):
        self.quiet_defaults()
        self.turn("每晚八点如果明天有要交的作业就提醒我")
        self.turn("明早八点提醒我喝水")
        self.assertEqual(len(self.state()["rules"]), 2)
        notice = self.tick(NOW.replace(hour=20))[0]
        self.assertItems(notice, "lin", "eighth")
        self.assertIn("喝水", self.tick((NOW + timedelta(days=1)).replace(hour=8))[-1]["text"])

    def test_school_day_follows_the_actual_timetable_including_weekends(self):
        self.quiet_defaults()
        note = self.turn("每个上课日早上七点提醒我带校园卡", channel="wechat")
        self.assertIn("导入课表", note["text"])
        self.assertEqual(note["links"][0]["target"], "timetable")
        self.use_timetable(day=6, parity="even")  # Saturday, only in the even week
        self.assertFalse(self.tick(NOW + timedelta(days=1)))
        saturday = (NOW + timedelta(days=4)).replace(hour=7)
        self.assertFalse(self.tick(saturday - timedelta(seconds=1)))
        one = self.tick(saturday)
        self.assertEqual(len(one), 1)
        self.assertIn("今天有课", one[0]["text"])
        self.assertIn("带校园卡", one[0]["text"])
        self.assertEqual(one[0]["reminderTime"], "07:00")
        self.assertEqual(one[0]["links"][0]["date"], saturday.date().isoformat())
        self.assertIn("示例楼101", one[0]["details"][0])
        self.assertNotIn("带校园卡", one[0]["details"][0])
        self.assertEqual(one, self.tick(saturday + timedelta(days=7)))
        self.assertEqual(len(self.state()["rules"]), 1)
        self.assertFalse(self.state("other")["messages"])

    def test_exam_has_its_own_date_and_period_not_the_classroom(self):
        self.quiet_defaults()
        self.use_timetable(day=4, exam=dict(date="2026-12-16", period="下午"))
        self.turn("如果明天下午有考试，今天晚上八点提醒我拿证件")
        event = self.tick(NOW.replace(hour=20, minute=3))[0]
        self.assertEqual(event["reminderTime"], "20:00")
        self.assertEqual(event["links"][0]["date"], "2026-12-16")
        self.assertIn("下午", event["details"][0])
        self.assertIn("示例原理", event["details"][0])
        self.assertNotIn("示例楼101", event["details"][0])

    def test_task_condition_sends_only_matches_and_can_start_focus_on_one(self):
        self.quiet_defaults()
        self.replace([t for t in fixtures() if t["id"] != "eighth"])
        self.turn("如果明天还有任务没开始，今晚九点提醒我准备")
        self.turn("查看物理的任务")
        due = NOW.replace(hour=21)
        event = self.tick(due)[0]
        self.assertItems(event, "lin")
        self.assertIn("开始专注", event["suggestions"])
        self.assertNotIn("details", event)
        with (
            patch("time.time", return_value=due.timestamp()),
            patch("focus_history.now_ms", return_value=int(due.timestamp() * 1000)),
        ):
            self.turn("开始专注", channel="wechat", now=due)
        self.assertEqual(store.workspace(self.db, self.uid, "focus", {})[0]["taskId"], "lin")
        self.assertFalse(self.state("other")["messages"])

    def test_many_conditional_tasks_are_numbered_in_due_order(self):
        self.quiet_defaults()
        self.replace([task(f"p{n}", f"报告 {n}", days=n, priority="high") for n in reversed(range(11))])
        self.turn("每天晚上9点如果还有至少两份高优先级作业没完成，提醒我收尾")
        at = NOW.replace(hour=21)
        event = self.tick(at)[0]
        self.assertEqual([t["id"] for t in event["items"]], [f"p{i}" for i in range(8)])
        self.assertIn("11 项", event["details"][0])
        self.assertNotIn("suggestions", event)
        self.turn("把第二项勾掉", now=at, channel="wechat")
        self.assertEqual([t["id"] for t in self.tasks().values() if t["status"] == "completed"], ["p1"])

    def test_check_day_and_alarm_day_are_anchored_independently(self):
        self.quiet_defaults()
        self.use_timetable(day=3, exam={"date": "2026-12-16", "period": "下午"})
        for words, expected in [
            ("明天要是有考试就今晚八点提醒我带证件", "20:00"),
            ("如果明日有课，今晚九点提醒我备好书", "21:00"),
            ("如果明天有课，明早七点提醒我去教室", "07:00"),
            ("如果明天上午有考试，今晚十点提醒我打印", "22:00"),
            ("明天有课的话今晚六点微信告诉我", "18:00"),
            ("今晚七点提醒我，如果明天有课", "19:00"),
            ("如果明早有课，今晚九点半叫我带书", "21:30"),
        ]:
            message = self.turn(words)
            self.assertEqual(message.get("reminderTime"), expected, (words, message))
            self.assertIn("12月16日", message["text"])
        self.assertFalse(self.tick(NOW.replace(hour=17, minute=59)))
        for i, (hour, minute, body) in enumerate(
            [
                (18, 0, "明天有课"),
                (19, 0, "明天有课"),
                (20, 0, "明天有考试"),
                (21, 0, "备好书"),
                (21, 30, "明天上午有课"),
            ],
            1,
        ):
            batch = self.tick(NOW.replace(hour=hour, minute=minute))
            self.assertEqual(len(batch), i)
            self.assertIn(body, batch[-1]["text"])
        self.assertEqual(len(self.tick(NOW.replace(hour=22))), 5)
        self.assertEqual(len(self.state()["rules"]), 1)
        final = self.tick((NOW + timedelta(days=1)).replace(hour=7))
        self.assertIn("今天有课", final[-1]["text"])
        self.assertIn("去教室", final[-1]["text"])
        self.assertFalse(self.state()["rules"])

    def test_condition_samples_once_at_the_clock_and_survives_reopening(self):
        self.quiet_defaults()
        self.replace([])
        first = self.turn("每天晚上9点如果还有至少两份高优先级作业没完成，微信告诉我")
        self.assertIn("至少 2 项高优先级", first["text"])
        self.assertEqual(self.turn("如果晚上十点还有未完成的任务就提醒我收尾")["reminderTime"], "22:00")
        due = NOW.replace(hour=21)
        few = [
            task("p1", "作业甲", priority="high"),
            task("p2", "作业乙", priority="medium"),
            task("p3", "已完成", priority="high", status="completed"),
            task("p4", "更新", priority="high", content_type="notice"),
        ]
        self.replace(few)
        self.assertFalse(self.tick(due))
        self.db.close()
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.replace(few + [task("p5", "作业丙", priority="high")])
        self.assertFalse(self.tick(due + timedelta(minutes=10)))
        self.replace([])
        self.assertFalse(self.tick(due + timedelta(hours=1)))
        self.assertEqual(len(self.state()["rules"]), 1)
        self.replace(few + [task("p6", "作业丁", priority="high")])
        self.assertFalse(self.tick(due + timedelta(hours=2)))
        self.assertEqual(len(self.tick(due + timedelta(days=1))), 1)
        self.assertEqual(len(self.tick(due + timedelta(days=1, minutes=1))), 1)

    def test_repeated_school_days_and_plain_weekdays_are_distinct(self):
        self.quiet_defaults()
        self.use_timetable(day=7)
        self.turn("有课的日子早上七点提醒我带书")
        self.turn("每个工作日早上七点提醒我带电脑")
        friday = (NOW + timedelta(days=3)).replace(hour=7)
        self.assertIn("带电脑", self.tick(friday)[0]["text"])
        self.assertEqual(len(self.tick(friday + timedelta(days=1))), 1)
        self.assertIn("带书", self.tick(friday + timedelta(days=2))[-1]["text"])
        self.assertEqual(len(self.state()["rules"]), 2)

    def test_clock_must_not_swallow_an_unknown_condition_or_infer_a_different_day(self):
        self.quiet_defaults()
        for text in (
            "今晚八点提醒我，如果明天下雨",
            "如果《人工智能》有课，明早七点提醒我带电脑",
            "如果明晚有课，后天早上八点提醒我去教室",
            "每天九点如果还有至少三项线代作业没完成就告诉我",
            "如果明天没课，今晚八点提醒我看电影",
            "每个上课日早上八点如果下雨就提醒我拿伞",
            "如果明天要考试，今晚九点和十点提醒我带证件",
            "如果天气好，每天晚上七点提醒我出去跑步",
            "如果周五有课就每周四晚上七点提醒我拿书",
            "每节课前十分钟如果下雨提醒我带伞",
        ):
            self.assertEqual(self.turn(text)["kind"], "ask", text)
            self.assertFalse(self.state()["rules"], text)
        self.assertEqual(self.turn("今晚八点提醒我看天气")["reminderTime"], "20:00")
        self.assertIn("看天气", self.tick(NOW.replace(hour=20))[0]["text"])

    def test_follow_up_freezes_date_and_latest_time_in_receipt_and_rule(self):
        self.quiet_defaults()
        self.assertIn("20:00", self.turn("明晚提醒我带书")["text"])
        question = self.turn("上午八点？", channel="wechat")
        self.assertEqual(question["kind"], "ask")
        self.assertIn("08:00", question["text"])
        self.assertFalse(self.state()["rules"])
        changed = self.turn("确认")
        self.assertIn("2026-12-16 08:00", changed["text"])
        self.assertNotIn("明晚", self.state()["rules"][0]["label"])
        self.assertIn("08:00", self.state()["rules"][0]["label"])
        due = (NOW + timedelta(days=1)).replace(hour=8)
        self.assertFalse(self.tick(due - timedelta(seconds=1)))
        self.assertIn("带书", self.tick(due)[0]["text"])
        self.assertEqual(len(self.tick(due.replace(hour=20))), 1)

    def test_follow_up_reuses_the_most_recent_explicit_period(self):
        self.quiet_defaults()
        for words, answer, expected in [
            ("明天下午提醒我打印", "两点", "14:00"),
            ("每个考试日早上提醒我拿证件", "七点半", "07:30"),
            ("明晚提醒我去操场", "八点半", "20:30"),
            ("明晚提醒我喂猫", "08:00", "08:00"),
        ]:
            self.assertEqual(self.turn(words, channel="wechat")["kind"], "ask", words)
            self.assertEqual(self.turn(answer)["reminderTime"], expected, words)
        self.turn("明天提醒我整理书架")
        self.assertEqual(self.turn("下午四点？")["kind"], "ask")
        self.assertEqual(len(self.state()["rules"]), 4)
        self.assertEqual(self.turn("五点吧", channel="wechat")["reminderTime"], "17:00")

    def test_proposed_school_clock_keeps_the_condition_across_channels(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        late = NOW.replace(hour=20, minute=15)
        question = self.turn("如果明天有课，今晚提醒我装书包", now=late)
        self.assertIn("12月16日有课", question["text"])
        self.assertFalse(self.state()["rules"])
        result = self.turn("九点", now=late, channel="wechat")
        self.assertIn("2026-12-15 21:00", result["text"])
        self.assertIn("装书包", self.tick(NOW.replace(hour=21))[0]["text"])
        first = self.turn("如果明天有课就提醒我带书", now=late)
        self.assertIn("2026-12-16", first["text"])
        self.assertFalse(self.state()["rules"])
        self.turn("早上七点", now=late)
        self.turn("每个上课日提醒我拿水", now=late)
        self.turn("早上八点", channel="wechat", now=late)
        self.assertEqual(len(self.tick(NOW + timedelta(days=1))), 3)
        self.assertEqual(len(self.tick(NOW + timedelta(days=2))), 3)
        self.assertFalse(self.state("other")["messages"])

    def test_late_same_day_suggestion_never_rolls_a_lesson_predicate_to_tomorrow(self):
        self.quiet_defaults()
        self.use_timetable(day=3)
        late = NOW.replace(hour=23, minute=23)
        question = self.turn("如果明天有课，今天提醒我装上教材", now=late)
        self.assertIn("2026-12-15 23:33", question["text"])
        self.assertIn("12月16日有课", question["text"])
        self.assertEqual(self.turn("23:27？", now=late, channel="wechat")["kind"], "ask")
        self.assertFalse(self.state()["rules"])
        self.assertEqual(self.turn("确认", now=late)["reminderTime"], "23:27")
        self.assertFalse(self.tick(late.replace(minute=26, second=59)))
        self.assertIn("装上教材", self.tick(late.replace(minute=27))[0]["text"])
        self.assertEqual(len(self.tick(late + timedelta(days=1))), 1)

    def test_last_usable_minute_is_asked_and_past_periods_cannot_be_confirmed(self):
        self.quiet_defaults()
        for hour, minute, text in (
            (11, 58, "今天上午提醒我去图书馆"),
            (17, 58, "今天下午提醒我查作业"),
            (23, 58, "今晚提醒我拿书"),
        ):
            with self.subTest(text=text):
                now = NOW.replace(hour=hour, minute=minute)
                question = self.turn(text, now=now)
                self.assertIn(f"{hour}:59", question["text"])
                self.assertEqual(question["kind"], "ask")
                self.turn("取消", now=now)
                later = now + timedelta(minutes=1)
                self.assertIn("时段", self.turn(text, now=later)["text"])
                self.turn("确认", now=later, channel="wechat")
                self.assertFalse(self.state()["rules"])

    def test_proposed_weekly_clock_does_not_drop_days(self):
        self.quiet_defaults()
        question = self.turn("每周一三五提醒我运动")
        self.assertIn("一、三、五", question["text"])
        self.turn("下午三点", channel="wechat")
        self.turn("每个工作日早上提醒我打卡")
        self.turn("八点")
        tomorrow = (NOW + timedelta(days=1)).replace(hour=16)
        self.assertEqual(len(self.tick(tomorrow)), 2)
        self.assertEqual(len(self.tick(tomorrow + timedelta(days=1))), 3)
        self.assertEqual(len(self.tick(tomorrow + timedelta(days=2))), 5)
        self.assertEqual(len(self.tick(tomorrow + timedelta(days=3))), 5)

    def test_proposal_can_expire_or_be_dismissed_without_creating_a_rule(self):
        self.quiet_defaults()
        self.turn("每个上课日提醒我带水")
        self.turn("下午四点？")
        self.turn("取消", channel="wechat")
        self.turn("确认")
        self.assertFalse(self.state()["rules"])
        self.turn("今晚提醒我看书", now=NOW.replace(hour=19, minute=59))
        past = self.turn("确认", now=NOW.replace(hour=20, minute=1), channel="wechat")
        self.assertIn("过去", past["text"])
        self.assertFalse(self.state()["rules"])
        self.focus_at("如果明天有课，今晚提醒我备好书")
        self.assertIn("过期", self.focus_at("九点", 601)["text"])
        self.assertFalse(self.state()["rules"])

    def test_unknown_condition_without_time_is_not_a_subscription(self):
        self.quiet_defaults()
        for words in (
            "如果明天有线代课，今晚提醒我带书",
            "假如明天有考试，后天早上提醒我带笔",
            "如果天气好，明天早上提醒我运动",
            "今晚八点提醒我看书，除非今天有课",
            "如果今天有3份作业未完成就今晚提醒我",
        ):
            self.assertEqual(self.turn(words)["kind"], "ask", words)
            self.turn("确认")
            self.assertFalse(self.state()["rules"], words)

    def test_timetable_drives_daily_brief_and_conditional_reminders(self):
        table = json.loads((ROOT / "contracts/timetable/examples.json").read_text())["value"]
        table[0].update(firstMonday="2026-12-07", lastDate="2026-12-27")
        table[0]["meetings"][0].update(weekday=3, exam=dict(date="2026-12-25", period="上午"))
        self.replace([])
        self.db.execute(
            "INSERT INTO workspace VALUES (?,?,?,?)", (self.uid, "timetable", store.encode(table), 1)
        )
        self.db.commit()
        self.assertIn("示例实验", self.tick(NOW, opened=True)[-1]["details"][0])
        self.assertIn("示例原理", self.turn("明天有什么课")["details"][0])
        self.assertIn("上午", self.turn("下周有哪些考试")["details"][0])
        self.turn("如果明天有课就今晚九点提醒我备好书")
        self.assertIn("备好书", self.tick(NOW.replace(hour=21))[-1]["text"])

    def test_watch_unstated_clock_asks_then_uses_corrected_time(self):
        self.quiet_defaults()
        self.assertEqual(self.turn("明天提醒我交实验报告")["kind"], "ask")
        self.assertFalse(self.state()["rules"])
        self.turn("下午四点", channel="wechat")
        self.assertEqual(len(self.state()["rules"]), 1)
        tomorrow = NOW + timedelta(days=1)
        self.assertFalse(self.tick(tomorrow))
        self.assertIn("实验报告", self.tick(tomorrow.replace(hour=16))[0]["text"])
        self.assertFalse(self.state()["rules"])
        self.turn("每周一三五晚上八点提醒我看书", now=tomorrow)
        self.assertIn("看书", self.tick(tomorrow.replace(hour=20))[-1]["text"])
        self.assertEqual(len(self.tick(tomorrow.replace(hour=20) + timedelta(days=1))), 2)
        self.assertEqual(len(self.tick(tomorrow.replace(hour=20) + timedelta(days=2))), 3)

    def test_high_priority_and_inactivity_are_independent(self):
        self.quiet_defaults()
        self.turn("以后我有新的高优先级任务就告诉我")
        self.turn("如果我连续三天没专注就跟我说一声")
        self.replace(fixtures() + [task("p1", "普通任务"), task("p2", "紧急任务", priority="high")])
        self.assertItems(self.tick(NOW)[0], "p2")
        self.assertEqual(len(self.tick(NOW + timedelta(days=2))), 1)
        self.assertIn("专注记录", self.tick(NOW + timedelta(days=3))[-1]["text"])
        self.assertEqual(len(self.tick(NOW + timedelta(days=4))), 2)

    def test_unknown_event_does_not_claim_to_be_supported(self):
        self.quiet_defaults()
        for text in [
            "以后图书馆有空座时告诉我",
            "以后航班延期就通知我",
            "以后天气有更新就告诉我",
            "如果饭卡过期就提醒我",
        ]:
            self.assertEqual(self.turn(text)["kind"], "ask", text)
            self.assertFalse(self.state()["rules"])

    def test_preserved_relative_lead_fires_only_for_the_confirmed_new_date(self):
        self.quiet_defaults()
        self.turn("提前两小时提醒我交实验报告")
        self.turn("把实验报告挪一天，提醒时间保持不变", channel="wechat")
        self.turn("确认")
        old = NOW.replace(hour=14) + timedelta(days=7)
        self.assertFalse(self.tick(old))
        self.assertFalse(self.tick(old + timedelta(hours=23, minutes=59)))
        current = self.tick(old + timedelta(days=1))
        self.assertEqual(len(current), 1)
        self.assertItems(current[0], "report")
        self.assertEqual(self.tick(old + timedelta(days=1, minutes=1)), current)

    def test_matching_subscriptions_and_default_deadline_send_once_per_task(self):
        self.tick(NOW, opened=True)
        self.turn("以后数算有作业快截止就提醒我")
        result = self.turn("以后《第六次作业》快截止还没开始就发微信给我")
        self.assertIn("网页", result["text"])
        self.assertEqual(result["links"][0]["target"], "wechat")
        self.replace(fixtures() + [task("other-deadline", "读后感", "语文")])
        at = NOW.replace(hour=15)
        messages = self.tick(at)
        self.assertEqual(len(messages), 3)
        self.assertItems(messages[1], "alg")
        self.assertItems(messages[2], "other-deadline")
        self.assertEqual(self.tick(at + timedelta(minutes=1)), messages)

    def test_named_section_or_future_course_does_not_expand_to_all_courses(self):
        self.quiet_defaults()
        self.turn("以后概率论有作业快截止就提醒我")
        self.turn("以后数算有作业快截止就提醒我")
        self.replace(
            fixtures()
            + [
                task("other-section", "随堂题", "数算 B"),
                task("skip", "习题", "写作"),
                task("future-course", "补充阅读", "概率论 A"),
            ]
        )
        messages = self.tick(NOW.replace(hour=15))
        self.assertEqual(len(messages), 2)
        self.assertItems(messages[0], "future-course")
        self.assertItems(messages[1], "alg", "other-section")

    def test_relative_day_notice_term_and_course_filters(self):
        self.quiet_defaults()
        q = self.turn("下周五前一天提醒我提交作业")
        self.assertEqual(q["kind"], "ask")
        self.assertIn("2026-12-24", q["text"])
        self.turn("确认")
        self.turn("以后只要出现和线代相关的任务就通知我")
        self.turn("如果数算有作业快截止时还没开始就发微信给我")
        rows = fixtures() + [task("word", "微信通知", "其他", 2)]
        self.replace(rows)
        self.turn("以后《微信通知》有更新就提醒我")
        self.assertEqual(self.tick(NOW), [])
        rows[-1]["description"] = "示例修改"
        rows.append(task("new", "证明练习", "线代", 3))
        rows.append(task("skip", "样题", "其他", 3))
        self.replace(rows)
        messages = self.tick(NOW)
        self.assertEqual(len(messages), 2)
        self.assertItems(messages[0], "new")
        self.assertItems(messages[1], "word")
        self.assertItems(self.tick(NOW.replace(hour=15))[-1], "alg")
        self.assertIn("提交作业", self.tick(NOW + timedelta(days=9))[-1]["text"])


class ReceiptAndContextTests(ButlerCase):
    def test_gestures_follow_receipts_not_literals_in_task_titles(self):
        self.assertEqual(self.turn("新建任务《撤回操作》，明天截止")["gesture"], "write")
        self.assertEqual(self.turn("把它改到后天")["gesture"], "calendar")
        self.assertEqual(self.turn("完成它")["gesture"], "celebrate")
        self.assertEqual(self.turn("撤回")["gesture"], "undo")
        started = self.turn("开始专注")
        self.assertEqual((started["gesture"], started["focusMinutes"]), ("timer", 25))
        self.assertNotIn("focusMinutes", self.turn("暂停专注"))
        self.assertEqual(self.turn("结束专注")["gesture"], "stretch")
        self.assertEqual(self.turn("删除第六次作业")["gesture"], "compare")
        self.assertEqual(self.turn("取消")["gesture"], "speak")
        self.assertEqual(self.turn("修改密码")["gesture"], "point")
        self.assertEqual(self.turn("以后叫我撤回")["gesture"], "nod")
        self.assertEqual(self.turn("查看下周任务")["gesture"], "show")

    def test_reading_a_choice_does_not_execute_it(self):
        for phrase in [
            "看看线代的",
            "线代的吗？",
            "查看数算的",
            "我想看第1项",
            "先不选第二项",
            "只是问一下线代的",
        ]:
            with self.subTest(phrase=phrase):
                before = self.business()
                self.assertEqual(self.turn("删除第六次作业")["kind"], "ask")
                self.turn(phrase, channel="wechat")
                self.assertEqual(self.business(), before)
        self.turn("删除第六次作业")
        self.turn("第2项", channel="wechat")
        self.assertTrue(self.tasks()["lin"]["recycleBin"])
        self.assertFalse(self.tasks()["alg"].get("recycleBin"))

    def test_mixed_settings_use_per_clause_scope(self):
        q = self.turn("关闭每日开场，开启每日收尾")
        self.assertEqual(q["kind"], "ask")
        self.assertIn("关闭每日开场，开启每日收尾", q["text"])
        self.assertTrue(self.state()["preferences"]["morning"])
        self.turn("确认")
        self.assertFalse(self.state()["preferences"]["morning"])
        self.assertTrue(self.state()["preferences"]["evening"])
        self.turn("把收尾关掉，开场留着")
        self.turn("确认")
        self.assertFalse(self.state()["preferences"]["evening"])
        self.assertFalse(self.state()["preferences"]["morning"])
        before = self.business()
        self.turn("打开收尾关闭收尾")
        self.turn("确认")
        self.assertEqual(self.business(), before)

    def test_exclusions_with_titles_courses_and_read_only_queries(self):
        self.assertItems(self.turn("下周截止的帮我列一下"), "report")
        self.assertItems(self.turn("帮我看看这周还差哪些东西"), "alg", "lin", "english", "notes", "eighth")
        self.assertItems(
            self.turn("我一共还有几个任务没做"),
            "alg",
            "lin",
            "report",
            "english",
            "outline",
            "notes",
            "survey",
            "eighth",
        )
        self.assertItems(self.turn("明天到后天的所有任务，线代除外"), "done", "eighth")
        self.assertItems(self.turn("把过期的都改到明天，除了《英语作文》"), "outline")
        self.assertEqual(self.tasks()["english"]["due"]["date"], "2026-12-14")
        self.turn("撤回")
        before = self.business()
        self.assertEqual(self.turn("把过期的都改到明天，除了没人知道的课程")["kind"], "ask")
        self.assertEqual(self.business(), before)

    def test_legacy_dates_keep_precision_and_are_not_migrated_on_read(self):
        rows = [
            task("legacy", "旧格式练习", due="2026-12-15T08:00:00Z"),
            task("day", "旧版阅读", due="2026-12-16"),
        ]
        self.replace(rows)
        self.assertItems(self.turn("今天下午的任务"), "legacy")
        self.assertItems(self.turn("只有日期的任务"), "day")
        events.tick(self.db, self.uid, now=NOW.replace(hour=15), force=True)
        self.db.commit()
        self.assertItems(next(m for m in self.state()["messages"] if m.get("gesture") == "remind"), "legacy")
        self.assertEqual(list(self.tasks().values()), rows)
        self.assertEqual(self.turn("完成旧格式练习")["kind"], "done")
        self.turn("撤回")
        self.assertEqual(self.tasks()["legacy"]["due"], rows[0]["due"])
        self.turn("把旧格式练习改到明天")
        self.assertEqual(self.tasks()["legacy"]["due"]["time"], "16:00")
        self.assertEqual(self.tasks()["legacy"]["due"]["date"], "2026-12-16")
