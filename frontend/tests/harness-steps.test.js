import assert from "node:assert/strict";
import test from "node:test";
import { loadApp } from "./harness/app.js";
import { createServer, guard } from "./harness/fetch.js";
import { example, makeWorkspace } from "./harness/workspace.js";
import { stepsMarkup } from "../src/task-steps.js";

const propose = "POST /api/decomposition/proposals", apply = "POST /api/decomposition/apply";
const start = "[data-steps-start]", save = "[data-steps-apply]", extra = '[name="steps-extra"]';
const question = '[name="qtext-progress"]', choice = '[name="q-progress"][value="已有初稿"]';

async function stepsApp(t, kind = "ready") {
  const samples = example("task-decomposition/examples-v0.2");
  const ws = makeWorkspace();
  if (kind === "no_split_replan") ws.tasks.value[0] = samples.before;
  const server = createServer(ws);
  server.on(propose, ({ body, workspace }) => {
    const key = body.conversation.length ? "ready" : kind;
    return { ...samples[key].response, ...guard(workspace), taskId: body.taskId };
  });
  server.on(apply, ({ workspace }) => ({ version: ++workspace.tasks.version, value: workspace.tasks.value }));
  const f = await loadApp(t, { server });
  await f.click('[data-task-open="' + ws.tasks.value[0].id + '"]');
  return f;
}

async function redraw(f) {
  const { tasks } = f.server.workspace;
  tasks.value[1].title = "另一项任务已更新";
  tasks.version++;
  await f.revision();
  assert.equal(f.store.taskWriteGuard().version, tasks.version);
}

test("an older done task stays read-only in the drawer until reopened", async t => {
  const ws = makeWorkspace({ tasks: 1, steps: 1 });
  const task = ws.tasks.value[0];
  task.status = "done";
  task.completedAt = "2026-10-24";
  const f = await loadApp(t, { server: createServer(ws) });
  await f.click('[data-nav="done"]');
  await f.click('[data-task-open="' + task.id + '"]');
  assert.equal(f.doc.querySelector(start), null);
  assert.equal(f.get("[data-step-toggle]").disabled, true);
  assert.equal(f.server.calls(propose).length, 0);
});

test("answering a contract clarification passes the choice and typed explanation to the next proposal", async t => {
  const f = await stepsApp(t, "clarification");
  await f.click(start);
  await f.change(choice);
  await f.input(question, "只剩附录");
  await f.click("[data-steps-answer]");
  const { conversation } = f.server.calls(propose)[1].body;
  assert.deepEqual(conversation.at(-1), { role: "user", content: "目前完成到哪一步？ 已有初稿；只剩附录" });
  assert.ok(f.doc.querySelector(save));
});

for (const kind of ["no_split", "no_split_replan"]) {
  test("contract " + kind + " only offers replacement when there are unfinished steps", async t => {
    const f = await stepsApp(t, kind);
    await f.click(start);
    if (kind === "no_split") {
      assert.match(f.get("#task-steps").textContent, /不需要拆分/);
      assert.equal(Boolean(f.doc.querySelector(save)), false);
    } else {
      assert.match(f.get(".steps-replace").textContent, /修改报告/);
      await f.click(save);
      assert.deepEqual(f.server.calls(apply)[0].body.replaceStepIds, ["old"]);
    }
  });
}

test("r3 #8 saved steps with a failed refresh need a visible receipt, not another apply", async t => {
  const f = await stepsApp(t);
  await f.click(start);
  f.server.once(apply, ({ workspace }) => ({ version: ++workspace.tasks.version }));
  f.server.fail("GET /api/workspace", 500);
  await f.click(save);
  assert.equal(f.server.workspace.tasks.version, 2);
  assert.equal(f.server.calls(apply).length, 1);
  const visible = f.drawer.textContent + f.get("#toast").textContent;
  assert.ok(/已保存|保存成功/.test(visible) && /刷新|重新读取/.test(visible), "no visible saved-but-refresh-failed message");
  assert.ok(!f.doc.querySelector(save) || f.get(save).disabled);
});

test("a lost save response reloads committed steps without applying the proposal twice", async t => {
  const f = await stepsApp(t);
  await f.click(start);
  f.server.once(apply, ({ workspace }) => {
    workspace.tasks.version++;
    workspace.tasks.value[0].subtasks = [{ id: "saved", title: "核对实验数据", status: "pending", estimatedMinutes: 10 }];
    throw new TypeError("response lost");
  });
  await f.click(save);
  assert.equal(f.store.taskWriteGuard().version, 2);
  assert.match(f.get("#task-steps").textContent, /核对实验数据/);
  assert.match(f.get("#task-steps").textContent, /已重新读取/);
  assert.ok(f.doc.querySelector("#task-steps [data-error-feedback]"));
  assert.equal(f.server.calls(apply).length, 1);
  assert.equal(f.server.calls(propose).length, 1);
  assert.equal(f.doc.querySelector(save), null);
});

