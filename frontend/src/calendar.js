import { isNotice, sortTasks } from "./task-model.js";
import { classMarkup } from "./timetable.js";
import { studyChip, studyTasksByDay } from "./study-plan.js";
import { courseIdentity, renderCourseBadge, renderCourseDot } from "./course-identity.js";
import { buildCalendarActivity, calendarDayAppearance, activitySummary } from "./calendar-activity.js";

const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];
const DAY_MS = 86400000;
// The grid shows only what is still open; finished work lives in the day panel.
const ACTIVITY_KINDS = [["overdue", "已逾期"], ["pending", "待完成"], ["study", "学习安排"]];

export function renderCalendarActivityLegend() {
  return `<div class="calendar-activity-legend" aria-label="任务活动图例"><div class="calendar-activity-keys">${ACTIVITY_KINDS.map(([kind, label]) => `<span class="calendar-activity-key"><span class="calendar-activity-cell" data-activity="${kind}" data-level="3" aria-hidden="true"></span>${label}</span>`).join("")}</div><p title="按逾期、待完成、学习安排的顺序取色。红蓝日期旁的紫点表示当天也有学习安排，同一任务分多段只计一次。">颜色越深，任务越多</p></div>`;
}

function readDate(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(value || ""))) return null;
  const date = new Date(`${value}T00:00:00.000Z`);
  return Number.isFinite(date.getTime()) &&
    date.toISOString().slice(0, 10) === value
    ? date
    : null;
}

function isoDate(date) {
  return date.toISOString().slice(0, 10);
}

function addDays(date, count) {
  return new Date(date.getTime() + count * DAY_MS);
}

function mondayOf(date) {
  return addDays(date, -((date.getUTCDay() + 6) % 7));
}

function accessibleDate(date) {
  return `${date.getUTCFullYear()} 年 ${date.getUTCMonth() + 1} 月 ${date.getUTCDate()} 日，星期${WEEKDAYS[(date.getUTCDay() + 6) % 7]}`;
}

export function renderAgendaWeek(selectedDate, today, icon) {
  const selected = readDate(selectedDate);
  if (!selected) return "";
  const month = `${selected.getUTCFullYear()} 年 ${selected.getUTCMonth() + 1} 月`;
  const monday = mondayOf(selected);
  const days = WEEKDAYS.map((weekday, index) => {
    const date = addDays(monday, index);
    const iso = isoDate(date);
    const isToday = iso === today;
    return `<button type="button" data-agenda-day="${iso}" aria-pressed="${iso === selectedDate}"
      aria-label="${accessibleDate(date)}${isToday ? "，今天" : ""}"${isToday ? ' aria-current="date"' : ""}>
      <span aria-hidden="true">${isToday ? "今" : weekday}</span><strong>${date.getUTCDate()}</strong></button>`;
  });
  return `<nav class="agenda-week" aria-label="当日议程选日">
    <div class="agenda-week-heading">
      <button type="button" class="agenda-month" data-action="agenda-month" aria-controls="calendar-grid" aria-label="展开 ${month}整月日历">${month}${icon("chevron")}</button>
      <div class="agenda-week-arrows">
        <button type="button" class="icon-button" data-action="agenda-prev-week" aria-label="查看上一周的同一天">${icon("chevron", "flip")}</button>
        <button type="button" class="icon-button" data-action="agenda-next-week" aria-label="查看下一周的同一天">${icon("chevron")}</button>
      </div>
    </div>
    <div class="agenda-week-days">${days.join("")}</div>
  </nav>`;
}

function fallbackEscape(value) {
  return String(value ?? "").replace(
    /[&<>"']/g,
    (char) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        char
      ],
  );
}

/**
 * Render dated tasks. The caller owns filtering, navigation, and the selected-day panel.
 * Handle data-calendar-day to select a date and data-task-open to open a task.
 */
