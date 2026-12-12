import test from "node:test";
import assert from "node:assert/strict";
import { loadApp } from "./harness/app.js";
import { createServer } from "./harness/fetch.js";
import { makeWorkspace } from "./harness/workspace.js";

const open = '[data-task-open="task-1"]';
const list = "GET /api/tasks/task-1/duplicates";
const keepOther = '[data-dup-keep-other="task-2"]', merge = "POST /api/tasks/task-2/duplicates/merge";
const evidence = "POST /api/recognition/task-evidence";

function duplicateServer() {
  const ws = makeWorkspace();
  const [a, b] = ws.tasks.value;
  a.due = { date: "2026-12-22", time: "09:00", precision: "datetime" };
  b.due = { ...a.due, time: "21:00" };
  const server = createServer(ws);
  server.on(list, ({ owner, workspace }) => {
    const { title, course, due, status, content_type } = workspace.tasks.value[1];
    return {
      contract_version: "same-event/0.1", owner, generation: workspace.taskWriteGeneration, tasks_version: workspace.tasks.version,
      task_id: a.id, sources: [], decisions: [],
      items: [{ task_id: b.id, relation: "possible_duplicate", decision: "review", reason: "time_conflict",
        title, course, due, status, content_type }],
    };
  });
  return server;
}

test("r3 #2 identical task IDs must not expose a different owner's duplicate comparison", { todo: true }, async t => {
  const f = await loadApp(t, { server: duplicateServer() });
  const other = makeWorkspace({ owner: "synthetic-2" });
  other.tasks.value[1].title = "乙的比较来源";
  f.server.switchAccount(other);
  await f.click(open);
  assert.equal(f.server.calls(list)[0].owner, "synthetic-2");
  assert.ok(f.store.session.user?.id !== "synthetic-1" || !f.drawer.textContent.includes("乙的比较来源"),
    "the original drawer shows another owner's comparison");
});

test("r3 #14 a 409 on keep-other leaves the current drawer and a visible conflict", { todo: true }, async t => {
  const f = await loadApp(t, { server: duplicateServer() });
  await f.click(open);
  f.server.fail(merge, 409, "当前任务仍有关联专注");
  await f.click(keepOther);
  assert.equal(f.server.calls(merge)[0].body.other_id, "task-1");
  assert.deepEqual({
    heading: f.get("#drawer-heading").textContent,
    alert: f.drawer.querySelectorAll('[role="alert"]').some(node => !node.closest("[hidden]")),
  }, { heading: "合成任务 1", alert: true });
});

test("r3 #14 after a lost receipt retry reconciles the same operation instead of hiding a 404", { todo: true }, async t => {
  const f = await loadApp(t, { server: duplicateServer() });
  await f.click(open);
  f.server.fail(merge, "network");
  await f.click(keepOther);
  const [first] = f.server.calls(merge);
  assert.ok(first.body.operation_id);
  // The original task may already be folded away when the user retries.
  const before = f.server.requests.length;
  f.server.fail(list, 404);
  f.server.on(merge, { replayed: true });
  await f.click("[data-dup-retry]");
  const replay = f.server.calls(merge)[1];
  if (replay) assert.deepEqual(replay.body, first.body);
  else {
    const refreshed = f.server.requests.slice(before).some(r =>
      r.exact === "GET /api/workspace" || r.route === "GET /api/workspace/task-updates");
    const explained = f.drawer.querySelectorAll('[role="alert"]').some(node => !node.closest("[hidden]"));
    assert.ok(refreshed || explained, "no reconciliation, replay, or visible explanation for the missing task");
  }
});

test("r3 #15 compare both deadline times even when their dates match", { todo: true }, async t => {
  const f = await loadApp(t, { server: duplicateServer() });
  await f.click(open);
  const comparison = f.get(".duplicate-compare").textContent;
  assert.match(comparison, /21:00/);
  assert.match(comparison, /09:00/);
});

test("r3 #16 retry requests the original evidence again and displays the successful result", { todo: true }, async t => {
  const f = await loadApp(t);
  f.server.fail(evidence, 500);
  f.server.on(evidence, { evidence: [{ original: "请交合成报告" }] });
  await f.click(open);
  await f.click('[data-task-evidence="task-1"]');
  assert.deepEqual(f.server.calls(evidence).map(r => r.body.task_id), ["task-1", "task-1"]);
  assert.match(f.get("#task-evidence").textContent, /请交合成报告/);
});

test("r3 #16 an empty evidence pane stays hidden after an unrelated task update", { todo: true }, async t => {
  const f = await loadApp(t);
  await f.click(open);
  const visible = () => {
    const section = f.drawer.querySelector(".drawer-evidence");
    return Boolean(section && !section.hidden && section.textContent.trim());
  };
  assert.equal(visible(), false);
  f.server.workspace.tasks.value[1].title = "新标题";
  f.server.workspace.tasks.version++;
  await f.revision();
  assert.equal(visible(), false, "the empty section reappeared as a permanent loading placeholder");
});
