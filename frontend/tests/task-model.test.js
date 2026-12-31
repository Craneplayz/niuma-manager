import test from "node:test";
import assert from "node:assert/strict";
import {
  countTaskScopes,
  deadlineLabel,
  filterTasks,
  groupTasks,
  shiftDay,
  sortTasks,
  todayKey,
} from "../src/task-model.js";
import { renderCalendar } from "../src/calendar.js";
import { renderTaskDrawer } from "../src/task-drawer.js";
import {
  renderDayPanel,
  renderTaskList,
  renderTaskRow,
} from "../src/task-views.js";

const today = "2026-12-28";
const tasks = [
  {
    id: "undated",
    title: "整理资料",
    status: "todo",
    due: "",
    dueTime: "",
    course: "数据结构",
    source: "文本",
  },
  {
    id: "late",
    title: "补交报告",
    status: "doing",
    due: "2026-12-27",
    dueTime: "23:59",
    course: "数据结构",
    source: "教学网",
  },
  {
    id: "today-late",
    title: "提交实验",
    status: "todo",
    due: today,
    dueTime: "20:00",
    course: "数据结构",
    source: "教学网",
  },
  {
    id: "today-early",
    title: "预习报告",
    status: "todo",
    due: today,
    dueTime: "08:30",
    course: "物理",
    source: "文本",
  },
  {
    id: "tomorrow",
    title: "完成阅读",
    status: "todo",
    due: "2026-12-29",
    dueTime: "",
    course: "英语",
    source: "教学网",
  },
  {
    id: "week",
    title: "提交作业",
    status: "todo",
    due: "2027-01-04",
    dueTime: "",
    course: "物理",
    source: "教学网",
  },
  {
    id: "future",
    title: "课程论文",
    status: "todo",
    due: "2027-01-05",
    dueTime: "",
    course: "英语",
    source: "文本",
  },
  {
    id: "done",
    title: "已完成旧作业",
    status: "done",
    due: "2026-12-01",
    dueTime: "",
    course: "物理",
    source: "教学网",
  },
];
const ids = (list) => list.map((task) => task.id);
const calendarDates = (html) =>
  [
    ...html.matchAll(
      /class="calendar-date-button" data-calendar-day="([^"]+)"/g,
    ),
  ].map((match) => match[1]);

test("task scopes include overdue deadlines and the seventh day, but exclude completed and undated tasks from near", () => {
  assert.deepEqual(ids(filterTasks(tasks, { scope: "near", today })), [
    "late",
    "today-early",
    "today-late",
    "tomorrow",
    "week",
  ]);
  assert.deepEqual(ids(filterTasks(tasks, { scope: "done", today })), ["done"]);
  assert.equal(filterTasks(tasks, { scope: "all", today }).length, 7);
});

test("combined query, course, source, and inclusive date filters preserve deadline order", () => {
  assert.deepEqual(
    ids(
      filterTasks(tasks, {
        query: "报告 数据结构",
        course: "数据结构",
        source: "教学网",
        today,
      }),
    ),
    ["late"],
  );
  assert.deepEqual(
    ids(filterTasks(tasks, { dateFrom: today, dateTo: "2026-12-29", today })),
    ["today-early", "today-late", "tomorrow"],
  );
  assert.deepEqual(
    filterTasks(tasks, { dateFrom: "2027-01-06", dateTo: "2027-01-04", today }),
    [],
  );
  const manual = [
    { id: "manual", title: "整理资料", notes: "隐藏的原文", status: "todo" },
  ];
  assert.deepEqual(ids(filterTasks(manual, { source: "手动添加", today })), [
    "manual",
  ]);
  assert.deepEqual(filterTasks(manual, { query: "隐藏的原文", today }), []);
  const namedAll = [
    { id: "named-all", title: "任务", course: "all", source: "all", status: "todo" },
    ...manual,
  ];
  assert.deepEqual(ids(filterTasks(namedAll, { course: "all", source: "all", today })), ["named-all"]);
});

