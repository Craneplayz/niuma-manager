import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createWeeklyReview, reviewMarkup, weekLabel, shiftWeek, focusText } from "../src/review-page.js";

const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => `&#${ch.charCodeAt(0)};`);
const example = JSON.parse(readFileSync(new URL("../../contracts/personal-review/weekly-example.json", import.meta.url)));

test("weekly review states facts and keeps typed minutes apart from focus time", () => {
  const html = reviewMarkup(example, { esc });
  assert.match(html, /<strong>3<\/strong><span>完成的任务<\/span><small>其中 1 项晚于截止/);
  assert.match(html, /32.5 分钟/);
  assert.match(html, /aria-label="修改实际用时：习题">12.5 分钟/);
  assert.match(html, /2 项已填写/);
  assert.match(html, /从 .*开始记录/);
  assert.match(html, /两者分开统计，不相加/);
  assert.match(html, /本周到期、仍未完成 <span>1/);
  assert.match(html, /晚于截止<\/span>/);
  assert.match(html, /data-review-minutes="c"[^>]*>填写用时/);
  assert.match(html, /未填写课程/);
  assert.match(html, /未关联任务的专注/);
  assert.match(html, /另有 1 项已完成的任务没有完成日期/);
  assert.doesNotMatch(html, /排名|得分|效率/);
});

test("no focus history says so instead of zero", () => {
  const html = reviewMarkup({ ...example, focusCoverage: "none", focusHistoryStart: null }, { esc });
  assert.match(html, /暂无计时记录/);
});

test("editing a row shows an inline minutes form", () => {
  const html = reviewMarkup(example, { esc, editing: "a", draft: 12.5, editError: "请填写大于 0 的分钟数" });
  assert.match(html, /data-review-minutes-form="a"/);
  assert.match(html, /value="12.5"/);
  assert.match(html, /role="alert">请填写大于 0/);
});

test("week helpers", () => {
  assert.equal(weekLabel("2026-12-07", "2026-12-14"), "12月7日 – 12月13日");
  assert.equal(shiftWeek("2026-12-07", -1), "2026-11-30");
  assert.equal(focusText(30), "不到 1 分钟");
  const timed = reviewMarkup({ ...example, completed: [{ ...example.completed[0], completedAt: "2026-12-09T23:30:00+08:00" }] }, { esc });
  assert.match(timed, /12月9日完成/);
  assert.equal(focusText(5400), "1 小时 30 分钟");
});

function reviewController(api) {
  return createWeeklyReview({ api, esc, today: () => "2026-12-11", heading: () => "",
    rerender() {}, isVisible: () => true });
}

test("a failed initial review stays on the retry view until the reader requests another load", async () => {
  let attempts = 0;
  const review = reviewController(async () => {
    if (++attempts === 1) throw new Error("offline");
    return example;
  });
  await review.load();
  assert.equal(review.loaded(), true);
  assert.match(review.render(), /data-review-week="retry"/);
  review.click({ dataset: { reviewWeek: "retry" } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(attempts, 2);
  assert.match(review.render(), /完成的任务/);
});

test("a failed switch does not move a background refresh to a week the user never saw", async () => {
  const reads = [];
  const review = reviewController(async path => {
    const week = path.split("=")[1];
    reads.push(week);
    if (reads.length === 2) throw new Error("offline");
    return week === "2026-11-30" ? { ...example, weekStart: week, weekEnd: example.weekStart } : example;
  });
  await review.load();
  review.click({ dataset: { reviewWeek: "prev" } });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(review.render(), /12月7日 – 12月13日/);
  review.invalidate();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(reads, ["2026-12-11", "2026-11-30", "2026-12-11"]);
  assert.match(review.render(), /12月7日 – 12月13日/);
});

test("explicit retry after a failed switch reads the requested week exactly once", async () => {
  const reads = [];
  const review = reviewController(async path => {
    const week = path.split("=")[1];
    reads.push(week);
    if (reads.length === 2) throw new Error("offline");
    return week === "2026-11-30" ? { ...example, weekStart: week, weekEnd: example.weekStart } : example;
  });
  await review.load();
  await review.load("2026-11-30");
  assert.match(review.render(), /data-review-week="retry"/);
  review.click({ dataset: { reviewWeek: "retry" } });
  review.click({ dataset: { reviewWeek: "retry" } });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(reads, ["2026-12-11", "2026-11-30", "2026-11-30"]);
  assert.match(review.render(), /11月30日 – 12月6日/);
  assert.doesNotMatch(review.render(), /data-review-week="retry"/);
});

test("a delayed minutes read cannot redirect a save to the previous task or account", async t => {
  const previous = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = () => {};
  t.after(() => { globalThis.requestAnimationFrame = previous; });
  const account = { owner: "alice", generation: 0, version: 3, feedbackVersion: 1 };
  const pending = new Map(), writes = [];
  const review = reviewController(async (path, body, method) => {
    if (path.startsWith("/api/review/weekly")) return example;
    if (method === "PUT") { writes.push(body); return body; }
    return new Promise(resolve => pending.set(path.split("=")[1], resolve));
  });
  const open = id => review.click({ dataset: { reviewMinutes: id } });
  const save = id => review.submit({ dataset: { reviewMinutesForm: id }, elements: { minutes: { value: "31" } } });
  const settle = () => new Promise(resolve => setImmediate(resolve));
  await review.load();
  open("a");
  open("b");
  pending.get("b")({ ...account, taskId: "b", actualMinutes: 20 });
  await settle();
  pending.get("a")({ ...account, taskId: "a", actualMinutes: 12.5 });
  await settle();
  await save("b");
  assert.deepEqual(writes, [{ ...account, taskId: "b", actualMinutes: 31 }]);
  open("a");
  const oldSave = save("a");
  review.reset();
  pending.get("a")({ ...account, taskId: "a", actualMinutes: 12.5 });
  await oldSave;
  assert.equal(writes.length, 1);
});

test("a minutes conflict keeps the draft and requires confirmation with the refreshed version", async t => {
  const previous = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = () => {};
  t.after(() => { globalThis.requestAnimationFrame = previous; });
  const writes = [];
  const review = reviewController(async (path, body, method) => {
    if (path.startsWith("/api/review/weekly")) return example;
    if (method === "PUT") {
      writes.push(body);
      if (writes.length === 1) throw Object.assign(new Error("conflict"), { status: 409 });
      return body;
    }
    return { owner: "alice", generation: 0, version: 3, feedbackVersion: writes.length,
      taskId: "a", actualMinutes: writes.length ? 24 : 12.5 };
  });
  await review.load();
  review.click({ dataset: { reviewMinutes: "a" } });
  await new Promise(resolve => setImmediate(resolve));
  const form = { dataset: { reviewMinutesForm: "a" }, elements: { minutes: { value: "31" } } };
  await review.submit(form);
  assert.match(review.render(), /value="31"/);
  assert.match(review.render(), /24 分钟/);
  assert.equal(writes.length, 1);
  await review.submit(form);
  assert.deepEqual(writes.map(entry => [entry.actualMinutes, entry.feedbackVersion]), [[31, 0], [31, 1]]);
});
