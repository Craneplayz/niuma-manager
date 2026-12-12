import assert from "node:assert/strict";
import test from "node:test";
import { loadApp } from "./harness/app.js";
import { createServer } from "./harness/fetch.js";
import { makeWorkspace } from "./harness/workspace.js";

test("the real drawer edits a task through the save queue and background revision reader", async t => {
  const f = await loadApp(t);
  await f.click('[data-task-open="task-1"]');
  assert.equal(f.drawer.open, true);
  await f.click('[data-action="drawer-edit"]');
  await f.input('#task-edit-form [name="title"]', "草稿 & 新标题");
  await f.submit("#task-edit-form");
  assert.equal(f.drawer.open, false);
  assert.equal(f.server.calls("PUT /api/tasks/delta")[0].body.changes[0].title, "草稿 & 新标题");
  f.server.workspace.tasks.value[0].title = "另一处保存";
  f.server.workspace.tasks.version++;
  await f.revision();
  assert.equal(f.store.taskWriteGuard().version, 3);
  assert.match(f.app.textContent, /另一处保存/);
});

test("a response for another account is refused and the page reloads as the account now signed in", async t => {
  const f = await loadApp(t);
  const epoch = f.store.accountVersion();
  f.server.switchAccount(makeWorkspace({ owner: "synthetic-2" }));
  await assert.rejects(f.store.api("/api/workspace?panel=preferences"), error => error.code === "account_changed");
  await f.settle?.();
  for (let i = 0; i < 20 && f.store.session.user?.id !== "synthetic-2"; i++) await new Promise(resolve => setTimeout(resolve, 5));
  assert.equal(f.store.session.user?.id, "synthetic-2");
  assert.ok(f.store.accountVersion() > epoch);
});

test("modal controls, radio selection, close events and disabled buttons use the live rendered nodes", async t => {
  const f = await loadApp(t);
  f.server.workspace.tasks.value[0].plans = makeWorkspace({ plans: 1 }).tasks.value[0].plans;
  f.server.workspace.tasks.version++;
  await f.revision();
  await f.click('[data-task-view="calendar"]');
  await f.click('[data-action="planner-open"]');
  const modal = f.get(".planner-dialog[open]");
  await f.change('[name="planner-scope"][value="all"]');
  assert.equal(modal.querySelector('[name="planner-scope"]:checked').value, "all");
  const gate = f.server.hold("POST /api/planning/proposals", { blocks: [] });
  await f.click("[data-planner-generate]");
  assert.equal((await gate.received).body.replan, true);
  assert.equal(f.get("[data-planner-generate]").disabled, true);
  gate.release();
  await f.settle();
  assert.equal(f.get("[data-planner-apply]").disabled, true);
  let closed = 0;
  modal.addEventListener("close", () => closed++);
  await f.click("[data-planner-close]");
  assert.equal(closed, 1);
  assert.equal(modal.open, false);
});

test("real drawer patches preserve evidence while another task changes", async t => {
  const f = await loadApp(t);
  f.server.on("POST /api/recognition/task-evidence", { evidence: [{ original: "合成原文" }] });
  await f.click('[data-task-open="task-1"]');
  const pane = f.get("#task-evidence");
  assert.match(pane.textContent, /合成原文/);
  f.server.workspace.tasks.value[1].title = "后台修改";
  f.server.workspace.tasks.version++;
  await f.revision();
  assert.ok(f.get("#task-evidence") === pane);
  assert.match(pane.textContent, /合成原文/);
  assert.equal(f.server.calls("POST /api/recognition/task-evidence").length, 1);
});

test("startup 401 resolves to the signed-out app without requiring a session-ready event", async t => {
  const server = createServer();
  server.fail("GET /api/auth/me", 401);
  const f = await loadApp(t, { server });
  assert.equal(f.store.session.user, null);
  assert.match(f.app.textContent, /登录/);
  assert.equal(server.calls("GET /api/workspace").length, 1);
  assert.doesNotMatch(f.app.textContent, /合成任务 1/);
  assert.deepEqual(f.store.readProjectedStore().tasks, []);
});

