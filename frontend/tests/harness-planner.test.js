import test from "node:test";
import assert from "node:assert/strict";
import { loadApp } from "./harness/app.js";
import { createServer, guard } from "./harness/fetch.js";
import { example, makeWorkspace } from "./harness/workspace.js";

const propose = "POST /api/planning/proposals", apply = "POST /api/planning/apply";
const open = '[data-action="planner-open"]', generate = "[data-planner-generate]", adopt = "[data-planner-apply]";
const all = '[name="planner-scope"][value="all"]', fresh = '[name="planner-scope"][value="new"]';

async function planner(t) {
  const ws = makeWorkspace({ plans: 1 });
  ws.tasks.value[1].plans = [];
  ws.tasks.value[1].estimatedMinutes = 180;
  const server = createServer(ws);
  const sample = example("task-planning/api-examples").partialResponse;
  server.on(propose, ({ body, workspace }) => {
    const task = workspace.tasks.value[body.replan ? 0 : 1];
    const taskId = task.id;
    return {
      ...sample, ...guard(workspace), timetableVersion: workspace.timetable.version,
      requestId: body.replan ? "replace" : "new", replannedTaskIds: body.replan ? [taskId] : [],
      blocks: [{ ...sample.blocks[0], taskId, title: task.title,
        startAt: "2026-12-15T19:00:00+08:00", endAt: "2026-12-15T19:30:00+08:00" }],
      estimates: { [taskId]: 180 }, priorityOrder: [], warnings: [],
      shortfalls: [{ taskId, reason: "insufficient_time", missingMinutes: 150 }],
    };
  });
  server.on(apply, ({ workspace }) => ({ value: workspace.tasks.value, version: ++workspace.tasks.version }));
  const f = await loadApp(t, { server, url: "/?view=calendar" });
  await f.click(open);
  return f;
}

test("r3 #4 switching back to new tasks discards an in-flight full replan", async t => {
  const f = await planner(t);
  await f.change(all);
  const gate = f.server.hold(propose);
  await f.click(generate);
  assert.equal((await gate.received).body.replan, true);
  const locked = f.get(fresh).disabled;
  if (!locked) await f.change(fresh);
  gate.release();
  await f.settle();
  if (locked) return assert.ok(f.get(all).checked, "scope must stay pinned if locked");
  assert.ok(f.get(fresh).checked, "keep the student's most recent choice");
  const button = f.doc.querySelector(adopt);
  if (button && !button.disabled) await f.click(button);
  assert.deepEqual(f.server.calls(apply).map(r => r.body.requestId), [], "new tasks must never adopt replace");
});

test("r3 #4 no second generation while adopting a proposal", async t => {
  const f = await planner(t);
  await f.click(generate);
  const gate = f.server.hold(apply);
  await f.click(adopt);
  await gate.received;
  const button = f.doc.querySelector(generate);
  if (button && !button.disabled) await f.click(button);
  gate.release();
  await f.settle();
  assert.equal(f.server.calls(propose).length, 1, "regeneration sent while apply was pending");
});

test("r3 #4 a completed adoption cannot close a later planner visit", async t => {
  const f = await planner(t);
  await f.click(generate);
  const gate = f.server.hold(apply);
  await f.click(adopt);
  await gate.received;
  await f.click("[data-planner-close]");
  await f.click(open);
  const reopened = f.get("#planner-title").closest("dialog");
  assert.equal(reopened.open, true);
  gate.release();
  await f.settle();
  assert.equal(reopened.open, true, "an old receipt closed the new visit");
});

test("r3 #6 changing the local session dismisses a private planning preview", async t => {
  const f = await planner(t);
  await f.click(generate);
  const modal = f.get(".planner-dialog[open]");
  assert.match(modal.textContent, /合成任务 2/);
  f.server.switchAccount(makeWorkspace({ owner: "synthetic-2", tasks: 0 }));
  await f.store.refreshStore();
  assert.equal(f.store.session.user.id, "synthetic-2");
  assert.equal(modal.open, false, "planner remained open after reset");
  assert.doesNotMatch(modal.textContent, /合成任务 2/);
});

test("r3 #8 adoption followed by a failed refresh reports success where the student can see it", async t => {
  const f = await planner(t);
  await f.click(generate);
  // An older provider can acknowledge a write without returning a usable list.
  f.server.on(apply, ({ workspace }) => ({ version: ++workspace.tasks.version }));
  f.server.fail("GET /api/workspace", 500);
  await f.click(adopt);
  assert.equal(f.server.calls(apply).length, 1);
  assert.equal(f.server.workspace.tasks.version, 2);
  const visible = f.doc.querySelectorAll("#toast.visible,dialog[open],#main [role=alert],#main [role=status]");
  assert.ok(visible.some(el => /已(?:保存|采纳|写入|安排)/.test(el.textContent) && /刷新|重新读取/.test(el.textContent)),
    "report the successful write and failed refresh outside any closed dialog");
  f.server.fail("GET /api/workspace", 500);
  await f.click("[data-planner-reload]");
  assert.ok(f.doc.querySelector("[data-planner-reload]"));
  assert.equal(Boolean(f.doc.querySelector(adopt)), false);
  await f.click("[data-planner-reload]");
  assert.equal(f.store.taskWriteGuard().version, 2);
  assert.equal(f.server.calls(apply).length, 1);
});

