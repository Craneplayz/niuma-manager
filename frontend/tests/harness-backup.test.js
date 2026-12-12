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
