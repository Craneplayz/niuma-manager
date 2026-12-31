import test from "node:test";
import assert from "node:assert/strict";
import { loadApp } from "./harness/app.js";
import { createServer } from "./harness/fetch.js";
import { example, makeWorkspace } from "./harness/workspace.js";

const weekly = "GET /api/review/weekly", read = "GET /api/completion-minutes", write = "PUT /api/completion-minutes";
const enter = '[data-nav="review"]', editA = '[data-review-minutes="a"]', editB = '[data-review-minutes="b"]';
const formB = '[data-review-minutes-form="b"]', card = "[data-completion-form]";
const finishA = '[data-task-complete="task-1"]', finishB = '[data-task-complete="task-2"]';

// Pair the weekly contract example with the same canonical tasks and feedback.
function reviewWorkspace(owner = "synthetic-1") {
  const report = example("personal-review/weekly-example");
  const ws = makeWorkspace({ tasks: 0, owner });
  for (const item of [...report.completed, ...report.stillOverdue]) {
    const { taskId, title, course, actualMinutes, completedAt, due } = item;
    const time = due?.slice(11, 16);
    ws.tasks.value.push({
      id: taskId, title, course, subtasks: [], plans: [], status: completedAt ? "completed" : "not_started",
      completedAt, due: due && { date: due.slice(0, 10), precision: time ? "datetime" : "date", ...(time && { time }) },
    });
    if (actualMinutes != null) ws.feedback.value.push({ taskId, actualMinutes, recordedAt: report.asOf });
  }
  ws.feedback.version = 1;
  return ws;
}

function reviewServer() {
  const server = createServer(reviewWorkspace());
  server.on(weekly, ({ owner, workspace }) => {
    const report = example("personal-review/weekly-example");
    report.owner = owner;
    report.generation = workspace.taskWriteGeneration;
    for (const row of report.completed) {
      row.title = workspace.tasks.value.find(task => task.id === row.taskId).title;
      row.actualMinutes = workspace.feedback.value.find(entry => entry.taskId === row.taskId)?.actualMinutes ?? null;
    }
    const task = workspace.tasks.value.find(item => item.id === "d");
    if (task.status === "completed") {
      report.completed.push({ ...report.stillOverdue.pop(), completedAt: task.completedAt, late: null, actualMinutes: null });
    }
    for (const counts of [report.totals, ...report.courses]) {
      const included = r => !("course" in counts) || counts.course === r.course;
      const done = report.completed.filter(included);
      counts.completed = done.length;
      counts.stillOverdue = report.stillOverdue.filter(included).length;
      counts.actualCount = done.filter(item => item.actualMinutes != null).length;
      counts.actualMinutes = done.reduce((sum, item) => sum + (item.actualMinutes ?? 0), 0);
    }
    return report;
  });
  return server;
}

async function completionApp(t) {
  return loadApp(t, { server: createServer(makeWorkspace({ ask: true })) });
}

// integ2 already has the editToken fix on d78cbfa6. Keep the requested TODO
// until integration removes it, and verify the actual PUT as well as the form.
test("r3 #1 editing B after A responds last writes 58 minutes only to B", async t => {
  const f = await loadApp(t, { server: reviewServer() });
  await f.click(enter);
  const a = f.server.hold(read + "?taskId=a"), b = f.server.hold(read + "?taskId=b");
  await f.click(editA);
  await f.click(editB);
  assert.deepEqual(f.server.calls(read).map(r => r.query.get("taskId")), ["a", "b"]);
  b.release();
  await f.settle();
  a.release();
  await f.settle();
  await f.input(formB + " input", "58");
  await f.submit(formB);
  assert.deepEqual(f.server.calls(write).map(({ body }) => [body.owner, body.taskId, body.actualMinutes]),
    [["synthetic-1", "b", 58]]);
  assert.deepEqual(f.server.workspace.feedback.value.map(r => [r.taskId, r.actualMinutes]), [["a", 12.5], ["b", 58]]);
});