export function renderCalendar({
  tasks = [],
  classes = [],
  studies = [],
  activityTasks = tasks,
  anchorDate,
  mode = "month",
  selectedDate,
  today,
  now = new Date(),
  allowDateDrag = false,
  escapeHtml = fallbackEscape,
} = {}) {
  const anchor =
    readDate(anchorDate) ||
    readDate(today) ||
    readDate(new Date().toISOString().slice(0, 10));
  const selectedISO = readDate(selectedDate) ? selectedDate : isoDate(anchor);
  const todayISO = readDate(today) ? today : "";
  const isWeek = mode === "week";
  const byDate = new Map();
  const studiesByDay = studyTasksByDay(studies);
  const activity = buildCalendarActivity(activityTasks, { today: todayISO || isoDate(anchor), now });

  for (const task of Array.isArray(tasks) ? tasks : []) {
    if (task.status === "done" || task.status === "completed" || !readDate(task.due)) continue;
    if (!byDate.has(task.due)) byDate.set(task.due, []);
    byDate.get(task.due).push(task);
  }
  for (const [date, members] of byDate) byDate.set(date, sortTasks(members));

  function taskButton(task, date) {
    const time = task.dueTime ? String(task.dueTime) : "";
    const notice = isNotice(task);
    const course = courseIdentity(task.course);
    const label = `${notice ? "通知关键时间：" : "任务时间："}${task.title}，课程：${course.label || "未分类"}，${accessibleDate(date)}${time ? ` ${time}` : ""}`;
    const drag = allowDateDrag && task.status !== "done"
      ? ` data-calendar-drag-task="${escapeHtml(task.id)}" title="点击查看${notice ? "通知" : "任务"}，拖到其他日期更改${notice ? "关键日期" : "任务日期"}"` : "";
    return `<button type="button" class="calendar-task${notice ? " is-notice" : ""}" data-task-open="${escapeHtml(task.id)}"${drag} aria-label="${escapeHtml(label)}"><span class="calendar-task-context">${notice ? '<span class="notice-label">通知</span>' : ""}${time ? `<span class="calendar-task-time">${escapeHtml(time)}</span>` : ""}${renderCourseBadge(task.course, { compact: true })}</span><span class="calendar-task-title">${escapeHtml(task.title)}</span></button>`;
  }

  function day(date, index) {
    const iso = isoDate(date);
    const members = byDate.get(iso) || [];
    const lessons = classes.filter(event => event.date === iso);
    const study = studiesByDay.get(iso);
    // A task due on its study day already has a draggable deadline entry.
    const studyTasks = [];
    let planned = 0;
    if (study) {
      const dueIds = new Set(members.map(task => task.id));
      for (const [taskId, slots] of study.tasks) {
        if (!dueIds.has(taskId)) studyTasks.push(slots);
        if (slots.some(slot => !slot.done)) planned++;
      }
    }
    const total = members.length + lessons.length + studyTasks.length;
    const counts = { ...activity.get(iso), done: 0, study: planned };
    const activityText = [
      !study || counts.pending || counts.overdue ? activitySummary(counts) : "",
      study ? `${study.count}段学习安排` : "",
    ].filter(Boolean).join("，");
    const appearance = calendarDayAppearance(counts);
    const appearanceAttrs = appearance ? ` data-activity-kind="${appearance.kind}" data-activity-count="${appearance.count}" data-activity-level="${appearance.level}"` : "";
    const isToday = iso === todayISO;
    const isSelected = iso === selectedISO;
    const isOtherMonth = !isWeek && date.getUTCMonth() !== anchor.getUTCMonth();
    const dayClasses = [
      "calendar-day",
      isToday && "is-today",
      isSelected && "is-selected",
      isOtherMonth && "is-other-month",
      planned > 0 && "has-study",
    ]
      .filter(Boolean)
      .join(" ");
    const unit = members.some(isNotice) ? "条内容" : "项任务";
    const dayCourses = [...new Map(members.map(task => [courseIdentity(task.course).key, task.course])).values()];
    const courseNames = dayCourses.map(course => courseIdentity(course).label || "未分类");
    const label = `${accessibleDate(date)}${isToday ? "，今天" : ""}，${members.length ? `${members.length} ${unit}` : "无截止内容"}，${activityText}${lessons.length ? `，${lessons.length}节课程` : ""}${courseNames.length ? `，课程：${courseNames.join("、")}` : ""}`;
    const courseDots = !isWeek && dayCourses.length
      ? `<span class="calendar-day-course-dots" aria-hidden="true">${dayCourses.slice(0, 3).map(renderCourseDot).join("")}</span>`
      : "";
    const weekday = isWeek
      ? `<span class="calendar-day-weekday">星期${WEEKDAYS[index]}</span>`
      : "";
    const mobileCount = total
      ? `<span class="calendar-day-mobile-count">${total} 项</span>`
      : '<span class="calendar-day-mobile-count calendar-day-mobile-empty" aria-hidden="true">·</span>';
    const count =
      isWeek && total
        ? `<span class="calendar-day-count">${total} 项</span>`
        : "";
    const visible = isWeek ? members : members.slice(0, 2);
    // Deadline summaries keep the first slot used by compact-cell visibility rules.
    const visibleLessons = isWeek ? lessons : lessons.slice(0, 2 - visible.length);
    const visibleStudy = isWeek ? studyTasks : studyTasks.slice(0, 2 - visible.length - visibleLessons.length);
    const hidden = total - visible.length - visibleLessons.length - visibleStudy.length;
    const overflow =
      !isWeek && hidden > 0
        ? `<button type="button" class="calendar-more" data-calendar-day="${iso}" aria-label="查看 ${accessibleDate(date)}的全部 ${total} ${lessons.length || studyTasks.length ? '项内容' : unit}">+${hidden} 项</button>`
        : "";
    const taskPreviews = visible.map((task) => taskButton(task, date)).join('');
    const coursePreviews = visibleLessons.map(event => classMarkup(event, escapeHtml)).join('');
    const studyPreviews = visibleStudy.map(slots => studyChip(slots, escapeHtml)).join('');
    const previews = isWeek ? coursePreviews + studyPreviews + taskPreviews : taskPreviews + coursePreviews + studyPreviews;
    const empty =
      (isWeek && !total
        ? '<p class="calendar-day-empty">无截止内容</p>'
        : "");
    return `<section class="${dayClasses}" data-calendar-drop-date="${iso}"${appearanceAttrs} role="listitem" aria-label="${escapeHtml(accessibleDate(date))}"><button type="button" class="calendar-date-button" data-calendar-day="${iso}" aria-label="${escapeHtml(label)}" title="${escapeHtml(activityText)}" aria-pressed="${isSelected}">${weekday}<span class="calendar-day-number"${isToday ? ' aria-current="date"' : ""}>${date.getUTCDate()}</span>${count}${!isWeek ? mobileCount : ""}${courseDots}</button><div class="calendar-day-tasks">${previews}${overflow}${empty}</div></section>`;
  }

  if (isWeek) {
    const start = mondayOf(anchor);
    const end = addDays(start, 6);
    return `<div class="calendar-view calendar-week" role="list" aria-label="${start.getUTCFullYear()} 年 ${start.getUTCMonth() + 1} 月 ${start.getUTCDate()} 日至 ${end.getUTCFullYear()} 年 ${end.getUTCMonth() + 1} 月 ${end.getUTCDate()} 日，截止日程">${Array.from({ length: 7 }, (_, index) => day(addDays(start, index), index)).join("")}</div>`;
  }

  const first = new Date(
    Date.UTC(anchor.getUTCFullYear(), anchor.getUTCMonth(), 1),
  );
  const last = new Date(
    Date.UTC(anchor.getUTCFullYear(), anchor.getUTCMonth() + 1, 0),
  );
  const start = mondayOf(first);
  const count =
    Math.ceil(((last.getTime() - start.getTime()) / DAY_MS + 1) / 7) * 7;
  return `<div class="calendar-view calendar-month" style="--calendar-weeks: ${count / 7}" aria-label="${anchor.getUTCFullYear()} 年 ${anchor.getUTCMonth() + 1} 月任务日历"><div class="calendar-weekdays" aria-hidden="true">${WEEKDAYS.map((weekday) => `<span>${weekday}</span>`).join("")}</div><div class="calendar-month-grid" role="list">${Array.from({ length: count }, (_, index) => day(addDays(start, index), index % 7)).join("")}</div></div>`;
}
