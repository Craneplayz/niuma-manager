import test from "node:test";
import assert from "node:assert/strict";
import { makeWorkspace } from "./harness/workspace.js";

test("workspace counts, relations and nested records are reproducible and independent", () => {
  const options = { tasks: 1000, notices: 50, steps: 2, plans: 2, timetables: 2, feedback: 3 };
  const { tasks: { value }, timetable, feedback } = makeWorkspace(options);
  assert.equal(new Set(value.map(t => t.id)).size, 1050);
  assert.equal(value.filter(t => t.content_type === "notice" && t.planningExcluded).length, 50);
  assert.equal(feedback.value.length, 3);
  assert.equal(feedback.value[2].taskId, value[2].id);
  assert.equal(value[2].status, "completed");
  assert.equal(value[3].status, "not_started");
  assert.equal(value[999].plans[1].stepId, value[999].subtasks[1].id);
  assert.deepEqual(value[999].subtasks[1].dependsOn, [value[999].subtasks[0].id]);
  timetable.value[0].meetings[0].title = "changed";
  assert.notEqual(timetable.value[1].meetings[0].title, "changed");
  assert.notEqual(makeWorkspace({ timetables: 1 }).timetable.value[0].meetings[0].title, "changed");
  assert.deepEqual(makeWorkspace({ tasks: 0 }).tasks.value, []);
  assert.throws(() => makeWorkspace({ tasks: 0, feedback: 1 }), RangeError);
});

test("edge fixtures keep malformed historical values intact", () => {
  const { tasks: { value } } = makeWorkspace({ tasks: 0, edges: true });
  const byId = Object.fromEntries(value.map(task => [task.id, task]));
  assert.deepEqual(byId["null-step"].subtasks, [null]);
  assert.equal(byId["bad-dependency"].subtasks[0].dependsOn, "s0");
  assert.ok(!("endAt" in byId.legacy.plans[0]));
  const [night] = byId.overnight.plans;
  assert.notEqual(night.startAt.slice(0, 10), night.endAt.slice(0, 10));
  assert.ok(byId.event.eventAt && !byId.event.due);
});