test("list orders deadline ties by course, natural title, displayed source, then stable ID", () => {
  const base = { status: "todo", due: today, title: "ICS小班研讨题-第十讲", course: "计算机", source: "教学网" };
  const entries = [
    ["completed", { status: "done", due: "2000-01-01" }],
    ["undated", { due: "" }],
    ["no-course", { course: "  ", title: "A" }],
    ["math", { course: "数学", title: "A" }],
    ["manual", { source: null }],
    ["id10", { title: " ＩＣＳ小班研讨题-第１０讲 " }],
    ["id2", { title: "ics小班研讨题-第10讲" }],
    ["third", { title: "ICS小班研讨题-第3讲", source: "微信" }],
    ["second", { title: "ICS小班研讨题-第二讲" }],
    ["timed", { dueTime: "23:59", course: "" }],
  ].map(([id, fields]) => ({ ...base, id, ...fields }));
  const expected = ["timed", "second", "third", "id2", "id10", "manual", "math", "no-course", "undated", "completed"];
  assert.deepEqual(ids(sortTasks(entries)), expected);
  assert.deepEqual(ids(sortTasks(entries.reverse())), expected);
});

test("assignment and lab numbers sort by value", () => {
  for (const titles of [["实验二", "实验十一", "实验100"], ["Lab 2", "lab 10", "Lab 20"]]) {
    const input = titles.map((title, index) => ({ title, id: String(9 - index) })).reverse();
    assert.deepEqual(sortTasks(input).map(task => task.title), titles);
  }
});

test("grouping uses all six deadline buckets across a year boundary and sorting never mutates input", () => {
  const originalIds = ids(tasks);
  const grouped = groupTasks(filterTasks(tasks, { today }), today, new Date(`${today}T00:00:00`));
  assert.deepEqual(
    grouped.map((group) => group.tone),
    ["overdue", "today", "tomorrow", "upcoming", "future", "undated"],
  );
  assert.deepEqual(ids(grouped[1].tasks), ["today-early", "today-late"]);
  assert.deepEqual(ids(grouped[3].tasks), ["week"]);
  sortTasks(tasks);
  assert.deepEqual(ids(tasks), originalIds);
});

test("date arithmetic handles leap years and year rollover without accepting impossible dates", () => {
  assert.equal(shiftDay("2024-02-28", 1), "2024-02-29");
  assert.equal(shiftDay("2026-12-31", 1), "2027-01-01");
  assert.equal(shiftDay("2027-01-01", -1), "2026-12-31");
  assert.equal(shiftDay("2026-02-30", 1), "");
  assert.match(todayKey(), /^\d{4}-\d{2}-\d{2}$/);
  assert.equal(groupTasks([{ id: "bad", due: "2026-02-30", status: "todo" }], today)[0].tone, "undated");
  assert.equal(deadlineLabel(tasks[2], today), "今天 20:00");
  assert.equal(deadlineLabel(tasks[4], today), "明天");
  assert.equal(deadlineLabel(tasks[5], today), "2027 年 1 月 4 日");
  assert.equal(deadlineLabel(tasks[0], today), "无截止日期");
});

test("calendar is a Monday-first deadline projection that handles leap months and cross-year weeks", () => {
  const month = renderCalendar({ tasks, anchorDate: "2026-10-14", today });
  assert.equal(calendarDates(month)[0], "2026-09-28");
  assert.equal(calendarDates(month).at(-1), "2026-11-01");
  assert.equal(calendarDates(month).length, 35);
  const leap = calendarDates(
    renderCalendar({ anchorDate: "2024-02-14", today }),
  );
  assert.ok(leap.includes("2024-02-29"));
  const week = calendarDates(
    renderCalendar({ anchorDate: "2026-12-31", mode: "week", today }),
  );
  assert.deepEqual(week, [
    "2026-12-28",
    "2026-12-29",
    "2026-12-30",
    "2026-12-31",
    "2027-01-01",
    "2027-01-02",
    "2027-01-03",
  ]);
  assert.doesNotMatch(month, /data-task-open="undated"/);
  for (const mode of ["month", "week"]) {
    const html = renderCalendar({ tasks, anchorDate: today, mode, today });
    assert.doesNotMatch(html, /data-task-open="done"/);
  }
});