test("injected 500 can leave a failed task operation at the end of a case", async t => {
  const f = await loadApp(t);
  f.server.fail("PUT /api/tasks/delta", 500);
  await f.click('[data-task-complete="task-1"]');
  assert.equal(f.store.session.sync, "error");
  assert.equal(f.store.session.failure.status, 500);
  assert.equal(f.server.workspace.tasks.value[0].status, "not_started");
});

test("another case with the same synthetic owner starts with a clean task journal", async t => {
  const f = await loadApp(t);
  assert.equal(f.store.session.sync, "saved");
  assert.equal(f.server.calls("POST /api/tasks/reconcile").length, 0);
  assert.equal(f.store.readSavedTasks()[0].status, "todo");
});

test("a slow receipt does not delay three checkmarks or undo, or reload preferences", async t => {
  const server = createServer(makeWorkspace({ tasks: 3, ask: true }));
  const f = await loadApp(t, { server });
  const gate = server.hold("PUT /api/tasks/delta");
  const writes = [];
  try {
    for (const id of [1, 2, 3]) {
      writes.push(f.click('[data-task-complete="task-' + id + '"]'));
      for (let n = 0; n < 40 && f.doc.querySelector('[data-task-id="task-' + id + '"]'); n++) await f.settle();
      assert.equal(Boolean(f.doc.querySelector('[data-task-id="task-' + id + '"]')), false);
    }
    assert.equal(server.calls("PUT /api/tasks/delta").length, 1);
    assert.equal(server.calls("GET /api/workspace?panel=preferences").length, 0);
    assert.equal(server.calls("GET /api/completion-minutes").length, 0);
    assert.equal(f.doc.querySelector("[data-completion-form]"), null);
    assert.match(f.get("#toast-extra").textContent, /记录用时/);
    writes.push(f.click("#toast-undo"));
    for (let n = 0; n < 40 && !f.doc.querySelector('[data-task-id="task-3"]'); n++) await f.settle();
    assert.ok(f.get('[data-task-id="task-3"]'));
  } finally { gate.release(); await Promise.all(writes); }
  assert.deepEqual(server.workspace.tasks.value.map(task => task.status), ["completed", "completed", "not_started"]);
});

test("a rejected checkmark reappears, while the original operation remains retryable", async t => {
  const f = await loadApp(t);
  f.server.fail("PUT /api/tasks/delta", 503);
  await f.click('[data-task-complete="task-1"]');
  assert.ok(f.get('[data-task-id="task-1"]'));
  assert.ok(f.get('[data-action="retry-save"]'));
  assert.equal(f.store.session.sync, "error");
  assert.equal(f.server.workspace.tasks.version, 1);
});

test("cold start overlaps both authenticated reads and renders before optional requests resolve", async t => {
  const server = createServer();
  const auth = server.hold("GET /api/auth/me");
  const optional = ["GET /api/version", "POST /api/usage/visit"].map(key => server.hold(key));
  const loading = loadApp(t, { server });
  try {
    await auth.received;
    assert.equal(server.calls("GET /api/workspace").length, 1);
    auth.release();
    const f = await loading;
    assert.ok(f.get('[data-task-id="task-1"]'));
  } finally {
    auth.release();
    for (const gate of optional) gate.release();
  }
});

test("read and unread previews on a notice never ask for task minutes", async t => {
  const server = createServer(makeWorkspace({ notices: 1, ask: true }));
  const f = await loadApp(t, { server }), gate = server.hold("PUT /api/tasks/delta");
  const row = '[data-task-id="notice-1"]';
  const reading = f.click('[data-task-complete="notice-1"]');
  try {
    await gate.received;
    assert.equal(f.doc.querySelector(row), null);
    assert.match(f.get("#toast").textContent, /已阅读/);
    const undoing = f.click("#toast-undo");
    for (let i = 0; i < 40 && !f.doc.querySelector(row); i++) await f.settle();
    assert.ok(f.get(row));
    assert.equal(f.doc.querySelector("[data-completion-form]"), null);
    gate.release();
    await undoing;
  } finally { gate.release(); await reading; }
  assert.equal(server.calls("GET /api/completion-minutes").length, 0);
  assert.equal(server.workspace.tasks.value.at(-1).status, "not_started");
});
