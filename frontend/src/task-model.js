import { zonedParts } from "./candidate-data.js";

const DAY_MS = 86_400_000;

export const isNotice = (task) => task.content_type === "notice";

export const taskEditSnapshot = (task) => JSON.stringify([
  task.title || "", task.course || "", task.due || "", task.dueTime || "", task.notes || "", task.content_type || "task",
]);

export function assertCurrentTaskEdit(task, snapshot) {
  if (!task || taskEditSnapshot(task) !== snapshot)
    throw new Error("任务内容已变化，请取消编辑后重新打开；当前草稿仍保留。");
}

function readDate(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(value || ""))) return null;
  const date = new Date(`${value}T00:00:00.000Z`);
  return Number.isFinite(date.getTime()) &&
    date.toISOString().slice(0, 10) === value
    ? date
    : null;
}

// Older workspaces store ISO strings. An offset denotes an instant, while
// a clock without an offset already denotes Beijing time.
export function dueParts(value) {
  if (typeof value !== "string") return { date: value?.date || "", time: value?.time || "" };
  const match = /^(\d{4}-\d{2}-\d{2})(?:T([01]\d|2[0-3]):([0-5]\d)(?::[0-5]\d(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$/.exec(value);
  if (!match || !readDate(match[1])) return { date: "", time: "" };
  const [, date, hour, minute, zone] = match;
  if (!hour) return { date, time: "" };
  if (!zone) return { date, time: `${hour}:${minute}` };
  const stamp = new Date(value);
  if (!Number.isFinite(stamp.getTime())) return { date: "", time: "" };
  const p = zonedParts(stamp);
  return { date: `${p.year}-${p.month}-${p.day}`, time: `${p.hour}:${p.minute}` };
}

function dueOf(task) {
  const date = typeof task.due === "string" ? task.due : task.due?.date;
  return readDate(date) ? date : "";
}

export function taskDueTime(task) {
  const time = typeof task.dueTime === "string" ? task.dueTime
    : task.due?.precision === "date" ? "" : task.due?.time;
  return /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(time || "") ? time : "";
}

export function todayKey(now = new Date()) {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

export function isTaskOverdue(task, today, now) {
  if (isNotice(task) || task.reviewCandidateId || task.recycleBin ||
      ["done", "completed", "cancelled"].includes(task.status)) return false;
  const date = dueOf(task);
  if (!date || date !== today) return Boolean(date && date < today);
  const time = taskDueTime(task);
  if (!time || !(now instanceof Date) || todayKey(now) !== today) return false;
  return now.getHours() * 60 + now.getMinutes() >= Number(time.slice(0, 2)) * 60 + Number(time.slice(3));
}

export function shiftDay(date, days) {
  const parsed = readDate(date);
  if (!parsed || !Number.isFinite(days)) return "";
  return new Date(parsed.getTime() + Math.trunc(days) * DAY_MS)
    .toISOString()
    .slice(0, 10);
}

const taskNames = new Intl.Collator("zh-CN-u-co-pinyin", { numeric: true, sensitivity: "base" });

function sortText(value) {
  return String(value ?? "").normalize("NFKC").trim();
}

// Convert Chinese numbers only inside an explicit lecture, chapter or assignment number.
function titleSortKey(title) {
  return sortText(title).replace(
    /(第)([零〇一二两三四五六七八九十百千]+)(?=部分|单元|[讲章节课周次题])|(实验|作业|练习|习题)([零〇一二两三四五六七八九十百千]+)(?=$|[\s\p{P}])/gu,
    (_, ordinal, number, kind, index) => {
      const digits = "零一二三四五六七八九";
      const units = { 十: 10, 百: 100, 千: 1000 };
      let total = 0, part = "";
      for (const char of (number || index).replaceAll("〇", "零").replaceAll("两", "二")) {
        if (units[char]) {
          total += Number(part || 1) * units[char];
          part = "";
        } else {
          part += digits.indexOf(char);
        }
      }
      return (ordinal || kind) + (total + Number(part));
    },
  );
}

export function sortTasks(tasks) {
  // Parse each deadline once per sort, including mutable tasks edited in the calendar.
  const rows = (Array.isArray(tasks) ? tasks : []).map(task => ({
    task, done: task.status === "done", due: dueOf(task), time: taskDueTime(task) || "99:99",
    course: sortText(task.course), title: titleSortKey(task.title),
    source: sortText(task.source) || "手动添加", id: String(task.id ?? ""),
  }));
  rows.sort((a, b) => {
    if (a.done !== b.done) return a.done ? 1 : -1;
    if (a.due !== b.due) return !a.due ? 1 : !b.due ? -1 : a.due.localeCompare(b.due);
    if (a.time !== b.time) return a.time.localeCompare(b.time);
    if (Boolean(a.course) !== Boolean(b.course)) return a.course ? -1 : 1;
    const order = taskNames.compare(a.course, b.course)
      || taskNames.compare(a.title, b.title)
      || taskNames.compare(a.source, b.source)
      || taskNames.compare(a.id, b.id);
    if (order || a.id === b.id) return order;
    return a.id < b.id ? -1 : 1;
  });
  return rows.map(row => row.task);
}

export function countTaskScopes(tasks, today = todayKey()) {
  const nearEnd = shiftDay(today, 7);
  let done = 0, near = 0;
  for (const task of tasks) {
    if (task.status === "done") done++;
    else {
      const due = dueOf(task);
      if (due && due <= nearEnd) near++;
    }
  }
  return { all: tasks.length - done, near, done };
}

export function filterTasks(
  tasks,
  {
    scope = "all",
    query = "",
    course = "",
    source = "",
    kind = "",
    dateFrom = "",
    dateTo = "",
    today = todayKey(),
  } = {},
) {
  const baseDay = readDate(today) ? today : todayKey();
  const nearEnd = shiftDay(baseDay, 7);
  const from = readDate(dateFrom) ? dateFrom : "";
  const to = readDate(dateTo) ? dateTo : "";
  const words = String(query)
    .trim()
    .toLocaleLowerCase()
    .split(/\s+/)
    .filter(Boolean);
  const result = (Array.isArray(tasks) ? tasks : []).filter((task) => {
    const notice = isNotice(task);
    const done = task.status === "done";
    // Notices live in the same list as tasks: unread ones stay with open work,
    // read ones join the completed items. "notices" remains as a filter scope.
    if (scope === "notices") {
      if (!notice) return false;
    } else if (scope === "calendar") {
      if (!notice && done) return false;
    } else if (scope === "done" ? !done : done) return false;
    if (kind === "notice" && !notice || kind === "task" && notice) return false;
    if (scope === "near" || from || to) {
      const due = dueOf(task);
      if (!due || scope === "near" && due > nearEnd || from && due < from || to && due > to) return false;
    }
    if (course && task.course !== course) return false;
    if (source && (task.source || "手动添加") !== source)
      return false;
    if (words.length) {
      const haystack = [task.title, task.course, task.source || "手动添加"]
        .filter(Boolean)
        .join(" ")
        .toLocaleLowerCase();
      if (!words.every((word) => haystack.includes(word))) return false;
    }
    return true;
  });
  return sortTasks(result);
}

export function groupTasks(tasks, today = todayKey(), now = new Date(), sorted = false) {
  const day = readDate(today) ? today : todayKey();
  const tomorrow = shiftDay(day, 1),
    nearEnd = shiftDay(day, 7);
  const groups = [
    { label: "未读通知", tone: "notices", tasks: [] },
    { label: "已逾期", tone: "overdue", tasks: [] },
    { label: "今天", tone: "today", tasks: [] },
    { label: "明天", tone: "tomorrow", tasks: [] },
    { label: "未来 7 天", tone: "upcoming", tasks: [] },
    { label: "之后", tone: "future", tasks: [] },
    { label: "无截止日期", tone: "undated", tasks: [] },
  ];
  for (const task of sorted ? tasks : sortTasks(tasks)) {
    const due = dueOf(task);
    const index = !due
      ? isNotice(task) && task.status !== "done" ? 0 : 6
      : due < day || isTaskOverdue(task, day, now)
        ? 1
        : due === day
          ? 2
          : due === tomorrow
            ? 3
            : due <= nearEnd
              ? 4
              : 5;
    groups[index].tasks.push(task);
  }
  return groups.filter((group) => group.tasks.length);
}

export function deadlineLabel(task, today = todayKey()) {
  const due = dueOf(task);
  if (!due) return "无截止日期";
  const day = readDate(today) ? today : todayKey();
  const [year, month, date] = due.split("-");
  const label =
    due === day
      ? "今天"
      : due === shiftDay(day, 1)
        ? "明天"
        : `${year === day.slice(0, 4) ? "" : `${year} 年 `}${Number(month)} 月 ${Number(date)} 日`;
  const time = taskDueTime(task);
  return `${label}${time ? ` ${time}` : ""}`;
}

// How pressing an open task's deadline is, for colouring its label:
// overdue, today, soon (within three days), later, or none (undated / done / notice).
export function deadlineUrgency(task, today = todayKey(), now = new Date()) {
  if (isNotice(task) || ["done", "completed", "cancelled"].includes(task.status)) return "none";
  const due = dueOf(task);
  if (!due) return "none";
  if (isTaskOverdue(task, today, now)) return "overdue";
  if (due === today) return "today";
  return due <= shiftDay(today, 3) ? "soon" : "later";
}

// Counts for the page heading: open tasks due today, due in the next seven
// days (today included) and already overdue. Notices are not deadlines.
export function deadlineSummary(tasks, today = todayKey(), now = new Date()) {
  const weekEnd = shiftDay(today, 6);
  const summary = { overdue: 0, today: 0, week: 0 };
  for (const task of tasks) {
    const urgency = deadlineUrgency(task, today, now);
    if (urgency === "none") continue;
    if (urgency === "overdue") { summary.overdue++; continue; }
    const due = dueOf(task);
    if (due === today) summary.today++;
    if (due <= weekEnd) summary.week++;
  }
  return summary;
}