test("calendar caps summaries, exposes the remainder, escapes imported task content, and has no nested buttons", () => {
  const crowded = [
    {
      id: 'quoted"id',
      title: "<img src=x>",
      status: "todo",
      due: today,
      dueTime: "08:00",
    },
    {
      id: "two",
      title: "第二项",
      status: "todo",
      due: today,
      dueTime: "09:00",
    },
    {
      id: "three",
      title: "第三项",
      status: "todo",
      due: today,
      dueTime: "10:00",
    },
  ];
  const html = renderCalendar({
    tasks: crowded,
    anchorDate: today,
    selectedDate: today,
    today,
  });
  assert.equal((html.match(/data-task-open=/g) || []).length, 2);
  assert.match(html, /\+1 项/);
  assert.match(html, /&lt;img/);
  assert.match(html, /data-task-open="quoted&quot;id"/);
  assert.doesNotMatch(html, /<img/);
  const stack = [];
  for (const match of html.matchAll(/<\/?button\b[^>]*>/g)) {
    if (match[0].startsWith("</")) assert.equal(stack.pop(), "button");
    else {
      assert.equal(stack.length, 0);
      stack.push("button");
    }
  }
  assert.equal(stack.length, 0);
});

test("task and day renderers use string ids, expose completion, and keep completed work out of overdue sections", () => {
  const malicious = {
    id: 'source"task',
    title: "<script>alert(1)</script>",
    status: "doing",
    due: today,
    dueTime: "",
    course: "<b>课程</b>",
    source: "教学网",
  };
  const row = renderTaskRow(malicious, { today });
  assert.match(row, /data-task-open="source&quot;task"/);
  assert.match(row, /data-task-complete="source&quot;task"/);
  assert.match(row, /&lt;script&gt;/);
  assert.doesNotMatch(row, /<script>|<b>/);
  const doneList = renderTaskList([tasks[7]], { today });
  assert.doesNotMatch(doneList, /已逾期/);
  assert.match(doneList, /aria-pressed="true"/);
  const panel = renderDayPanel({ tasks, selectedDate: today, today });
  assert.match(panel, /data-task-open="today-early"/);
  assert.doesNotMatch(panel, /data-task-open="undated"/);
  const undated = renderDayPanel({
    tasks,
    selectedDate: today,
    pane: "undated",
    today,
  });
  assert.match(undated, /data-task-open="undated"/);
  assert.doesNotMatch(undated, /data-task-open="today-early"/);
});

test("day panels show all due content and actual completion records without colour-priority controls", () => {
  const day = "2026-10-29", now = new Date(`${day}T12:00:00`);
  const record = (id, fields = {}) => ({ id, title: id, status: "todo", due: day, ...fields });
  const records = [
    record("later", { dueTime: "15:00" }),
    record("done-on-other-day", { status: "done", completedAt: "2026-10-28" }),
    record("read-note", { content_type: "notice", status: "done", dueTime: "10:00" }),
    record("date-only"),
    record("late", { dueTime: "09:00" }),
    record("done-today", { status: "done", completedAt: day, due: "2026-11-12", dueTime: "18:00" }),
    record("unknown-completion-day", { status: "done" }),
  ];
  const html = renderDayPanel({ tasks: records, activityTasks: records, selectedDate: day, today: day, now, allowDateDrag: true });
  const due = html.match(/<section class="day-panel-due"[\s\S]*?<\/section>/)?.[0] || "";
  const completed = html.match(/<section class="day-panel-completed"[\s\S]*?<\/section>/)?.[0] || "";
  const rowIds = markup => [...markup.matchAll(/data-task-id="([^"]+)"/g)].map(match => match[1]);
  assert.deepEqual(rowIds(due), ["late", "later", "date-only", "read-note"]);
  assert.deepEqual(rowIds(completed), ["done-today"]);
  assert.match(html, /待完成 2 项，已完成 1 项，已逾期 1 项/);
  assert.match(due.match(/<article[^>]*data-task-id="late"/)?.[0] || "", /is-overdue/);
  assert.doesNotMatch(due.match(/<article[^>]*data-task-id="later"/)?.[0] || "", /is-overdue/);
  assert.doesNotMatch(due.match(/<article[^>]*data-task-id="date-only"/)?.[0] || "", /is-overdue/);
  assert.doesNotMatch(completed, /data-calendar-drag-task|18:00/);
  assert.doesNotMatch(html, /calendar-priority|data-calendar-priority|优先显示|data-activity-group/);
});

