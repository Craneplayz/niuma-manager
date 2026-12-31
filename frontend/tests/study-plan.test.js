import test from "node:test";
import assert from "node:assert/strict";
import { studyBlocks, studyTasksByDay, studyDayMarkup, studyChip, minutesText } from "../src/study-plan.js";
import { renderCalendar } from "../src/calendar.js";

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
  assert.match(html, /学习安排<span>1 段<\/span>/);
  assert.match(html, /data-study-lock="a" data-study-block="b1" aria-pressed="true"/);
  assert.match(html, /\[lock\]/);
  assert.match(html, /项目报告/);
  assert.equal(studyDayMarkup(studyBlocks(tasks), "2026-12-15", esc), "");
});

test("calendar summaries use the parent title and open the original task", () => {
  const html = studyChip([studyBlocks(tasks)[1]], esc);
  assert.match(html, /data-task-open="a"/);
  assert.match(html, /项目报告/);
  assert.doesNotMatch(html, /写初稿/);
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

test("only neighbouring steps of the same task share a heading and every time stays actionable", () => {
  const step = (id, taskId, start) => ({ id, taskId, title: "写<草稿>", taskTitle: "共同题名 & 附录",
    day: "2026-12-14", start, end: "22:00", isLocked: false });
  const rows = [step("1", "a", "18:00"), step("2", "a", "19:00"), step("3", "b", "20:00"), step("4", "a", "21:00")];
  const html = studyDayMarkup(rows, "2026-12-14", esc);
  assert.equal((html.match(/class="study-row-task"/g) || []).length, 3);
  assert.deepEqual([...html.matchAll(/data-task-open="(.*?)"/g)].map(hit => hit[1]), ["a", "a", "b", "a"]);
  assert.deepEqual([...html.matchAll(/data-study-block="(.*?)"/g)].map(hit => hit[1]), ["1", "2", "3", "4"]);
  assert.match(html, /共同题名 &#38; 附录/);
  assert.doesNotMatch(html, /<草稿>/);
});

test("a standalone time slot shows the unsplit task just once", () => {
  const html = studyDayMarkup(studyBlocks(tasks), "2026-12-13", esc);
  assert.doesNotMatch(html, /class="study-row-task"/);
  assert.match(html, /class="study-row-title">项目报告<\/span>/);
});

test("a break between sessions stays a break, even when two tasks share a title", () => {
  const day = "2026-12-14";
  const slot = (taskId, start, end, done) => ({ day, taskId, taskTitle: "报告 <修订>", title: "拆分步骤", start, end, done });
  const slots = [slot("a", "08:00", "08:30", true), slot("b", "09:00", "10:00", false),
    slot("a", "13:00", "14:00", false), { ...slot("a", "10:00", "11:00", false), day: "2026-12-15" }];
  const byDay = studyTasksByDay(slots);
  const { count, tasks } = byDay.get(day);
  assert.equal(count, 3);
  assert.deepEqual([...tasks.keys()], ["a", "b"]);
  assert.equal(byDay.get("2026-12-15").count, 1);
  const first = studyChip(tasks.get("a"), esc);
  assert.match(first, /08:00<span> 起 · 2 段/);
  assert.match(first, /08:00–08:30、13:00–14:00/);
  assert.doesNotMatch(first, /08:00–14:00|拆分步骤|is-done|<修订>/);
  assert.match(studyChip(tasks.get("b"), esc), /09:00–10:00/);
});

test("a finished step stays on the timeline but drops out of the grid and pending count", () => {
  const day = "2026-12-14";
  const studies = studyBlocks([{ ...tasks[0], subtasks: [{ ...tasks[0].subtasks[0], status: "completed" }] }]);
  const groups = studyTasksByDay(studies).get(day);
  assert.equal(groups.count, 1);
  assert.equal(groups.tasks.size, 0);
  assert.match(studyDayMarkup(studies, day, esc), /study-slot is-done/);
  const html = renderCalendar({ studies, mode: "week", anchorDate: day, today: day });
  assert.doesNotMatch(html, /data-activity-kind|data-task-open="a"|calendar-day-count/);
  assert.match(html, /1段学习安排/);
});

test("the grid counts tasks once and keeps a same-day deadline draggable", () => {
  const day = "2026-12-14";
  const studies = ["a", "a", "b", "c", "c"].map((taskId, index) => ({
    taskId, taskTitle: "报告 " + taskId, day, start: (10 + index) + ":00", end: (11 + index) + ":00",
  }));
  const render = mode => renderCalendar({ tasks: [{ id: "a", title: "报告 a", due: day, status: "todo" }],
    studies, mode, anchorDate: day, today: day, allowDateDrag: true });
  const month = render("month");
  assert.match(month, /data-activity-kind="pending" data-activity-count="3" data-activity-level="2"/);
  assert.match(month, /待完成 3 项，5段学习安排/);
  assert.match(month, /data-calendar-drag-task="a"/);
  assert.match(month, /calendar-day-mobile-count">3 项/);
  assert.match(month, /全部 3 项内容">\+1 项/);
  assert.match(month, /5段学习安排/);
  assert.equal((month.match(/data-task-open="a"/g) || []).length, 1);
  const week = render("week");
  assert.match(week, /data-activity-kind="pending" data-activity-count="3" data-activity-level="2"/);
  assert.deepEqual([...week.matchAll(/data-task-open="(.)"/g)].map(hit => hit[1]), ["b", "c", "a"]);
  assert.match(week, /13:00–15:00/);
});