test("a gateway timeout before any commit reads the original task without claiming success", async t => {
  const f = await stepsApp(t);
  await f.click(start);
  const reads = f.server.calls("GET /api/workspace").length;
  f.server.fail(apply, 504);
  await f.click(save);
  assert.equal(f.server.calls("GET /api/workspace").length, reads + 1);
  assert.equal(f.store.taskWriteGuard().version, 1);
  assert.match(f.get("#task-steps").textContent, /已重新读取/);
  assert.doesNotMatch(f.get("#task-steps").textContent, /已保存|保存成功/);
  assert.equal(f.server.calls(apply).length, 1);
});

test("a delayed read after a lost response does not clear another task's open proposal", async t => {
  const f = await stepsApp(t);
  await f.click(start);
  f.server.fail(apply, "network");
  const read = f.server.hold("GET /api/workspace");
  const saving = f.click(save);
  await read.received;
  try {
    await f.click('[data-action="drawer-close"]');
    await f.click('[data-task-open="task-2"]');
    await f.click(start);
  } finally { read.release(); }
  await saving;
  assert.equal(f.get("#drawer-heading").textContent, "合成任务 2");
  assert.ok(f.doc.querySelector(save));
  assert.doesNotMatch(f.get("#task-steps").textContent, /未收到保存结果/);
  assert.equal(f.server.calls(apply).length, 1);
});

test("an inconclusive save and failed read never claim a write succeeded or offer another apply", async t => {
  const f = await stepsApp(t);
  await f.click(start);
  f.server.fail(apply, 502);
  f.server.fail("GET /api/workspace", 503);
  await f.click(save);
  const visible = f.get("#task-steps").textContent;
  assert.match(visible, /无法确认.*保存.*刷新/);
  assert.doesNotMatch(visible, /步骤没有更新|步骤已保存|已重新读取/);
  assert.ok(f.doc.querySelector("#task-steps [data-error-feedback]"));
  assert.equal(f.doc.querySelector(save), null);
  assert.equal(f.server.calls(apply).length, 1);
});

test("r3 #9 a drawer redraw keeps both an answer choice and the typed clarification", async t => {
  const f = await stepsApp(t, "clarification");
  await f.click(start);
  await f.change(choice);
  await f.input(question, "已写完实验部分");
  assert.ok(f.get(choice).checked);
  await redraw(f);
  assert.deepEqual([f.get(choice).checked, f.get(question).value], [true, "已写完实验部分"]);
});

test("r3 #9 a background update preserves an unsent refinement", async t => {
  const f = await stepsApp(t);
  await f.click(start);
  await f.input(extra, "还差插图");
  await redraw(f);
  assert.equal(f.get(extra).value, "还差插图");
});

test("r3 #9 a redraw during apply does not submit the same proposal twice", async t => {
  const f = await stepsApp(t);
  await f.click(start);
  const gate = f.server.hold(apply, { value: f.server.workspace.tasks.value, version: 2 });
  const saving = f.click(save);
  await gate.received;
  // A conditional read must wait for the write. A real parent redraw can still occur.
  await f.revision();
  assert.equal(f.store.taskWriteGuard().version, 1);
  await f.win.emit("niuma:bulk-saved", { detail: { state: f.store.readProjectedStore() } });
  const second = f.doc.querySelector(save);
  const again = second && !second.disabled ? f.click(second) : null;
  gate.release();
  await Promise.all([saving, again]);
  assert.deepEqual(f.server.calls(apply).map(r => r.body.requestId), ["synthetic-proposal"]);
});

test("r3 #9 A's late save cannot discard B's preview", async t => {
  const f = await stepsApp(t);
  await f.click(start);
  const gate = f.server.hold(apply);
  const saving = f.click(save);
  await gate.received;
  let preview;
  try {
    await f.click('[data-action="drawer-close"]');
    await f.click('[data-task-open="task-2"]');
    preview = f.click(start);
    await f.settle();
    assert.equal(f.server.calls(propose).length, 1);
    assert.ok(f.doc.querySelector("[data-steps-cancel]"));
  } finally { gate.release(); }
  await Promise.all([saving, preview]);
  assert.equal(f.server.calls(propose)[1].body.version, 2);
  assert.equal(f.get("#drawer-heading").textContent, "合成任务 2");
  assert.ok(f.doc.querySelector(save), "B's pending preview disappeared");
});