test("notices share every scope with tasks: unread ones stay open, read ones are completed", () => {
  const mixed = [
    { id: "undated-task", title: "加群", status: "todo", due: "" },
    { id: "dated-notice", title: "公示结果", content_type: "notice", status: "todo", due: today },
    { id: "old-notice", title: "上课地点", content_type: "notice", status: "done", due: "" },
    { id: "done-task", title: "提交作业", content_type: "task", status: "done", due: today },
  ];
  assert.deepEqual(ids(filterTasks(mixed, { scope: "all", today })), ["dated-notice", "undated-task"]);
  assert.deepEqual(ids(filterTasks(mixed, { scope: "all", kind: "task", today })), ["undated-task"]);
  assert.deepEqual(ids(filterTasks(mixed, { scope: "all", kind: "notice", today })), ["dated-notice"]);
  assert.deepEqual(ids(filterTasks(mixed, { scope: "done", kind: "notice", today })), ["old-notice"]);
  assert.deepEqual(ids(filterTasks(mixed, { scope: "near", today })), ["dated-notice"]);
  assert.deepEqual(ids(filterTasks(mixed, { scope: "done", today })), ["done-task", "old-notice"]);
  assert.deepEqual(ids(filterTasks(mixed, { scope: "notices", today })), ["dated-notice", "old-notice"]);
  assert.deepEqual(ids(filterTasks(mixed, { scope: "calendar", today })), ["dated-notice", "undated-task", "old-notice"]);
  assert.deepEqual(ids(filterTasks(mixed, { scope: "notices", query: "公示", dateFrom: today, today })), ["dated-notice"]);
  assert.equal(mixed[2].status, "done");
});

test("notice lists put unread first and retain ascending key times within each read status without mutating stored order", () => {
  const notice = (id, due, dueTime = "", status = "todo", course = "数据结构") => ({
    id, title: `合成通知 ${id}`, content_type: "notice", due, dueTime, status, course,
  });
  const notices = [
    notice("20", "", "", "done", "物理"),
    notice("9", "2026-12-29"),
    notice("5", today),
    notice("4", today, "18:00", "done", "物理"),
    notice("10", today, "08:30", "todo", "物理"),
    notice("2", today, "08:30", "done"),
    notice("1", "2026-12-27", "18:00"),
    notice("30", "2026-02-30"),
  ];
  const saved = structuredClone(notices);
  const expected = ["1", "10", "5", "9", "30", "2", "4", "20"];
  const renderedIds = rows => [...renderTaskList(rows, { today }).matchAll(/data-task-open="([^"]+)"/g)]
    .map(match => match[1]);
  const filtered = filterTasks(notices, { scope: "notices", today });
  assert.deepEqual(ids(filtered), expected);
  assert.deepEqual(renderedIds(filtered), expected);
  assert.deepEqual(renderedIds(notices), expected);
  assert.deepEqual(notices, saved);
  assert.deepEqual(renderedIds(filterTasks(notices, { scope: "notices", query: "合成通知", course: "物理", today })), ["10", "4", "20"]);
  assert.deepEqual(renderedIds(filterTasks(notices, { scope: "notices", dateFrom: today, dateTo: today, today })), ["10", "5", "2", "4"]);
  const readChanged = notices.map(row => ({ ...row, status: row.status === "done" ? "todo" : "done" }));
  assert.deepEqual(renderedIds(filterTasks(readChanged, { scope: "notices", today })), ["2", "4", "20", "1", "10", "5", "9", "30"]);
});

