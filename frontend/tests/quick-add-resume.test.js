import test from "node:test";
import assert from "node:assert/strict";

globalThis.window = new EventTarget();
globalThis.sessionStorage = { getItem: () => null };
const { createQuickAddJobs } = await import("../src/quick-add-jobs.js");
const { session } = await import("../src/team-store.js");

test("reload resumes interrupted polling, but never resubmits or retries a failed recognition", t => {
  const prior = session.user;
  session.user = { id: "student" };
  t.after(() => { session.user = prior; });
  globalThis.sessionStorage = { getItem() { return JSON.stringify([
    { id: "pending", queued: true, message: "网络中断" },
    { id: "failed", failed: true, message: "识别失败" },
  ]); } };
  const jobs = createQuickAddJobs({ escapeHtml: s => s });
  const html = jobs.markup();
  session.user = null;
  jobs.syncAccount();
  assert.match(html, /正在排队/);
  assert.doesNotMatch(html, /网络中断/);
  assert.match(html, /识别失败/);
  assert.equal(html.match(/data-job-action="retry"/g).length, 1);
});