test("r3 #10 a decomposition conflict refreshes before manual retry", async t => {
  const f = await stepsApp(t);
  f.server.workspace.tasks.version++;
  f.server.fail(propose, 409);
  await f.click(start);
  assert.equal(f.server.calls(propose).length, 1, "do not automatically ask for another proposal");
  await f.click("[data-steps-retry]");
  assert.deepEqual(f.server.calls(propose).map(r => r.body.version), [1, 2]);
});

test("r3 #23 keyboard focus moves into the new clarification after the trigger is removed", async t => {
  const f = await stepsApp(t, "clarification");
  await f.click(start);
  assert.ok(f.doc.querySelector(question));
  assert.ok(f.get("#task-steps").contains(f.doc.activeElement), "focus left the steps panel");
});

for (const id of ["null-step", "bad-dependency"]) {
  test("r3 #24 malformed history still allows task details and editing: " + id, async t => {
    const ws = makeWorkspace({ tasks: 0, edges: true });
    const f = await loadApp(t, { server: createServer(ws) });
    const task = f.store.readSavedTasks().find(row => row.id === id);
    assert.doesNotThrow(() => stepsMarkup(task, String));
    await f.click('[data-task-open="' + id + '"]');
    assert.equal(f.drawer.open, true);
    assert.equal(f.get("#drawer-heading").textContent, task.title);
    assert.equal(f.drawer.querySelectorAll("[data-step-toggle]").filter(node => !node.disabled).length, 0);
    await f.click('[data-action="drawer-edit"]');
    assert.equal(f.get('#task-edit-form [name="title"]').value, task.title);
    assert.equal(f.server.calls("PUT /api/tasks/delta").length, 0);
  });
}

test("two linked steps update while the first response is pending and use consecutive server versions", async t => {
  const server = createServer(makeWorkspace({ steps: 2 })), key = "POST /api/decomposition/steps/status";
  const f = await loadApp(t, { server });
  await f.click('[data-task-open="task-1"]');
  server.on(key, ({ body, workspace }) => {
    const { tasks } = workspace;
    tasks.value[0].subtasks.find(step => step.id === body.stepId).status = body.status;
    return { version: ++tasks.version, value: tasks.value };
  });
  const held = server.hold(key), first = '[data-step-toggle="s1"]', second = '[data-step-toggle="s2"]';
  try {
    assert.equal(f.get(second).disabled, true);
    await f.change(first, true);
    await held.received;
    assert.equal(f.get(first).checked, true);
    assert.equal(f.get(second).disabled, false);
    await f.change(second, true);
    assert.equal(f.get(second).checked, true);
    assert.equal(f.get(first).disabled, true);
    assert.equal(server.calls(key).length, 1);
  } finally { held.release(); await f.store.flushStore(); }
  assert.deepEqual(server.calls(key).map(call => call.body.version), [1, 2]);
  assert.equal(server.calls("GET /api/workspace").length, 1);
  assert.equal(f.get(second).checked, true);
});

test("a rejected step restores both the checkbox and the dependency lock with guidance", async t => {
  const server = createServer(makeWorkspace({ steps: 2 })), key = "POST /api/decomposition/steps/status";
  const f = await loadApp(t, { server });
  await f.click('[data-task-open="task-1"]');
  const gate = server.hold(key, Response.json({ error: "合成失败" }, { status: 503 }));
  try {
    await f.change('[data-step-toggle="s1"]', true);
    assert.equal(f.get('[data-step-toggle="s2"]').disabled, false);
  } finally { gate.release(); await f.store.flushStore(); await f.settle(); }
  assert.equal(f.get('[data-step-toggle="s1"]').checked, false);
  assert.equal(f.get('[data-step-toggle="s2"]').disabled, true);
  assert.match(f.drawer.textContent, /步骤没有更新/);
});

test("cancelling a preview queued behind a pending save never starts the model", async t => {
  const f = await stepsApp(t);
  const status = "POST /api/decomposition/steps/status";
  const gate = f.server.hold(status, { version: 2, value: f.server.workspace.tasks.value });
  const writing = f.store.saveStoredStep("task-2", "s1", "completed");
  await gate.received;
  const request = f.click(start);
  await f.settle();
  try { await f.click("[data-steps-cancel]"); }
  finally { gate.release(); }
  await Promise.all([writing, request]);
  assert.equal(f.server.calls(propose).length, 0);
});

test("another edit cannot upgrade the pinned version of an earlier plan", async t => {
  const f = await stepsApp(t);
  await f.click(start);
  await redraw(f);
  f.server.fail(apply, 409);
  await f.click(save);
  assert.deepEqual(f.server.calls(apply).map(call => call.body.version), [1]);
  assert.equal(f.store.taskWriteGuard().version, 2);
  assert.equal(f.server.calls(propose).length, 1);
  assert.equal(Boolean(f.doc.querySelector(save)), false);
});