test("notice lists and details expose synchronized reversible read controls without task completion wording", () => {
  const notice = { id: "notice", title: "停课通知", content_type: "notice", status: "done", due: "2026-12-27", notes: "课程暂停" };
  const list = renderTaskList([notice], { today });
  assert.match(list, /notice-label|关键时间/);
  assert.match(list, /data-task-complete="notice"[^>]*role="checkbox"[^>]*aria-checked="true"/);
  assert.match(list, /标记未阅读：停课通知/);
  assert.match(list, /is-read/);
  assert.doesNotMatch(list, /is-completed|is-overdue|已逾期|完成任务/);
  const drawer = renderTaskDrawer({ task: notice, escapeHtml: String, icon: () => "", deadlineLabel });
  assert.match(drawer, /通知详情|关键时间/);
  assert.match(drawer, /type="checkbox"[^>]*data-notice-read="notice"[^>]*checked/);
  assert.match(drawer, /已阅读/);
  assert.doesNotMatch(drawer, /完成任务|未完成/);
  const unread = { ...notice, status: "todo" };
  assert.match(renderTaskRow(unread, { today }), /role="checkbox"[^>]*aria-checked="false"/);
  assert.match(renderTaskRow(unread, { today }), /标记已阅读：停课通知/);
  const unreadDrawer = renderTaskDrawer({ task: unread, escapeHtml: String, icon: () => "", deadlineLabel });
  assert.match(unreadDrawer, /未阅读/);
  assert.doesNotMatch(unreadDrawer, /data-notice-read="notice"[^>]*checked/);
  const editing = renderTaskDrawer({ task: notice, editing: true, escapeHtml: String, icon: () => "", deadlineLabel });
  assert.match(editing, /编辑通知|关键日期|保存通知/);
  assert.doesNotMatch(editing, /截止日期|保存任务/);
});

test("month, week and day panels distinguish dated notices and retain undated notices", () => {
  const mixed = [tasks[2], { id: "notice", title: "考试地点", content_type: "notice", status: "done", due: today }, { id: "undated-notice", title: "上课教室", content_type: "notice", status: "todo", due: "" }];
  for (const mode of ["month", "week"]) {
    const markup = renderCalendar({ tasks: mixed, anchorDate: today, today, mode });
    // A read notice stays out of the grid; the day panel below still lists it.
    assert.doesNotMatch(markup, /通知关键时间：考试地点/);
    assert.match(markup, /任务时间：提交实验/);
    assert.doesNotMatch(markup, /data-task-open="undated-notice"/);
  }
  const panel = renderDayPanel({ tasks: mixed, selectedDate: today, today });
  assert.match(panel, /data-task-complete="today-late"/);
  assert.match(panel, /data-task-complete="notice"[^>]*role="checkbox"[^>]*aria-checked="true"/);
  const undated = renderDayPanel({ tasks: mixed, selectedDate: today, pane: "undated", today });
  assert.match(undated, /data-task-open="undated-notice"/);
  assert.match(undated, /data-task-complete="undated-notice"[^>]*role="checkbox"[^>]*aria-checked="false"/);
});

test("mixed near lists honor notice dates, read status and combined filters with shared overdue colors", () => {
  const notices = [
    { id: "past-notice", title: "教室调整", content_type: "notice", status: "todo", due: shiftDay(today, -1), course: "物理", source: "教学网" },
    { id: "week-notice", title: "分组公示", content_type: "notice", status: "todo", due: shiftDay(today, 7), course: "物理", source: "教学网" },
    { id: "future-notice", content_type: "notice", status: "todo", due: shiftDay(today, 8) },
    { id: "undated-notice", content_type: "notice", status: "todo", due: "" },
    { id: "invalid-notice", content_type: "notice", status: "todo", due: "2026-02-30" },
    { id: "read-notice", content_type: "notice", status: "done", due: today },
  ];
  const near = filterTasks([...tasks, ...notices], { scope: "near", today });
  assert.deepEqual(ids(near.filter(item => item.content_type === "notice")), ["past-notice", "week-notice"]);
  assert.deepEqual(ids(filterTasks(notices, { scope: "near", query: "公示", course: "物理", source: "教学网", dateFrom: today, dateTo: shiftDay(today, 7), today })), ["week-notice"]);
  const markup = renderTaskList(near, { today });
  assert.match(markup, />已逾期</);
  assert.match(markup, /class="task-row is-notice is-overdue" data-task-id="past-notice"/);
  assert.match(markup, /data-task-complete="past-notice"/);
});

