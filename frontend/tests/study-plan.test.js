import test from "node:test";
import assert from "node:assert/strict";
import { studyBlocks, studyDayMarkup, studyChip, minutesText } from "../src/study-plan.js";

const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => `&#${ch.charCodeAt(0)};`);
const tasks = [
  { id: "a", title: "项目报告", status: "todo", subtasks: [{ id: "s", title: "写初稿", status: "pending" }],
    plans: [{ id: "b1", startAt: "2026-12-14T19:00:00+08:00", endAt: "2026-12-14T20:30:00+08:00", stepId: "s", isLocked: true },
      { id: "b0", startAt: "2026-12-13T12:00:00Z", endAt: "2026-12-13T13:00:00Z" }] },
  { id: "n", title: "通知", status: "todo", content_type: "notice", plans: [{ id: "x", startAt: "2026-12-14T19:00:00+08:00", endAt: "2026-12-14T20:00:00+08:00" }] },
  { id: "t", title: "回收", status: "todo", recycleBin: true, plans: [{ id: "y", startAt: "2026-12-14T19:00:00+08:00", endAt: "2026-12-14T20:00:00+08:00" }] },
];

test("study blocks use Beijing days, step titles and skip notices or trash", () => {
  const blocks = studyBlocks(tasks);
  assert.deepEqual(blocks.map(block => [block.id, block.day, block.start, block.end, block.title]), [
    ["b0", "2026-12-13", "20:00", "21:00", "项目报告"],
    ["b1", "2026-12-14", "19:00", "20:30", "写初稿"],
  ]);
  assert.equal(blocks[1].isLocked, true);
});

test("day markup lists blocks with lock toggles", () => {
  const html = studyDayMarkup(studyBlocks(tasks), "2026-12-14", esc, name => `[${name}]`);
  assert.match(html, /学习安排<span>1<\/span>/);
  assert.match(html, /data-study-lock="a" data-study-block="b1" aria-pressed="true"/);
  assert.match(html, /\[lock\]/);
  assert.match(html, /项目报告/);
  assert.equal(studyDayMarkup(studyBlocks(tasks), "2026-12-15", esc), "");
});

test("calendar chips open the task", () => {
  assert.match(studyChip(studyBlocks(tasks)[0], esc), /data-task-open="a"/);
  assert.equal(minutesText(95), "1 小时 35 分钟");
});

test("study blocks survive missing ends, midnight and damaged steps", async () => {
  const { studyBlocks } = await import("../src/study-plan.js");
  const blocks = studyBlocks([{ id: "t", title: "T", status: "todo", subtasks: [null, { id: "s" }],
    plans: [{ id: "a", startAt: "2026-12-10T14:00:00Z" }, { id: "b", startAt: "2026-12-10T15:30:00Z", endAt: "2026-12-10T17:00:00Z" }] }]);
  const a = blocks.filter(block => block.id === "a"), b = blocks.filter(block => block.id === "b");
  assert.deepEqual(a.map(block => [block.day, block.start, block.end]), [["2026-12-10", "22:00", "23:00"]]);
  assert.deepEqual(b.map(block => [block.day, block.start, block.end]), [["2026-12-10", "23:30", "次日 01:00"], ["2026-12-11", "00:00", "01:00"]]);
});
