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

test("the two sides compare old UTC and local clocks in Beijing without inventing a time for a date", () => {
  for (const due of ["2031-09-01T16:05:00Z", "2031-09-02T00:05:00", "2031-09-02T01:05:00+09:00"]) {
    const html = duplicatesMarkup({ ...base, items: [{ task_id: "b", title: "实验", relation: "possible_duplicate", due }] },
      { current: { ...current, due: "2031-09-02" }, esc });
    assert.match(html, /9月2日 00:05/);
    assert.equal((html.match(/9月2日/g) || []).length, 2);
    assert.doesNotMatch(html, /duplicate-deadline|9月2日 00:00/);
  }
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

test("a drawer redraw reuses the same list, but a step write refreshes the decision version", async () => {
  const calls = [];
  const container = { isConnected: true, hidden: true, innerHTML: "", querySelectorAll: () => [] };
  let version = 3;
  const review = createDuplicateReview({
    api: async (path, body, method) => {
      calls.push({ path, body, method });
      return { ...base, tasks_version: version, items: [{ task_id: "b", title: "报告", status: "completed", relation: "possible_duplicate" }] };
    },
    esc, flush: async () => {}, refresh: async () => {}, currentTask: () => current, tasks: () => [current],
  });
  const guard = () => ({ owner: "u1", generation: 0, version });
  await review.load("a", container);
  container.innerHTML = "";
  container.hidden = true;
  await review.load("a", container, guard());
  assert.equal(calls.length, 1);
  assert.equal(container.hidden, false);
  assert.match(container.innerHTML, /已完成/);
  version++;
  await review.load("a", container, guard());
  await review.handle({ dataset: { dupDifferent: "b" } }, container);
  assert.deepEqual(calls.map(call => call.method), ["GET", "GET", "POST"]);
  assert.equal(calls[2].body.tasks_version, 4);
});

test("mismatched duplicate details cannot be displayed or confirmed before a workspace refresh", async () => {
  for (const mismatch of [{ owner: "u2" }, { generation: 1 }, { tasks_version: 4 }]) {
    const container = { isConnected: true, querySelectorAll: () => [] };
    const guard = { owner: "u1", generation: 0, version: 3 };
    const data = { ...base, ...mismatch, items: [{ task_id: "b", title: "另一份报告", relation: "possible_duplicate" }] };
    const writes = [], reads = [];
    const review = createDuplicateReview({
      api: async () => data, commit: async (_, body) => writes.push(body), flush: async () => {},
      refresh: async id => reads.push(id), esc, currentTask: () => current, tasks: () => [current],
    });
    await review.load("a", container, guard);
    assert.doesNotMatch(container.innerHTML, /另一份报告|data-dup-merge/);
    await review.handle({ dataset: { dupKeepOther: "b" } }, container);
    assert.deepEqual(writes, []);
    await review.handle({ dataset: { dupRetry: "" } }, container);
    assert.deepEqual(reads, ["a"]);
  }
});

test("a failed workspace refresh can be retried and only the refreshed version is sent", async () => {
  const retryButton = { dataset: { dupRetry: "" }, disabled: false };
  const container = { isConnected: true, querySelectorAll: () => [retryButton] };
  const guard = { owner: "u1", generation: 0, version: 3 };
  const writes = [];
  let reads = 0;
  const review = createDuplicateReview({
    api: async () => ({ ...base, tasks_version: 4, items: [{ task_id: "b", title: "报告", relation: "possible_duplicate" }] }),
    commit: async (_, body) => { writes.push(body); return true; },
    refresh: async (id, accepted) => {
      if (accepted) return;
      if (++reads === 1) throw new Error("offline");
      await review.load(id, container, { ...guard, version: 4 });
    },
    esc, flush: async () => {}, currentTask: () => current, tasks: () => [current],
  });
  await review.load("a", container, guard);
  await Promise.all([review.handle(retryButton, container), review.handle(retryButton, container)]);
  assert.equal(reads, 1);
  assert.match(container.innerHTML, /data-dup-retry/);
  assert.equal(retryButton.disabled, false);
  await review.handle(retryButton, container);
  assert.match(container.innerHTML, /data-dup-merge/);
  assert.deepEqual(writes, []);
  await review.handle({ dataset: { dupMerge: "b" } }, container);
  assert.deepEqual(writes.map(body => body.tasks_version), [4]);
});

test("switching tasks while pending saves flush cannot submit a decision for the next task", async () => {
  const writes = [];
  const container = { isConnected: true, hidden: true, innerHTML: "", querySelectorAll: () => [] };
  let release;
  const waiting = new Promise(resolve => { release = resolve; });
  const review = createDuplicateReview({
    api: async (path, body, method) => {
      if (method === "POST") writes.push(body);
      return { ...base, task_id: path.split("/")[3] };
    },
    esc, flush: () => waiting, refresh: async () => {}, currentTask: () => current, tasks: () => [current],
  });
  await review.load("a", container);
  const pending = review.handle({ dataset: { dupMerge: "b" } }, container);
  await review.load("c", container);
  release();
  await pending;
  assert.deepEqual(writes, []);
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

test("list flags expire on task or generation changes and ignore late responses", async () => {
  const { createDuplicateSummary } = await import("../src/task-duplicates.js");
  const waiting = [];
  const snapshot = { owner: "u1", version: 2, generation: 0 };
  const flags = createDuplicateSummary({
    api: () => new Promise((resolve, reject) => waiting.push({ resolve, reject })),
    guard: () => ({ ...snapshot }), onChange() {},
  });
  const response = { owner: "u1", tasks_version: 2, generation: 0, items: [{ task_id: "a", possible_duplicate: 1, change: 0 }] };
  flags.ensure(); flags.ensure();
  assert.equal(waiting.length, 1);
  waiting.shift().resolve(response);
  await Promise.resolve();
  assert.ok(flags.ensure().has("a"));
  snapshot.generation++;
  assert.equal(flags.ensure().size, 0);
  waiting.shift().resolve(response);
  await Promise.resolve();
  assert.equal(flags.ensure().size, 0);
  snapshot.version++;
  flags.ensure();
  waiting.shift().resolve({ ...response, generation: 1 });
  waiting.shift().reject(new Error("offline"));
  await Promise.resolve();
  assert.equal(flags.ensure().size, 0);
  assert.equal(waiting.length, 1);
  flags.reset();
  waiting.shift().resolve({ ...response, generation: 1, tasks_version: 3 });
  await Promise.resolve();
  assert.equal(flags.get().size, 0);
});

test("a single reminder date is explained and its task is the recommended keeper", () => {
  for (const dated of ["current", "other"]) {
    const html = duplicatesMarkup({ ...base, items: [{ task_id: "b", title: "报名创作比赛", status: "not_started",
      relation: "possible_duplicate", reason: "named_event", due: dated === "other" ? "2026-12-14" : null }] },
    { current: { ...current, due: dated === "current" ? "2026-12-14" : "" }, esc });
    assert.match(html, /保留无日期的任务后，将不再按这个日期提醒/);
    assert.match(html, dated === "current" ? /btn primary" data-dup-merge/ : /btn primary" data-dup-keep-other/);
  }
});

test("a committed decision still updates the list after leaving the drawer", async () => {
  const container = { isConnected: true, hidden: true, innerHTML: "", querySelectorAll: () => [] };
  let release, started;
  const gate = new Promise(resolve => { release = resolve; });
  const pending = new Promise(resolve => { started = resolve; });
  const updates = [];
  const review = createDuplicateReview({
    api: async (_, body) => { if (!body) return base; started(); await gate; return { ok: true }; },
    esc, flush: async () => {}, refresh: async id => updates.push(id), currentTask: () => current, tasks: () => [current],
  });
  await review.load("a", container);
  const saving = review.handle({ dataset: { dupDifferent: "b" } }, container);
  await pending;
  review.cancel();
  release();
  await saving;
  assert.deepEqual(updates, [null], "refresh the list without opening a drawer again");
});

test("repainting the same pending decision list shares one read", async () => {
  const container = { isConnected: true, hidden: true, innerHTML: "", querySelectorAll: () => [] };
  let reads = 0;
  const review = createDuplicateReview({
    api: async () => { reads++; return base; },
    esc, currentTask: () => current, tasks: () => [current],
  });
  const guard = { owner: "u1", generation: 0, version: 3 };
  await Promise.all([review.load("a", container, guard), review.load("a", container, guard)]);
  assert.equal(reads, 1);
});

test("retry after lost response uses the same operation until the server confirms", async () => {
  const container = { isConnected: true, hidden: true, innerHTML: "", querySelectorAll: () => [] };
  const writes = [], updates = [];
  const review = createDuplicateReview({
    api: async () => base, commit: async (path, body) => {
      writes.push({ path, body });
      if (writes.length === 1) throw new Error("offline");
      return true;
    },
    esc, flush: async () => {}, refresh: async id => updates.push(id), currentTask: () => current, tasks: () => [current],
  });
  await review.load("a", container);
  await review.handle({ dataset: { dupMerge: "b" } }, container);
  await review.handle({ dataset: { dupRetry: "" } }, container);
  assert.deepEqual(writes[0], writes[1]);
  assert.ok(writes[0].body.operation_id);
  assert.deepEqual(updates, ["a"]);
});
