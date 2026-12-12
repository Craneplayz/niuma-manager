import test from "node:test";
import assert from "node:assert/strict";
import { loadApp } from "./harness/app.js";
import { createServer, guard } from "./harness/fetch.js";
import { example, makeWorkspace } from "./harness/workspace.js";

const preview = "POST /api/backup/preview", apply = "POST /api/backup/apply";
const confirm = "[data-backup-apply]";
const text = JSON.stringify(example("task-backup/example-v0.1"));

async function backupApp(t) {
  const server = createServer();
  const sample = example("task-backup/api-examples-v0.1");
  server.on(preview, ({ workspace }) => ({ ...sample.previewResponse, ...guard(workspace) }));
  server.on(apply, ({ workspace, body }) => {
    if (!body.file || !body.previewToken) return Response.json({ error: "缺少备份或令牌" }, { status: 400 });
    workspace.tasks.version++;
    return { ...sample.applyResponse, ...guard(workspace) };
  });
  return loadApp(t, { server });
}

async function pickFile(f) {
  await f.click('[data-nav="settings"]');
  await f.click('[data-action="backup-import"]');
  await f.change("[data-backup-file]", new File([text], "synthetic.json"));
}

test("backup uses the original text and its preview token exactly once on success", async t => {
  const f = await backupApp(t);
  await pickFile(f);
  await f.click(confirm);
  assert.deepEqual(f.server.calls(apply).map(r => r.body), [{
    owner: "synthetic-1", file: text, previewToken: example("task-backup/api-examples-v0.1").previewResponse.previewToken,
  }]);
  assert.match(f.get(".backup-dialog").textContent, /已恢复/);
});

test("r3 #6 changing the local session closes the backup and clears its private preview", { todo: true }, async t => {
  const f = await backupApp(t);
  await pickFile(f);
  const modal = f.get(".backup-dialog[open]");
  assert.match(modal.textContent, /提交课程报告/);
  f.server.switchAccount(makeWorkspace({ owner: "synthetic-2", tasks: 0 }));
  await f.store.refreshStore();
  assert.equal(f.store.session.user.id, "synthetic-2");
  assert.equal(modal.open, false, "backup remained open after reset");
  assert.doesNotMatch(modal.textContent, /提交课程报告/);
});

test("r3 #6 cancelling while the save queue drains prevents sending the selected file", { todo: true }, async t => {
  const f = await backupApp(t);
  const gate = f.server.hold("PUT /api/tasks/delta");
  const saving = f.click('[data-task-complete="task-1"]');
  await gate.received;
  try {
    await pickFile(f);
    assert.equal(f.server.calls(preview).length, 0);
    await f.click(".backup-dialog footer [data-backup-close]");
    assert.equal(f.get(".backup-dialog").open, false);
  } finally {
    gate.release();
    await saving;
  }
  assert.equal(f.server.calls(preview).length, 0, "cancelled backup sent after flush");
});

test("r3 #8 backup receipt plus failed refresh can never replay a restore with a cleared file", { todo: true }, async t => {
  const f = await backupApp(t);
  await pickFile(f);
  f.server.fail("GET /api/workspace", 500);
  await f.click(confirm);
  assert.equal(f.server.workspace.tasks.version, 2);
  const button = f.doc.querySelector(confirm);
  if (button && !button.disabled) await f.click(button);
  assert.deepEqual(f.server.calls(apply).map(r => [r.body.file === text, Boolean(r.body.previewToken)]), [[true, true]]);
  assert.match(f.get(".backup-dialog").textContent, /已恢复/);
});

for (const action of ["backup_export", "backup_restore"]) {
  test("r3 #19 the error-report schema accepts the actual " + action + " action", { todo: true }, async t => {
    const f = await backupApp(t);
    const report = "POST /api/error-reports";
    const allowed = example("schemas/error-report-v0.1.schema").properties.action.enum;
    f.server.on(report, ({ body }) => allowed.includes(body.action)
      ? { contract_version: "error-report/0.1", saved: true, report_id: "0".repeat(24) }
      : Response.json({ error: "问题报告格式不正确" }, { status: 400 }));
    if (action === "backup_export") {
      f.server.fail("POST /api/backup/export", 500);
      await f.click('[data-nav="settings"]');
      await f.click('[data-action="backup-export"]');
    } else {
      f.server.fail(preview, 500);
      await pickFile(f);
    }
    await f.click("[data-error-feedback]");
    const [{ body }] = f.server.calls(report);
    assert.equal(body.action, action);
    assert.ok(allowed.includes(action), action + " is rejected by the published schema");
    assert.equal(f.get("[data-error-feedback]").textContent, "已提交");
  });
}

test("r3 #19 invalid backup data needs its own actionable conflict message", { todo: true }, async t => {
  const f = await backupApp(t);
  f.server.on("POST /api/backup/export", () => Response.json({
    code: "backup_data_invalid", error: "请先检查「合成任务 1」的完成时间",
  }, { status: 409 }));
  await f.click('[data-nav="settings"]');
  await f.click('[data-action="backup-export"]');
  assert.match(f.get("#toast").textContent, /合成任务 1/);
});

test("r3 #23 focus stays inside the backup dialog when the file input is replaced", { todo: true }, async t => {
  const f = await backupApp(t);
  await pickFile(f);
  assert.ok(f.doc.querySelector(confirm));
  assert.ok(f.get(".backup-dialog").contains(f.doc.activeElement), "focus remained on the detached file input");
});
