import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stepsMarkup, proposalMarkup, canDecompose } from "../src/task-steps.js";

const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => `&#${ch.charCodeAt(0)};`);
const examples = JSON.parse(readFileSync(new URL("../../contracts/task-decomposition/examples-v0.2.json", import.meta.url)));

test("only open tasks offer decomposition", () => {
  assert.equal(canDecompose({ id: "a", status: "todo" }), true);
  for (const status of ["done", "completed", "cancelled"]) {
    const task = { id: "a", status, subtasks: [{ id: "s", title: "准备初稿", status: "pending", estimatedMinutes: 20 }] };
    assert.equal(canDecompose(task), false);
    const html = stepsMarkup(task, esc);
    assert.doesNotMatch(html, /data-steps-start/);
    assert.match(html, /data-step-toggle="s"[^>]*disabled/);
  }
  assert.equal(canDecompose({ id: "a", status: "todo", content_type: "notice" }), false);
  assert.match(stepsMarkup({ id: "a", status: "todo", subtasks: [] }, esc), /data-steps-start/);
  assert.equal(stepsMarkup({ id: "a", status: "done", subtasks: [] }, esc), "");
});

test("saved steps show progress, remaining time and dependency locks", () => {
  const task = { id: "a", status: "todo", subtasks: [
    { id: "s1", title: "整理资料", status: "completed", estimatedMinutes: 30, dependsOn: [] },
    { id: "s2", title: "写初稿", status: "pending", estimatedMinutes: 90, dependsOn: ["s1"] },
    { id: "s3", title: "检查格式", status: "pending", estimatedMinutes: 20, dependsOn: ["s2"] },
  ] };
  const html = stepsMarkup(task, esc);
  assert.match(html, /已完成 1\/3 · 剩余约 1 小时 50 分钟/);
  assert.match(html, /data-step-toggle="s2" (?!.*disabled)/);
  assert.match(html, /data-step-toggle="s3"[^>]*disabled[^>]*先完成：写初稿/);
  // A completed step with no completed follow-up can be reopened.
  assert.doesNotMatch(html, /data-step-toggle="s1"[^>]*disabled/);
  assert.match(html, /重新拆解/);
});

test("clarifying questions render options and free text", () => {
  const html = proposalMarkup({ taskId: "project", proposal: examples.clarification.response }, { id: "project" }, esc);
  assert.match(html, /目前完成到哪一步/);
  assert.match(html, /value="尚未开始"/);
  assert.match(html, /name="qtext-progress"/);
  assert.match(html, /data-steps-answer/);
});

test("ready plans preview steps with order and dependencies", () => {
  const html = proposalMarkup({ taskId: "project", proposal: examples.ready.response }, { id: "project" }, esc);
  assert.match(html, /共 2 步 · 约 2 小时/);
  // A simple chain follows the numbering without repeating each dependency.
  assert.doesNotMatch(html, /之后/);
  assert.match(html, /保存这些步骤/);
  assert.doesNotMatch(html, /会移除/);
});

test("no_split without a request id is advice only", () => {
  const html = proposalMarkup({ taskId: "atomic", proposal: examples.no_split.response }, { id: "atomic" }, esc);
  assert.match(html, /不需要拆分/);
  assert.doesNotMatch(html, /data-steps-apply/);
});

test("replanning lists every step that will be replaced", () => {
  const html = proposalMarkup({ taskId: "atomic", proposal: examples.no_split_replan.response }, { id: "atomic" }, esc);
  assert.match(html, /会移除这些未完成的步骤/);
  assert.match(html, /修改报告/);
  assert.match(html, /替换并保存/);
});

test("edit form offers a task-level estimate only without steps", async () => {
  const { renderTaskDrawer } = await import("../src/task-drawer.js");
  const base = { id: "a", title: "x", status: "todo", estimatedMinutes: 45 };
  const render = task => renderTaskDrawer({ task, editing: true, escapeHtml: esc, icon: () => "", deadlineLabel: () => "" });
  assert.match(render(base), /name="estimatedMinutesInput"[^>]*value="45"/);
  assert.doesNotMatch(render({ ...base, subtasks: [{ id: "s" }] }), /estimatedMinutesInput/);
  assert.doesNotMatch(render({ ...base, content_type: "notice" }), /estimatedMinutesInput/);
});

test("the edit snapshot covers the estimate and still accepts older drafts", async () => {
  const { taskEditSnapshot, assertCurrentTaskEdit } = await import("../src/task-model.js");
  const before = { title: "x", estimatedMinutes: 30 };
  const snap = taskEditSnapshot(before);
  assert.throws(() => assertCurrentTaskEdit({ ...before, estimatedMinutes: 90 }, snap), /任务内容已变化/);
  assert.doesNotThrow(() => assertCurrentTaskEdit(before, snap));
  const legacy = JSON.stringify(["x", "", "", "", "", "task"]);
  assert.doesNotThrow(() => assertCurrentTaskEdit({ ...before, estimatedMinutes: 90 }, legacy));
});

test("damaged step data renders instead of crashing", async () => {
  const { stepsMarkup } = await import("../src/task-steps.js");
  const esc = value => String(value).replace(/[&<>"']/g, ch => `&#${ch.charCodeAt(0)};`);
  const html = stepsMarkup({ id: "t", title: "T", status: "todo", subtasks: [null, 3, { id: "a", title: "A", dependsOn: null, estimatedMinutes: "<b>" }, { id: "b", title: "B", dependsOn: "a" }] }, esc);
  assert.match(html, /已完成 0\/2/);
  assert.doesNotMatch(html, /<b>/);
});