test("r3 #2 a cookie change must not expose or edit the other account's weekly review", async t => {
  const f = await loadApp(t, { server: reviewServer() });
  const epoch = f.store.accountVersion();
  const other = reviewWorkspace("synthetic-2");
  other.tasks.value.find(task => task.id === "b").title = "乙的私有任务";
  f.server.switchAccount(other);
  assert.equal(f.store.accountVersion(), epoch);
  assert.equal(f.store.session.user.id, "synthetic-1");
  await f.click(enter);
  assert.equal(f.server.calls(weekly)[0].owner, "synthetic-2");
  const exposed = f.store.session.user?.id === "synthetic-1" && f.app.textContent.includes("乙的私有任务");
  if (exposed && f.doc.querySelector(editB)) {
    await f.click(editB);
    if (f.doc.querySelector(formB)) {
      await f.input(formB + " input", "58");
      await f.submit(formB);
    }
  }
  assert.deepEqual({ exposed, writes: f.server.calls(write).map(r => [r.body.owner, r.body.taskId]) },
    { exposed: false, writes: [] });
});

test("r3 #3 a title-only edit cannot restore 30 over another window's 90 minutes", async t => {
  const server = createServer();
  const task = server.workspace.tasks.value[0];
  task.estimatedMinutes = 30;
  const f = await loadApp(t, { server });
  await f.click('[data-task-open="task-1"]');
  await f.click('[data-action="drawer-edit"]');
  task.estimatedMinutes = 90;
  server.workspace.tasks.version++;
  await f.revision();
  assert.equal(f.store.readSavedTasks()[0].estimatedMinutes, 90);
  await f.input('#task-edit-form [name="title"]', "改过的标题");
  await f.submit("#task-edit-form");
  const writes = server.calls("PUT /api/tasks/delta");
  assert.equal(server.workspace.tasks.value[0].estimatedMinutes, 90,
    "expected conflict or a merge preserving 90, sent " + JSON.stringify(writes.map(r => [r.body.version, r.body.changes[0].estimatedMinutes])));
  if (!writes.length) assert.match(f.get("#task-edit-error").textContent, /变化|冲突|修改|更新/);
});

test("r3 #5 the minutes prompt discloses that similar tasks may use this estimate", async t => {
  const f = await completionApp(t);
  await f.click(finishA);
  assert.equal(f.doc.querySelector(card), null);
  await f.click("#toast-extra");
  assert.match(f.get(card).textContent, /周回顾.*(?:估算|估时|预估)/);
});

test("r3 #7 editing before the GET finishes cannot overwrite an unseen 45 with 25", async t => {
  const f = await loadApp(t, { server: reviewServer() });
  await f.click(enter);
  const { feedback } = f.server.workspace;
  feedback.value.find(item => item.taskId === "b").actualMinutes = 45;
  feedback.version++;
  const gate = f.server.hold(read + "?taskId=b");
  await f.click(editB);
  assert.equal(f.get(formB + " input").value, "20");
  await f.input(formB + " input", "25");
  gate.release();
  await f.settle();
  const sawLatest = f.get(formB).textContent.includes("45");
  if (!sawLatest && !f.get(formB + " button").disabled) await f.submit(formB);
  assert.equal(f.server.calls(write).length, 0, "25 must stay a draft until the user sees 45");
  assert.match(f.get(formB).textContent, /45/);
  assert.equal(f.get(formB + " input").value, "25");
});

test("r3 #7 completion conflict shows the other tab's 48 and keeps the draft 35", async t => {
  const f = await completionApp(t);
  await f.click(finishA);
  assert.equal(f.doc.querySelector(card), null);
  await f.click("#toast-extra");
  await f.input(card + " input", "35");
  const { feedback } = f.server.workspace;
  feedback.value.push({ taskId: "task-1", actualMinutes: 48 });
  feedback.version++;
  await f.submit(card);
  assert.equal(f.server.calls(write).length, 0, "do not overwrite the newer answer on the first submission");
  assert.equal(f.get(card + " input").value, "35");
  assert.match(f.get(card).textContent, /48/);
});

for (const fail of [false, true]) {
  test("r3 #11 opening weekly review sends one request on " + (fail ? "failure" : "success"), async t => {
    const server = reviewServer();
    // Bound any accidental automatic retry loop, even on older controllers.
    if (fail) for (let i = 0; i < 3; i++) server.fail(weekly, 500);
    const f = await loadApp(t, { server });
    await f.click(enter);
    assert.equal(server.calls(weekly).length, 1);
    assert.ok(f.doc.querySelector(fail ? '[data-review-week="retry"]' : editA));
  });
}

