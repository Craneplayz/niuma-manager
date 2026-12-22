// Read {"tasks":[{"id":"t","title":"实验","due":{"date":"2026-12-12"},"plans":[]}],"today":"2026-12-12","repeats":31} on stdin.
// Measure only local rendering work. Include startAt and endAt in plans for block timings.
import { readFileSync } from "node:fs";
import { studyBlocks } from "../frontend/src/study-plan.js";
import { renderCalendar } from "../frontend/src/calendar.js";
import { buildCalendarActivity, calendarDayTasks } from "../frontend/src/calendar-activity.js";
import { filterTasks } from "../frontend/src/task-model.js";

const { tasks, repeats, today } = JSON.parse(readFileSync(0, "utf8"));
const rows = tasks.map(task => ({
  ...task, status: task.status === "completed" ? "done" : "todo", due: task.due.date, dueTime: "",
}));
const studies = studyBlocks(rows);
const open = filterTasks(rows, { scope: "calendar", today });
const calendar = { tasks: open, activityTasks: rows, studies, today, anchorDate: today, selectedDate: today };
const round = n => Number(n.toFixed(3));
// Prepare a fresh array outside the timer when measuring a new workspace snapshot.
// Reusing the warmed array would time only the reference check in studyBlocks.
const fresh = () => rows.slice();
function measure(fn, prepare = () => rows) {
  fn(prepare()); // warm up
  const samplesMs = Array.from({ length: repeats }, () => {
    const input = prepare();
    const start = performance.now();
    fn(input);
    return round(performance.now() - start);
  });
  const sorted = [...samplesMs].sort((a, b) => a - b);
  return { medianMs: round((sorted[Math.floor((repeats - 1) / 2)] + sorted[Math.floor(repeats / 2)]) / 2),
    p95Ms: sorted[Math.ceil(.95 * repeats) - 1], samplesMs };
}

console.log(JSON.stringify({
  version: process.version, blocks: studies.length,
  filterAndSort: measure(() => filterTasks(rows, { query: "实验", today })),
  studyBlocksOnce: measure(studyBlocks, fresh),
  studyBlocksTwice: measure(tasks => { studyBlocks(tasks); studyBlocks(tasks); }, fresh),
  studyBlocksRebuiltTwice: measure(([a, b]) => { studyBlocks(a); studyBlocks(b); }, () => [fresh(), fresh()]),
  studyBlocksCached: measure(studyBlocks),
  calendarActivity: measure(() => buildCalendarActivity(rows, { today })),
  dayTasks: measure(() => calendarDayTasks(rows, today, { today })),
  monthWithPreparedBlocks: measure(() => renderCalendar(calendar)),
  weekWithPreparedBlocks: measure(() => renderCalendar({ ...calendar, mode: "week" })),
}));
