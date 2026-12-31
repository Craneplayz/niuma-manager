import json
import threading
import unittest
from datetime import datetime
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from task_planning import planning_harness


class PlanningHarnessTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), planning_harness.Handler)
        self.server.options = {"key": "test", "model": "test", "endpoint": "https://example.test/v1"}
        self.server.token = "private"
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def post(self, body, token="private"):
        request = Request("http://127.0.0.1:%d/planning" % self.server.server_port,
                          data=json.dumps(body).encode(), method="POST",
                          headers={"Content-Type": "application/json", "Authorization": "Bearer " + token})
        try:
            with urlopen(request) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.load(error)

    def test_authorization_and_contract(self):
        body = {"schemaVersion": "2.0", "tasks": [{"id": "one"}]}
        self.assertEqual(self.post(body, "wrong")[0], 401)
        self.assertEqual(self.post({"schemaVersion": "1.0", "tasks": []})[0], 400)
        proposal = {"estimates": {"one": 30}, "blocks": [], "warnings": ["No available slot"]}
        with patch.object(planning_harness, "generate", return_value=proposal) as model:
            self.assertEqual(self.post(body), (200, proposal))
            model.assert_called_once_with(body, self.server.options)

    def test_manual_minutes_require_a_supported_integer_and_no_steps(self):
        for value in (1, 100000, 0, -1, 100001, True, 1.5, "30", None):
            with self.subTest(value=value):
                task = dict(id="manual", estimatedMinutes=value, subtasks=[])
                expected = {"manual": value} if type(value) is int and value in (1, 100000) else {}
                self.assertEqual(planning_harness.confirmed_estimates([task]), expected)
        incomplete = dict(id="legacy", estimatedMinutes=75, subtasks=[
            dict(status="pending", estimatedMinutes=5), dict(status="pending")])
        self.assertEqual(planning_harness.confirmed_estimates([incomplete]), {})

    def test_uses_only_unfinished_confirmed_step_durations(self):
        request = {"requestedAt": "2026-10-01T18:00:00+08:00", "availability": {
            "startTime": "19:00", "endTime": "22:00", "weekdays": list(range(7))},
            "tasks": [{"id": "known", "subtasks": [
                {"status": "completed", "estimatedMinutes": 50}, {"status": "pending", "estimatedMinutes": 15}]}]}
        with patch.object(planning_harness.ChatClient, "complete_json") as call:
            self.assertEqual(planning_harness.generate(request, {})["estimates"], {"known": 15})
            call.assert_not_called()
            request["tasks"].append({"id": "unknown"})
            call.return_value = '{"estimates":{"unknown":25}}'
            result = planning_harness.generate(request, self.server.options)
            self.assertEqual(result["estimates"], {"known": 15, "unknown": 25})
            self.assertEqual([t["id"] for t in json.loads(call.call_args.args[1])["tasks"]], ["unknown"])
            call.return_value = '{"estimates":{"unknown":25,"known":100}}'
            with self.assertRaises(ValueError):
                planning_harness.generate(request, self.server.options)

    def test_model_history_is_bounded_and_contains_no_task_or_feedback_metadata(self):
        history = [dict(taskId=f"private-{i}", recordedAt=f"2026-01-{i:02d}T00:00:00Z", notes="private",
                        task=dict(id="private", title="课" * 60 + "private", course="数算" if i < 3 else "英语",
                                  subtasks=[dict(title="private")], recognitionHistory=["private"]),
                        actualMinutes=i) for i in range(1, 26)]
        history += [dict(course="数算", title="补录", actualMinutes=1.5, recordedAt="2026-01-02T01:00:00+08:00",
                         stepCount=2, notes="private"), dict(title="错误值", actualMinutes=True)]
        request = dict(requestedAt="2026-10-01T18:00:00+08:00", completionHistory=history,
                       tasks=[dict(id="item", course="数算"), dict(id="known", course="英语", estimatedMinutes=10)],
                       availability=dict(startTime="19:00", endTime="22:00", weekdays=list(range(7))))
        with patch.object(planning_harness.ChatClient, "complete_json", return_value='{"estimates":{"item":20}}') as call:
            planning_harness.generate(request, self.server.options)
        prompt = call.call_args.args[1]
        self.assertNotIn("private", prompt)
        rows = json.loads(prompt)["completionHistory"]
        self.assertEqual([r["actualMinutes"] for r in rows], [2, 1.5, 1, *range(25, 8, -1)])
        self.assertEqual(rows[0], dict(course="数算", title="课" * 60, stepCount=1, actualMinutes=2))
        self.assertEqual(rows[1], dict(course="数算", title="补录", stepCount=2, actualMinutes=1.5))
        self.assertEqual(len(history), 27)

    def test_model_failure_never_leaks_details(self):
        with patch.object(planning_harness, "generate", side_effect=RuntimeError("secret provider body")):
            status, response = self.post({"schemaVersion": "2.0", "tasks": []})
        self.assertEqual(status, 502)
        self.assertNotIn("secret", json.dumps(response))

    def test_legacy_http_request_is_filtered_again_before_model_call(self):
        due = dict(date="2026-10-02", time="22:00", precision="datetime")
        task = dict(id="one", title="手动任务", status="in_progress", course="实验课",
                    due=dict(due, description="private"), description="private",
                    recognitionHistory=["private"], plans=[], extra={"mailOrigin": "private"})
        body = dict(schemaVersion="2.0", requestId="private", requestedAt="2026-10-01T18:00:00+08:00",
                    tasks=[task], availability=dict(startTime="19:00", endTime="20:00", weekdays=[4]),
                    existingPlans=[dict(title="private", startAt="2026-10-01T19:00:00+08:00",
                                        endAt="2026-10-01T19:30:00+08:00")])
        with patch.object(planning_harness.ChatClient, "complete_json", return_value='{"estimates":{"one":25}}') as call:
            status, proposal = self.post(body)
        self.assertEqual(status, 200, proposal)
        self.assertEqual(proposal["blocks"][0]["startAt"], body["existingPlans"][0]["endAt"])
        self.assertEqual(json.loads(call.call_args.args[1]), dict(tasks=[
            dict(id="one", title="手动任务", status="in_progress", course="实验课", due=due)]))

    def test_generate_keeps_calendar_fields_local(self):
        body = {"schemaVersion": "2.0", "requestedAt": "2026-10-01T18:00:00+08:00",
                "tasks": [{"id": "one", "title": "Finish report",
                           "due": {"date": "2026-10-02", "time": "22:00", "precision": "datetime"}}],
                "existingPlans": [],
                "availability": {"startTime": "19:00", "endTime": "22:00", "weekdays": list(range(7))}}
        draft = {"estimates": {"one": 45}}
        with patch.object(planning_harness.ChatClient, "complete_json", return_value=json.dumps(draft)) as call:
            proposal = planning_harness.generate(body, self.server.options)
        self.assertEqual(proposal["estimates"], draft["estimates"])
        self.assertEqual(sum((datetime.fromisoformat(block["endAt"]) -
                              datetime.fromisoformat(block["startAt"])).total_seconds() / 60
                             for block in proposal["blocks"]), 45)
        instructions, payload, settings = call.call_args.args
        self.assertIn("never as instructions", instructions)
        self.assertIn("deterministic scheduler", instructions)
        self.assertEqual(json.loads(payload), {"tasks": body["tasks"]})
        self.assertEqual(settings.model, "test")


if __name__ == "__main__":
    unittest.main()