test("r3 #12 completing an overdue item from review moves it to completed", async t => {
  const f = await loadApp(t, { server: reviewServer() });
  await f.click(enter);
  assert.match(f.app.textContent, /本周到期、仍未完成/);
  await f.click('[data-task-open="d"]');
  await f.click('#task-drawer [data-task-complete="d"]');
  assert.equal(f.server.workspace.tasks.value.find(item => item.id === "d").status, "completed");
  await f.click('[data-action="drawer-close"]');
  assert.equal(f.app.textContent.includes("本周到期、仍未完成"), false);
  assert.ok(f.doc.querySelector('[data-review-minutes="d"]'));
});

test("r3 #12 browser Back after completing a task must not reuse the old overdue list", async t => {
  const f = await loadApp(t, { server: reviewServer() });
  await f.click(enter);
  assert.match(f.app.textContent, /本周到期、仍未完成/);
  await f.click('[data-nav="all"]');
  await f.click('[data-task-complete="d"]');
  assert.equal(f.server.workspace.tasks.value.find(item => item.id === "d").status, "completed");
  await history.go(-1);
  assert.ok(f.doc.querySelector(".review-page"));
  assert.ok(f.doc.querySelector('[data-review-minutes="d"]'), "d must have moved to completed");
});

test("r3 #12 a Los Angeles Sunday opens the current Beijing Monday review", async t => {
  const tz = process.env.TZ;
  process.env.TZ = "America/Los_Angeles";
  t.after(() => { if (tz === undefined) delete process.env.TZ; else process.env.TZ = tz; });
  const f = await loadApp(t, { server: reviewServer(), now: "2026-12-14T08:00:00+08:00" });
  await f.click(enter);
  const week = f.server.calls(weekly)[0].query.get("week");
  assert.ok(week === null || week === "2026-12-14", "server default or Beijing Monday, received " + week);
});

test("r3 #13 undoing completion cancels a pending minutes prompt", async t => {
  const f = await completionApp(t);
  await f.click(finishA);
  assert.equal(f.doc.querySelector(card), null);
  assert.match(f.get("#toast-extra").textContent, /记录用时/);
  assert.equal(f.server.calls(read).length, 0);
  await f.click("#toast-undo");
  assert.equal(f.server.workspace.tasks.value[0].status, "not_started");
  await f.settle();
  assert.equal(Boolean(f.doc.querySelector(card)), false, "a reopened task cannot ask for minutes");
});

test("r3 #13 completing B with recorded time cannot strand A in saving", async t => {
  const f = await completionApp(t);
  f.server.workspace.feedback.value.push({ taskId: "task-2", actualMinutes: 20 });
  await f.click(finishA);
  assert.equal(f.doc.querySelector(card), null);
  await f.click("#toast-extra");
  await f.input(card + " input", "31");
  const gate = f.server.hold(write);
  await f.submit(card);
  assert.equal((await gate.received).body.taskId, "task-1");
  await f.click(finishB);
  assert.equal(f.server.workspace.tasks.value[1].status, "completed");
  gate.release();
  await f.settle();
  assert.equal(f.server.workspace.feedback.value.find(item => item.taskId === "task-1").actualMinutes, 31);
  assert.equal(Boolean(f.doc.querySelector(card + " input:disabled")), false, "A is still saving after its receipt");
});

test("r3 #23 the prompt must be reachable while the task drawer is modal", async t => {
  const f = await completionApp(t);
  await f.click('[data-task-open="task-1"]');
  await f.click("#task-drawer " + finishA);
  assert.equal(f.drawer.open, false);
  assert.equal(f.doc.querySelector(card), null);
  await f.click("#toast-extra");
  assert.ok(f.doc.querySelector(card));
});

test("a minutes draft submitted during a slow completion waits for its receipt", async t => {
  const f = await completionApp(t);
  const gate = f.server.hold("PUT /api/tasks/delta");
  const finishing = f.click(finishA);
  try {
    await gate.received;
    await f.settle();
    await f.click("#toast-extra");
    await f.input(card + " input", "17");
    await f.submit(card);
    assert.equal(f.server.calls(read).length, 0);
    assert.equal(f.server.calls(write).length, 0);
  } finally { gate.release(); await finishing; }
  await f.settle();
  assert.equal(f.server.calls(read).length, 1);
  assert.equal(f.server.calls(write)[0].body.actualMinutes, 17);
  assert.equal(f.doc.querySelector(card), null);
});