test("tasks and notices share overdue styling for valid unread dates and clear it after completion", () => {
  for (const content_type of ["task", "notice"]) {
    const row = overrides => renderTaskRow({ id: "row", title: "合成内容", content_type, status: "todo", due: shiftDay(today, -1), ...overrides }, { today });
    assert.match(row({}), /is-overdue/);
    for (const overrides of [{ status: "done" }, { due: today }, { due: "" }, { due: "2026-02-30" }])
      assert.doesNotMatch(row(overrides), /is-overdue/);
  }
});

test("list rows and groups move confirmed tasks at the deadline minute and keep date-only and unconfirmed items in today", () => {
  const now = new Date(`${today}T12:00:00`);
  const task = (id, props = {}) => ({ id, title: id, status: "todo", due: today, dueTime: "12:00", ...props });
  const records = [
    task("deadline"), task("later", { dueTime: "12:01" }), task("date-only", { dueTime: "" }),
    task("notice", { content_type: "notice" }), task("review", { reviewCandidateId: "candidate" }),
  ];
  const groups = groupTasks(records, today, now);
  assert.deepEqual(groups.map(group => group.tone), ["overdue", "today"]);
  assert.deepEqual(ids(groups[0].tasks), ["deadline"]);
  const mixed = renderTaskList(records, { today, now });
  assert.match(mixed, /已逾期<span>1/);
  assert.match(mixed, /class="task-row is-overdue" data-task-id="deadline"/);
  assert.equal(mixed.match(/is-overdue/g).length, 1);
  assert.doesNotMatch(renderTaskList([task("finished", { status: "done" })], { today, now }), /is-overdue|已逾期/);
  const earlier = renderTaskList(records, { today, now: new Date(`${today}T11:59:59`) });
  assert.doesNotMatch(earlier, /已逾期|is-overdue/);
});

test("the calendar shows unread notices only, and the day panel puts unread before read", () => {
  const notices = [
    { id: "read", title: "早间已读", content_type: "notice", status: "done", due: today, dueTime: "08:00" },
    { id: "unread", title: "晚间未读", content_type: "notice", status: "todo", due: today, dueTime: "18:00" },
  ];
  for (const mode of ["month", "week"]) {
    const markup = renderCalendar({ tasks: notices, today, mode });
    assert.match(markup, /class="calendar-task is-notice"[^>]*data-task-open="unread"/);
    assert.doesNotMatch(markup, /data-task-open="read"/);
  }
  const day = renderDayPanel({ tasks: notices, selectedDate: today, today });
  assert.ok(day.indexOf('data-task-open="unread"') < day.indexOf('data-task-open="read"'));
});

test('task edits reject changed or removed records while allowing independent status and metadata updates',async()=>{
 const {taskEditSnapshot,assertCurrentTaskEdit}=await import('../src/task-model.js');
 const original={id:'task',title:'报告',notes:'提交 PDF',course:'概率论',due:'2026-10-20',dueTime:'18:00',status:'todo'};
 const snapshot=taskEditSnapshot(original);
 assert.doesNotThrow(()=>assertCurrentTaskEdit({...original,status:'done',serverMetadata:{updated:true}},snapshot));
 for(const change of [{title:'新标题'},{notes:'新的原文要求'},{course:'新课程'},{due:'2026-10-21'},{dueTime:'20:00'}]){
  assert.throws(()=>assertCurrentTaskEdit({...original,...change},snapshot),/内容已变化/);
 }
 assert.throws(()=>assertCurrentTaskEdit(undefined,snapshot),/内容已变化/);
});

