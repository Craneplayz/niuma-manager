import { readFileSync } from "node:fs";

// Read a fresh copy so scenarios can safely edit nested contract examples.
export function example(path) {
  return JSON.parse(readFileSync(new URL(`../../../contracts/${path}.json`, import.meta.url)));
}

const rows = (length, make) => Array.from({ length }, (_, i) => make(i + 1));
const day = n => new Date(Date.UTC(2026, 11, n)).toISOString().slice(0, 10);
const at = (date, time) => `${date}T${time}:00+08:00`;
const step = n => ({
  id: `s${n}`, title: `步骤 ${n}`, status: "pending", estimatedMinutes: 30,
  dependsOn: n > 1 ? [`s${n - 1}`] : [],
});
const task = (id, title) => ({
  id, title, course: "合成课", status: "not_started", content_type: "task",
  due: { date: day(22), precision: "date" }, subtasks: [], plans: [],
});

function edgeTasks() {
  const startAt = at(day(15), "23:30");
  const endAt = at(day(16), "00:30");
  return [
    { ...task("null-step", "空步骤"), subtasks: [null] },
    { ...task("bad-dependency", "旧依赖"), subtasks: [{ ...step(1), dependsOn: "s0" }] },
    { ...task("legacy", "旧安排"), plans: [{ id: "old", startAt }] },
    { ...task("overnight", "跨零点"), plans: [{ id: "night", startAt, endAt }] },
    { ...task("event", "仅活动时间"), due: null, eventAt: { date: day(14), time: "16:00", precision: "datetime" } },
  ];
}

// Counts are independent. Steps and plans are per task, feedback marks the first N
// tasks complete. Edge records are opt-in and added *after* the requested rows.
export function makeWorkspace({
  owner = "synthetic-1", generation = 0, version = 1, tasks = 2, notices = 0,
  steps = 0, plans = 0, timetables = 0, feedback = 0, ask = false, edges = false,
} = {}) {
  for (const [key, count] of Object.entries({ tasks, notices, steps, plans, timetables, feedback })) {
    if (!Number.isSafeInteger(count) || count < 0) throw new RangeError(key);
  }
  if (feedback > tasks || timetables > 8) throw new RangeError("Too many feedback records or timetables");
  const value = rows(tasks, n => {
    const item = task(`task-${n}`, `合成任务 ${n}`);
    if (n <= feedback) Object.assign(item, { status: "completed", completedAt: day(10) });
    item.subtasks = rows(steps, step);
    item.plans = rows(plans, i => ({
      id: `block-${n}-${i}`, title: item.title, origin: "ai", isLocked: false,
      proposalId: `proposal-${n}`, stepId: item.subtasks[i - 1]?.id ?? null,
      startAt: at(day(13 + i), "19:00"), endAt: at(day(13 + i), "19:30"),
    }));
    return item;
  });
  const answers = rows(feedback, n => ({
    taskId: value[n - 1].id, actualMinutes: n === 1 ? 12.5 : 20, recordedAt: at(day(10), "19:30"),
  }));
  value.push(...rows(notices, n => ({
    ...task(`notice-${n}`, `合成通知 ${n}`), content_type: "notice", planningExcluded: true,
  })));
  if (edges) value.push(...edgeTasks());
  const tables = rows(timetables, n => ({
    ...example("timetable/examples").value[0], id: n.toString(16).padStart(24, "0"),
    firstMonday: day(7 + 21 * (n - 1)), lastDate: day(6 + 21 * n),
  }));
  return {
    taskWriteOwner: owner, taskWriteGeneration: generation, taskWriteDelta: true, taskUpdates: true,
    tasks: { value, version }, timetable: { value: tables, version: Number(timetables > 0) },
    feedback: { value: answers, version: Number(feedback > 0) },
    preferences: { value: { askCompletionMinutes: ask }, version: 1 },
  };
}
