import random
import unittest
from datetime import datetime

from task_planning.scheduling import _subtract, build_proposal, link_steps, rank_tasks


def request(tasks, *, requested="2026-10-01T18:00:00+08:00", existing=None,
            start="19:00", end="22:00", weekdays=None):
    return {"schemaVersion": "2.0", "requestedAt": requested, "timezone": "Asia/Shanghai",
            "tasks": tasks, "existingPlans": existing or [],
            "availability": {"startTime": start, "endTime": end,
                             "weekdays": list(range(7)) if weekdays is None else weekdays}}


def task(task_id, title, date=None, clock=None, priority="medium", subtasks=None):
    due = None if date is None else {"date": date, "precision": "datetime" if clock else "date"}
    if due is not None and clock:
        due["time"] = clock
    return {"id": task_id, "title": title, "description": "", "status": "not_started",
            "priority": priority, "due": due, "subtasks": subtasks or [], "plans": []}


class SchedulingTest(unittest.TestCase):
    def test_bookings_carry_across_windows_and_keep_touching_boundaries_free(self):
        windows = [(10, 20), (30, 40), (50, 60), (70, 80)]
        busy = [(55, 59), (0, 10), (16, 52), (17, 18), (60, 70), (54, 55), (80, 90)]
        self.assertEqual(_subtract(windows, busy), [(10, 16), (52, 54), (59, 60), (70, 80)])
        self.assertEqual(_subtract([], busy), [])
        self.assertEqual(_subtract(windows, []), windows)

    def test_capacity_only_credits_free_minutes_before_each_deadline(self):
        rows = [task(str(i), "实验", "2026-10-02", clock) for i, clock in
                enumerate(("18:59", "19:00", "19:40", "20:00", "20:10", "20:50", "22:00", "23:00"))]
        busy = [dict(startAt="2026-10-02T19:40:00+08:00", endAt="2026-10-02T20:10:00+08:00")]
        ordered, _ = rank_tasks(request(rows, existing=busy), {row["id"]: 30 for row in rows})
        self.assertEqual([item["capacity"] for item in sorted(ordered, key=lambda item: item["index"])],
                         [180, 180, 220, 220, 220, 260, 330, 330])

    def test_unsorted_overlapping_bookings_match_a_slot_by_slot_calendar(self):
        rng = random.Random(42)
        windows = [(day * 24 + 9, day * 24 + 18) for day in range(14)]
        for _ in range(100):
            busy = [(start, start + rng.randint(1, 36))
                    for start in (rng.randrange(-24, 360) for _ in range(rng.randrange(50)))]
            occupied = {hour for start, end in busy for hour in range(start, end)}
            expected = [hour for start, end in windows for hour in range(start, end) if hour not in occupied]
            actual = _subtract(windows, busy)
            self.assertEqual([hour for start, end in actual for hour in range(start, end)], expected)
            self.assertTrue(all(start < end for start, end in actual))
            self.assertTrue(all(a[1] < b[0] for a, b in zip(actual, actual[1:])))

    def test_segments_are_numbered_chronologically_after_fallback(self):
        body = request([task("one", "Assignment", "2026-10-11", "23:59")],
                       requested="2026-10-04T10:00:00+08:00", weekdays=[1, 2, 3, 4, 5])
        proposal = build_proposal(body, {"one": 240})
        blocks = proposal["blocks"]
        self.assertEqual([block["title"] for block in blocks],
                         [f"Assignment（第 {part} 段）" for part in range(1, 4)])
        self.assertEqual([block["startAt"] for block in blocks],
                         ["2026-10-08T19:00:00+08:00", "2026-10-09T19:00:00+08:00",
                          "2026-10-09T20:30:00+08:00"])
        self.assertEqual(self.minutes(proposal, "one"), 240)
        for earlier, later in zip(blocks, blocks[1:]):
            self.assertLessEqual(datetime.fromisoformat(earlier["endAt"]),
                                 datetime.fromisoformat(later["startAt"]))
        self.assertLessEqual(datetime.fromisoformat(blocks[-1]["endAt"]),
                             datetime.fromisoformat("2026-10-11T23:59:00+08:00"))

    def test_segment_numbers_are_independent_for_each_task(self):
        body = request([task("one", "First", "2026-10-11", "23:59"),
                        task("two", "Second", "2026-10-12", "23:59")])
        proposal = build_proposal(body, {"one": 240, "two": 180})
        for task_id, title in [("one", "First"), ("two", "Second")]:
            blocks = [block for block in proposal["blocks"] if block["taskId"] == task_id]
            self.assertEqual([block["title"] for block in blocks],
                             [f"{title}（第 {part} 段）" for part in range(1, len(blocks) + 1)])
            self.assertEqual(self.minutes(proposal, task_id), 240 if task_id == "one" else 180)

    def test_ranks_smaller_deadline_capacity_first(self):
        body = request([task("later", "Later report", "2026-10-04"),
                        task("soon", "Soon quiz", "2026-10-02", "21:00")])
        ranked, _ = rank_tasks(body, {"later": 240, "soon": 120})
        self.assertEqual([item["task"]["id"] for item in ranked], ["soon", "later"])
        self.assertLessEqual(ranked[0]["level"], ranked[1]["level"])

    def test_collision_gives_earlier_deadline_first_claim_on_time(self):
        body = request([task("first", "First", "2026-10-01", "21:00"),
                        task("second", "Second", "2026-10-01", "22:00")])
        proposal = build_proposal(body, {"first": 120, "second": 120})
        first_minutes = self.minutes(proposal, "first")
        second_minutes = self.minutes(proposal, "second")
        self.assertEqual(first_minutes, 120)
        self.assertEqual(second_minutes, 60)
        self.assertTrue(any("Second：P" in warning and "60 分钟" in warning
                            for warning in proposal["warnings"]))

    def test_plan_in_current_study_window_leaves_time_to_confirm(self):
        body = request([task("now", "交报告", "2026-10-01", "22:00")],
                       requested="2026-10-01T19:14:30+08:00")
        proposal = build_proposal(body, {"now": 20})
        self.assertEqual(proposal["blocks"][0]["startAt"], "2026-10-01T19:20:00+08:00")
        self.assertEqual(self.minutes(proposal, "now"), 20)

    def test_later_long_report_cannot_crowd_out_a_feasible_earlier_submission(self):
        body = request([task("report", "项目报告", "2026-10-02", "21:00"),
                        task("upload", "上传附件", "2026-10-01", "21:00")], end="21:00")
        result = build_proposal(body, {"report": 190, "upload": 30})
        self.assertEqual(result["warnings"], [])
        self.assertEqual(self.minutes(result, "upload"), 30)
        self.assertEqual(self.minutes(result, "report"), 190)
        self.assertEqual(result["blocks"][0]["taskId"], "upload")

    def test_retired_or_oversized_step_bookings_never_consume_other_steps(self):
        work = task("work", "交作业", "2026-10-01", "22:00", subtasks=[
            dict(id="done", status="completed", estimatedMinutes=10),
            dict(id="a", status="pending", estimatedMinutes=10),
            dict(id="b", status="pending", estimatedMinutes=40)])
        bookings = [dict(stepId=key, isLocked=True, startAt=f"2026-10-01T{hour}:00:00+08:00",
                         endAt=f"2026-10-01T{hour}:30:00+08:00")
                    for hour, key in zip((19, 20, 21), ("removed", "done", "a"))]
        work["plans"] = bookings
        proposal = build_proposal(request([work], existing=bookings), {"work": 50})
        self.assertEqual(self.minutes(proposal, "work"), 40)

    def test_partial_cycle_keeps_locked_credit_and_never_links_a_partial_order(self):
        work = task("work", "报告", "2026-10-01", subtasks=[
            dict(id="read", estimatedMinutes=20),
            dict(id="a", estimatedMinutes=20, dependsOn=["b"]),
            dict(id="b", estimatedMinutes=20, dependsOn=["a"])])
        work["plans"] = [dict(stepId="read", isLocked=True, startAt="2026-10-01T19:00:00+08:00",
                              endAt="2026-10-01T19:10:00+08:00")]
        body = request([work], existing=work["plans"])
        proposal = build_proposal(body, {"work": 60})
        self.assertEqual(self.minutes(proposal, "work"), 50)
        self.assertEqual(proposal["blocks"][0]["startAt"], work["plans"][0]["endAt"])
        self.assertEqual(link_steps(body, proposal["blocks"]), [dict(proposal["blocks"][0], stepId=None)])

    def test_single_pending_step_checks_its_dependencies_even_without_an_estimate(self):
        for deps, expected in [(["write"], None), (None, None), ([{}], None), (["read"], "write"), ([], "write")]:
            with self.subTest(deps=deps):
                work = task("work", "报告", "2026-10-01", subtasks=[
                    dict(id="read", status="completed"), dict(id="write", dependsOn=deps)])
                body = request([work])
                blocks = build_proposal(body, {"work": 30})["blocks"]
                self.assertEqual(link_steps(body, blocks), [dict(blocks[0], stepId=expected)])

    def test_existing_plan_is_never_overlapped(self):
        existing = [{"id": "busy", "taskId": "other", "title": "Class",
                     "startAt": "2026-10-01T19:30:00+08:00",
                     "endAt": "2026-10-01T20:30:00+08:00"}]
        body = request([task("one", "Assignment", "2026-10-02", "22:00")], existing=existing)
        proposal = build_proposal(body, {"one": 180})
        busy_start = datetime.fromisoformat(existing[0]["startAt"])
        busy_end = datetime.fromisoformat(existing[0]["endAt"])
        for block in proposal["blocks"]:
            start, end = datetime.fromisoformat(block["startAt"]), datetime.fromisoformat(block["endAt"])
            self.assertFalse(start < busy_end and busy_start < end)
        self.assertEqual(self.minutes(proposal, "one"), 180)

    def test_work_just_over_ninety_minutes_avoids_a_tiny_final_block(self):
        body = request([task("one", "Assignment", "2026-10-02", "22:00")])
        proposal = build_proposal(body, {"one": 100})
        durations = [(datetime.fromisoformat(block["endAt"]) -
                      datetime.fromisoformat(block["startAt"])).total_seconds() / 60
                     for block in proposal["blocks"]]
        self.assertEqual(durations, [50, 50])

        proposal = build_proposal(body, {"one": 120})
        durations = [(datetime.fromisoformat(block["endAt"]) -
                      datetime.fromisoformat(block["startAt"])).total_seconds() / 60
                     for block in proposal["blocks"]]
        self.assertEqual(durations, [60, 60])

    def test_impossible_task_reports_p0_and_missing_minutes(self):
        body = request([task("urgent", "Urgent", "2026-10-01", "20:00")])
        proposal = build_proposal(body, {"urgent": 180})
        self.assertEqual(self.minutes(proposal, "urgent"), 60)
        self.assertIn("Urgent：P0，DDL 前尚缺 120 分钟", proposal["warnings"])

    def test_task_without_deadline_is_estimated_but_not_scheduled(self):
        body = request([task("open", "Read when free")])
        proposal = build_proposal(body, {"open": 45})
        self.assertEqual(proposal["estimates"], {"open": 45})
        self.assertEqual(proposal["blocks"], [])
        self.assertIn("Read when free：没有 DDL，未自动排程", proposal["warnings"])

    @staticmethod
    def minutes(proposal, task_id):
        return sum((datetime.fromisoformat(block["endAt"]) - datetime.fromisoformat(block["startAt"])).total_seconds() / 60
                   for block in proposal["blocks"] if block["taskId"] == task_id)


if __name__ == "__main__":
    unittest.main()