test("unread notices join the task list; undated ones fold into one group at the top", () => {
  const event = { id: "rescheduled", status: "todo", content_type: "notice", recognitionHistory: [{noticeType:"postpone"}], due: today };
  const info = { id: "info", title: "成绩已公布", status: "todo", content_type: "notice" };
  const work = { id: "work", title: "作业", status: "todo", due: "" };
  assert.deepEqual(ids(filterTasks([info, event], { today })), [event.id, info.id]);
  const groups = groupTasks([work, info, event], today);
  assert.deepEqual(groups.map(group => group.tone), ["notices", "today", "undated"]);
  assert.deepEqual(ids(groups[0].tasks), [info.id]);
  const folded = renderTaskList([work, info, event], { today });
  assert.match(folded, /1 条未读通知/);
  assert.doesNotMatch(folded, /data-task-id="info"/);
  assert.match(renderTaskList([work, info, event], { today, noticesOpen: true }), /data-task-id="info"/);
  assert.deepEqual(ids(filterTasks([info, event], { scope: "notices", today })), [event.id, info.id]);
  assert.deepEqual(ids(filterTasks([{ ...event, status: "done" }], { today })), []);
});

test("task ranges and single times share ordering and become overdue at their displayed time", () => {
  const day = "2026-11-26";
  const shift = {id:"shift", status:"todo", due:day, dueTime:"14:00",
    sourceTimeRange:{start:"2026-11-26T14:00:00+08:00",end:"2026-11-26T18:00:00+08:00"}};
  const later = {id:"submit", status:"todo", due:day, dueTime:"15:00"};
  const before = groupTasks([later, shift], day, new Date(2026, 10, 26, 13, 59));
  assert.deepEqual(before.map(g => [g.label, ids(g.tasks)]), [["今天", ["shift", "submit"]]]);
  const atStart = groupTasks([later, shift], day, new Date(2026, 10, 26, 14, 0));
  assert.deepEqual(atStart.map(g => [g.label, ids(g.tasks)]), [["已逾期", ["shift"]], ["今天", ["submit"]]]);
  assert.deepEqual(ids(filterTasks([later, shift], {scope:"near", today:day})), ["shift","submit"]);
  assert.equal(deadlineLabel(shift, day), "今天 14:00");
});

test("navigation counts preserve the sorted filter membership and list markup", () => {
  const mixed = [...tasks, { id: "bad-date", due: "2026-02-30" },
    { id: "notice", content_type: "notice", due: { date: "2026-12-27" } },
    { id: "read", content_type: "notice", status: "done" }];
  const counts = countTaskScopes(mixed, today);
  for (const scope of ["all", "near", "done"]) {
    const visible = filterTasks(mixed, { scope, today });
    assert.equal(counts[scope], visible.length);
    assert.equal(renderTaskList(visible, { today, sorted: true }), renderTaskList(visible, { today }));
  }
});

test("deadline urgency colours open tasks by how soon they are due", async () => {
  const { deadlineUrgency, deadlineSummary } = await import("../src/task-model.js");
  const today = "2026-12-09", now = new Date(2026, 11, 9, 12, 0);
  const task = (due, extra = {}) => ({ id: due || "none", title: "t", due, status: "not_started", ...extra });
  assert.equal(deadlineUrgency(task("2026-12-08"), today, now), "overdue");
  assert.equal(deadlineUrgency(task("2026-12-09", { dueTime: "08:00" }), today, now), "overdue");
  assert.equal(deadlineUrgency(task("2026-12-09", { dueTime: "23:59" }), today, now), "today");
  assert.equal(deadlineUrgency(task("2026-12-12"), today, now), "soon");
  assert.equal(deadlineUrgency(task("2026-12-13"), today, now), "later");
  assert.equal(deadlineUrgency(task(""), today, now), "none");
  assert.equal(deadlineUrgency(task("2026-12-08", { status: "done" }), today, now), "none");
  assert.equal(deadlineUrgency(task("2026-12-09", { content_type: "notice" }), today, now), "none");
  const summary = deadlineSummary([task("2026-12-08"), task("2026-12-09"), task("2026-12-15"), task("2026-12-16"),
    task("2026-12-10", { status: "done" }), task(""), task("2026-12-09", { content_type: "notice" })], today, now);
  assert.deepEqual(summary, { overdue: 1, today: 1, week: 2 });
});