test("r3 #10 planner retries after 409 read the new version before generating again", async t => {
  const f = await planner(t);
  f.server.workspace.tasks.version++;
  f.server.fail(propose, 409);
  await f.click(generate);
  assert.equal(f.server.calls(propose).length, 1, "do not automatically regenerate");
  await f.click(generate);
  assert.deepEqual(f.server.calls(propose).map(r => r.body.version), [1, 2]);
});

test("r3 #17 preview counts the 30 scheduled minutes separately from 180 estimated and 150 missing", async t => {
  const f = await planner(t);
  await f.click(generate);
  assert.match(f.get(".planner-days").textContent, /19:00.19:30/);
  assert.match(f.get(".planner-shortfall").textContent, /2 小时 30 分钟|150 分钟/);
  assert.match(f.get(".planner-summary").textContent, /30\s*分钟/);
});

test("r3 #23 changing planner scope keeps keyboard focus on the active option", async t => {
  const f = await planner(t);
  await f.change(all);
  assert.ok(f.get(all).checked);
  assert.ok(f.doc.activeElement === f.get(all), "selected radio lost focus on repaint");
});

test("adopting a complete planning receipt updates the calendar without re-reading the account", async t => {
  const f = await planner(t);
  await f.click(generate);
  const reads = () => ["GET /api/auth/me", "GET /api/workspace"].map(key => f.server.calls(key).length);
  const before = reads();
  f.server.on(apply, ({ workspace }) => {
    workspace.tasks.value[1].plans = [{ id: "fresh", startAt: "2026-12-15T19:00:00+08:00", endAt: "2026-12-15T19:30:00+08:00" }];
    return { value: workspace.tasks.value, version: ++workspace.tasks.version };
  });
  await f.click(adopt);
  await f.settle();
  assert.equal(f.store.taskWriteGuard().version, 2);
  assert.equal(f.store.readSavedTasks()[1].plans[0].id, "fresh");
  assert.deepEqual(reads(), before);
});

test("a lock receipt updates the selected day once and does not reload the workspace", async t => {
  const server = createServer(makeWorkspace({ tasks: 1, plans: 1 }));
  const f = await loadApp(t, { server, url: "/?view=calendar&anchor=2026-12-14&date=2026-12-14" });
  const endpoint = "POST /api/planning/blocks/lock", button = '[data-study-block="block-1-1"]';
  const reads = server.calls("GET /api/workspace").length;
  server.on(endpoint, ({ body, workspace }) => {
    assert.equal(body.version, 1);
    workspace.tasks.value[0].plans[0].isLocked = body.isLocked;
    return { value: workspace.tasks.value, version: ++workspace.tasks.version };
  });
  const gate = server.hold(endpoint);
  const first = f.click(button);
  await gate.received;
  const second = f.click(button);
  await f.settle();
  gate.release();
  await Promise.all([first, second]);
  await f.store.flushStore();
  assert.equal(server.calls(endpoint).length, 1);
  assert.equal(f.get(button).getAttribute("aria-pressed"), "true");
  assert.equal(f.store.taskWriteGuard().version, 2);
  assert.equal(server.calls("GET /api/workspace").length, reads);
});

test("a preview stays on its original version when another task changes before adoption", async t => {
  const f = await planner(t);
  await f.click(generate);
  f.server.workspace.tasks.version++;
  await f.store.refreshStore();
  f.server.fail(apply, 409);
  await f.click(adopt);
  assert.deepEqual(f.server.calls(apply).map(call => call.body.version), [1]);
  assert.equal(f.store.taskWriteGuard().version, 2);
  await f.click(generate);
  assert.deepEqual(f.server.calls(propose).map(call => call.body.version), [1, 2]);
});

test("preview names the scheduled step and separates missing deadlines from unmet minutes", async t => {
  const f = await planner(t);
  f.server.workspace.tasks.value[1].subtasks = [{ id: "step", title: "核对参考文献", status: "pending" }];
  f.server.workspace.tasks.version++;
  await f.store.refreshStore();
  f.server.on(propose, ({ workspace }) => ({
    ...guard(workspace), requestId: "steps", replannedTaskIds: [],
    blocks: [{ taskId: "task-2", stepId: "step", title: "合成任务 2",
      startAt: "2026-12-15T19:00:00+08:00", endAt: "2026-12-15T19:20:00+08:00" }],
    shortfalls: [{ taskId: "task-1", reason: "no_deadline", missingMinutes: 50 }],
  }));
  await f.click(generate);
  assert.match(f.get(".planner-days").textContent, /核对参考文献.*合成任务 2/);
  assert.match(f.get(".planner-shortfall").textContent, /没有截止日期/);
  assert.doesNotMatch(f.get(".planner-summary").textContent, /截止前还差/);
});