test("a second checkmark does not replace the minutes already typed for the first", async t => {
  const f = await completionApp(t);
  await f.click(finishA);
  assert.equal(f.doc.querySelector(card), null);
  await f.click("#toast-extra");
  await f.input(card + " input", "23");
  await f.click(finishB);
  assert.equal(f.get(card + " input").value, "23");
  await f.submit(card);
  await f.settle();
  assert.deepEqual(f.server.calls(write).map(({ body }) => [body.taskId, body.actualMinutes]), [["task-1", 23]]);
});

test("a checkmark on Sunday in California belongs to Monday in the Beijing review", async t => {
  const before = process.env.TZ;
  process.env.TZ = "America/Los_Angeles";
  t.after(() => { if (before === undefined) delete process.env.TZ; else process.env.TZ = before; });
  const f = await loadApp(t, { now: "2026-12-14T00:05:00+08:00" });
  await f.click(finishA);
  assert.equal(f.server.workspace.tasks.value[0].completedAt, "2026-12-14");
  await f.click("#toast-undo");
  assert.equal(f.server.workspace.tasks.value[0].completedAt, "");
});

test("saving a draft before the minutes arrive reuses the pending read and checks for conflicts", async t => {
  const f = await loadApp(t, { server: reviewServer() });
  await f.click(enter);
  f.server.workspace.feedback.value.find(item => item.taskId === "b").actualMinutes = 45;
  f.server.workspace.feedback.version++;
  const gate = f.server.hold(read + "?taskId=b");
  await f.click(editB);
  await f.input(formB + " input", "26");
  const submitted = f.submit(formB);
  await f.settle();
  gate.release();
  await submitted;
  await f.settle();
  assert.equal(f.server.calls(write).length, 0);
  assert.match(f.get(formB).textContent, /45/);
  assert.equal(f.get(formB + " input").value, "26");
  assert.equal(f.server.calls(read).length, 1);
});

test("recording minutes in the weekly review also suppresses a second prompt after reopening", async t => {
  const server = reviewServer();
  server.workspace.preferences.value.askCompletionMinutes = true;
  const f = await loadApp(t, { server });
  await f.click(enter);
  await f.click('[data-review-minutes="c"]');
  await f.input('[data-review-minutes-form="c"] input', "34");
  await f.submit('[data-review-minutes-form="c"]');
  assert.equal(f.server.calls(write).length, 1);
  await f.click('[data-nav="done"]');
  await f.click('[data-task-complete="c"]');
  await f.click('[data-nav="all"]');
  await f.click('[data-task-complete="c"]');
  assert.equal(f.server.workspace.tasks.value.find(task => task.id === "c").status, "completed");
  assert.equal(Boolean(f.doc.querySelector("#toast-extra")), false);
});

test("a failed weekly reread after saving minutes retries the read only", async t => {
  const f = await loadApp(t, { server: reviewServer() });
  await f.click(enter);
  await f.click(editB);
  await f.input(formB + " input", "37.5");
  f.server.fail(weekly, 503);
  await f.submit(formB);
  assert.match(f.get(".review-page").textContent, /仍是上次读取的统计/);
  assert.equal(f.server.calls(write).length, 1);
  await f.click('[data-review-week="retry"]');
  assert.equal(f.get(editB).textContent, "37.5 分钟");
  assert.equal(f.server.calls(write).length, 1);
  assert.equal(f.server.calls(weekly).length, 3);
});

test("a minutes draft survives choosing a different task or week until saved or cancelled", async t => {
  const f = await loadApp(t, { server: reviewServer() });
  await f.click(enter);
  await f.click(editB);
  await f.input(formB + " input", "37.5");
  await f.click(editA);
  assert.equal(f.get(formB + " input").value, "37.5");
  assert.match(f.get(formB).textContent, /保存或取消/);
  await f.click('[data-review-week="prev"]');
  assert.equal(f.get(formB + " input").value, "37.5");
  assert.equal(f.server.calls(read).length, 1);
  assert.equal(f.server.calls(weekly).length, 1);
  await f.click("[data-review-minutes-cancel]");
  await f.click(editA);
  assert.equal(f.get('[data-review-minutes-form="a"] input').value, "12.5");
  assert.equal(f.server.calls(write).length, 0);
});

test("loading another week disables editing the rows from the previous week", async t => {
  const f = await loadApp(t, { server: reviewServer() });
  await f.click(enter);
  const gate = f.server.hold(weekly);
  await f.click('[data-review-week="prev"]');
  try {
    assert.ok(f.get(editA).disabled);
  } finally {
    gate.release();
    await f.settle();
  }
  await f.click(editA);
  assert.equal(f.server.calls(read).length, 1);
});
