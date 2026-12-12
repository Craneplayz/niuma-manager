import test from "node:test";
import assert from "node:assert/strict";
import { duplicatesMarkup, createDuplicateReview } from "../src/task-duplicates.js";

const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => `&#${ch.charCodeAt(0)};`);
const base = { contract_version: "same-event/0.1", owner: "u1", generation: 0, task_id: "a", tasks_version: 3, items: [], sources: [], decisions: [] };
const current = { id: "a", title: "第三次作业", course: "数据结构", due: "2026-12-14", status: "not_started" };

test("nothing to show stays empty", () => {
  assert.equal(duplicatesMarkup(base, { current, esc }), "");
  assert.equal(duplicatesMarkup({ ...base, sources: [{ source: "manual", title: "x", course: null, due: null }] }, { current, esc }), "");
});

test("possible duplicates offer both merge directions and a different choice", () => {
  const html = duplicatesMarkup({ ...base, items: [{ task_id: "b", relation: "possible_duplicate", decision: "review", reason: "similar_title",
    title: "HW3 <催交>", course: "DSA", due: { date: "2026-12-14", precision: "datetime", time: "23:59" }, status: "not_started", content_type: "task" }] }, { current, esc });
  assert.match(html, /可能重复/);
  assert.match(html, /data-dup-merge="b"/);
  assert.match(html, /data-dup-keep-other="b"/);
  assert.match(html, /data-dup-different="b"/);
  assert.match(html, /12月14日 23:59/);
  assert.match(html, /标题相近/);
  assert.doesNotMatch(html, /<催交>/);
});

test("changes link without a merge button", () => {
  const html = duplicatesMarkup({ ...base, items: [{ task_id: "n", relation: "change", decision: "same", reason: "change_target",
    title: "延期通知", course: null, due: null, status: null, content_type: "notice" }] }, { current, esc });
  assert.doesNotMatch(html, /data-dup-merge/);
  assert.match(html, /data-dup-open="n"/);
  assert.match(html, /关联错了/);
});

test("sources and decisions render with undo", () => {
  const html = duplicatesMarkup({ ...base,
    sources: [{ source: "teaching_web", title: "第三次作业", course: "数据结构", due: "2026-12-14" }, { source: "email", title: "Re: HW3", course: null, due: null }],
    decisions: [{ decision_id: "0".repeat(32), action: "auto", other_id: "gone" }, { decision_id: "1".repeat(32), action: "different", other_id: "c" }] },
  { current, esc, tasks: [{ id: "c", title: "第四次作业" }] });
  assert.match(html, /来源（2）/);
  assert.match(html, /教学网/);
  assert.match(html, /邮箱/);
  assert.match(html, /已自动合并另一条记录/);
  assert.match(html, /已标记与「第四次作业」不是同一件事/);
  assert.equal((html.match(/data-dup-undo=/g) || []).length, 2);
});

test("decisions flush pending saves and send the listed versions", async () => {
  const calls = [];
  const container = { isConnected: true, hidden: true, innerHTML: "", querySelectorAll: () => [] };
  let refreshed;
  const review = createDuplicateReview({
    api: async (path, body, method) => { calls.push({ path, body, method }); return method === "GET" ? { ...base, items: [] } : { ok: true }; },
    esc, flush: async () => calls.push("flush"), refresh: async id => { refreshed = id; },
    openTask: () => {}, currentTask: () => current, tasks: () => [current],
  });
  await review.load("a", container);
  await review.handle({ dataset: { dupKeepOther: "b" } }, container);
  assert.equal(calls[1], "flush");
  assert.equal(calls[2].path, "/api/tasks/b/duplicates/merge");
  assert.deepEqual({ ...calls[2].body, operation_id: undefined }, { owner: "u1", generation: 0, tasks_version: 3, operation_id: undefined, other_id: "a" });
  assert.equal(refreshed, "b");
});

test("list rows flag possible duplicates and AI suggestions are advisory text", async () => {
  const { renderTaskRow } = await import("../src/task-views.js");
  const { duplicatesMarkup } = await import("../src/task-duplicates.js");
  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
  const row = renderTaskRow({ id: "a", title: "实验", status: "todo" }, { escapeHtml: esc, flags: new Map([["a", { possible_duplicate: 1, change: 0 }]]) });
  assert.match(row, /task-flag is-duplicate">可能重复/);
  assert.doesNotMatch(renderTaskRow({ id: "b", title: "x", status: "todo" }, { escapeHtml: esc, flags: new Map() }), /task-flag/);
  const html = duplicatesMarkup({ items: [{ task_id: "b", relation: "possible_duplicate", decision: "review", reason: "action_overlap", title: "第三次实验", due: "2026-12-18", status: "not_started", suggestion: { decision: "same", reason: "<同一门课>" } }], sources: [], decisions: [{ decision_id: "d1", action: "auto", other_id: "gone", other_title: "照度图", other_source: "email" }] }, { current: { id: "a", title: "实验" }, esc, tasks: [] });
  assert.match(html, /AI 也认为是同一件事：&#60;同一门课&#62;/);
  assert.match(html, /行动对象或编号吻合/);
  assert.match(html, /已自动合并「照度图」/);
  assert.match(html, /data-dup-merge="b"/);
});
