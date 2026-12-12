import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { reviewMarkup, weekLabel, shiftWeek, focusText } from "../src/review-page.js";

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
