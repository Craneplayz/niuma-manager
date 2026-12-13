// Study planning: adopted study blocks on the calendar and the planner dialog
// (preview a schedule, read priorities and shortfalls, then adopt it).
import { userErrorMarkup } from "./user-errors.js";
import { renderCourseDot } from "./course-identity.js";

const ZONE = "Asia/Shanghai";
// One shared formatter: creating Intl formatters per block was the calendar's main cost.
const BEIJING = new Intl.DateTimeFormat("en-CA", { timeZone: ZONE, year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const partsOf = value => {
  if (value == null) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  const parts = {};
  for (const part of BEIJING.formatToParts(date)) parts[part.type] = part.value;
  return { day: `${parts.year}-${parts.month}-${parts.day}`, time: `${parts.hour}:${parts.minute}` };
};
const WEEKDAYS = ["日", "一", "二", "三", "四", "五", "六"];
const dayLabel = day => {
  const [, month, date] = day.split("-").map(Number);
  return `${month}月${date}日 星期${WEEKDAYS[new Date(`${day}T00:00:00Z`).getUTCDay()]}`;
};
export const minutesText = minutes => {
  if (!Number.isFinite(minutes) || minutes <= 0) return "0 分钟";
  const hours = Math.floor(minutes / 60), rest = Math.round(minutes % 60);
  return hours ? `${hours} 小时${rest ? ` ${rest} 分钟` : ""}` : `${rest} 分钟`;
};

// Adopted study time lives in each task's plans.
// The calendar and the day panel ask for the same list in one render; reuse it while the task list is unchanged.
let lastTasks = null, lastBlocks = [];
export function studyBlocks(tasks = []) {
  if (tasks === lastTasks) return lastBlocks;
  lastBlocks = buildStudyBlocks(tasks);
  lastTasks = tasks;
  return lastBlocks;
}
function buildStudyBlocks(tasks) {
  const blocks = [];
  for (const task of tasks) {
    if (task.recycleBin || task.status === "cancelled" || task.content_type === "notice" || task.reviewCandidateId) continue;
    for (const plan of Array.isArray(task.plans) ? task.plans : []) {
      const start = partsOf(plan?.startAt);
      if (!start) continue;
      // Older plans without an end take one hour, as the planner itself assumes.
      const end = partsOf(plan.endAt) ?? partsOf(new Date(plan.startAt).getTime() + 3_600_000);
      const step = plan.stepId && (Array.isArray(task.subtasks) ? task.subtasks : []).find(item => item?.id === plan.stepId);
      const base = { id: plan.id, taskId: task.id, title: step?.title || task.title, taskTitle: task.title, course: task.course,
        startAt: plan.startAt, isLocked: Boolean(plan.isLocked), done: ["done", "completed"].includes(task.status) || step?.status === "completed" };
      if (end.day === start.day) blocks.push({ ...base, day: start.day, start: start.time, end: end.time });
      else {
        // A block that runs past midnight shows on both days.
        blocks.push({ ...base, day: start.day, start: start.time, end: `次日 ${end.time}` });
        if (end.time !== "00:00") blocks.push({ ...base, day: end.day, start: "00:00", end: end.time, continued: true });
      }
    }
  }
  return blocks.sort((a, b) => `${a.day} ${a.start}`.localeCompare(`${b.day} ${b.start}`));
}

// The grid needs one entry per unfinished task per day. The timeline keeps all slots.
export function studyTasksByDay(blocks) {
  const days = new Map();
  for (const block of blocks) {
    if (!days.has(block.day)) days.set(block.day, { count: 0, tasks: new Map() });
    const day = days.get(block.day);
    day.count++;
    if (!day.tasks.has(block.taskId)) day.tasks.set(block.taskId, []);
    day.tasks.get(block.taskId).push(block);
  }
  for (const { tasks } of days.values()) {
    for (const [id, slots] of tasks) {
      if (slots.every(slot => slot.done)) tasks.delete(id);
    }
  }
  return days;
}

export function studyChip(slots, esc) {
  const first = slots[0];
  const title = first.taskTitle || first.title;
  const continuous = slots.every((slot, i) => !i || slots[i - 1].end === slot.start);
  const suffix = continuous ? `–${slots.at(-1).end}` : ` 起 · ${slots.length} 段`;
  const ranges = continuous ? first.start + suffix : slots.map(slot => `${slot.start}–${slot.end}`).join("、");
  const label = `学习安排：${title}，${ranges}`;
  return `<button type="button" class="calendar-study" data-task-open="${esc(first.taskId)}" title="${esc(label)}" aria-label="${esc(label)}">
    <span class="calendar-study-time">${esc(first.start)}<span>${esc(suffix)}</span></span>
    <span class="calendar-study-title">${renderCourseDot(first.course)}${esc(title)}</span>
  </button>`;
}

function studySlot(block, hasHeading, esc, icon) {
  const time = `${block.start}–${block.end}`;
  const title = hasHeading && block.title === block.taskTitle ? "" : block.title;
  const label = [time, block.taskTitle, block.title !== block.taskTitle && block.title, block.done && "已完成"].filter(Boolean).join("，");
  const lockHint = block.isLocked ? "已锁定，重新规划时不会移动，点击解锁" : "锁定这段时间，重新规划时保持不动";
  return `<li class="study-slot${block.done ? " is-done" : ""}">
    <button type="button" class="study-row" data-task-open="${esc(block.taskId)}" aria-label="${esc(label)}">
      <span class="study-row-time">${esc(time)}</span>
      ${title ? `<span class="study-row-title">${esc(title)}</span>` : ""}
    </button>
    <button type="button" class="icon-button study-lock${block.isLocked ? " is-locked" : ""}" data-study-lock="${esc(block.taskId)}" data-study-block="${esc(block.id)}" aria-pressed="${block.isLocked}" title="${lockHint}" aria-label="${block.isLocked ? "解锁" : "锁定"} ${esc(time)} 的学习安排">${icon(block.isLocked ? "lock" : "unlock")}</button>
  </li>`;
}

export function studyDayMarkup(blocks, day, esc, icon = () => "") {
  const list = blocks.filter(block => block.day === day);
  if (!list.length) return "";
  // Group consecutive slots only. Returning to a task after another one starts a new heading.
  const groups = [];
  for (const block of list) {
    const last = groups.at(-1);
    if (last && last[0].taskId === block.taskId) last.push(block);
    else groups.push([block]);
  }
  const rows = groups.map(group => {
    const first = group[0];
    const hasHeading = group.length > 1 || first.title !== first.taskTitle;
    const heading = hasHeading ? `<h4 class="study-row-task">${esc(first.taskTitle)}</h4>` : "";
    return `<div class="study-group">${heading}<ol>${group.map(block => studySlot(block, hasHeading, esc, icon)).join("")}</ol></div>`;
  }).join("");
  return `<section class="day-panel-study" aria-label="学习安排"><h3>学习安排<span>${list.length} 段</span></h3>${rows}</section>`;
}

function previewMarkup(proposal, tasks, esc) {
  const byId = new Map(tasks.map(task => [task.id, task]));
  const titleOf = id => byId.get(id)?.title || "任务";
  const byDay = new Map();
  for (const block of proposal.blocks || []) {
    const start = partsOf(block.startAt), end = partsOf(block.endAt);
    if (!start) continue;
    if (!byDay.has(start.day)) byDay.set(start.day, []);
    const task = byId.get(block.taskId);
    const step = block.stepId && task?.subtasks?.find(item => item?.id === block.stepId);
    byDay.get(start.day).push({ ...block, title: step?.title || block.title, start: start.time, end: end?.time || "" });
  }
  const days = [...byDay].map(([day, list]) => `<li><h4>${esc(dayLabel(day))}</h4><ul>${list.map(block => `<li><span class="plan-time">${esc(block.start)}–${esc(block.end)}</span><span>${esc(block.title)}${block.title !== titleOf(block.taskId) ? `<small>${esc(titleOf(block.taskId))}</small>` : ""}</span></li>`).join("")}</ul></li>`).join("");
  const scheduled = (proposal.blocks || []).reduce((sum, block) => {
    const minutes = (new Date(block.endAt) - new Date(block.startAt)) / 60000;
    return sum + (Number.isFinite(minutes) && minutes > 0 ? minutes : 0);
  }, 0);
  const missing = (proposal.shortfalls || []).reduce((sum, item) => sum + (item.reason === "insufficient_time" && Number.isFinite(item.missingMinutes) ? item.missingMinutes : 0), 0);
  const priorities = (proposal.priorityOrder || []).map(item => `<li><strong>${esc(titleOf(item.taskId))}</strong><span>${esc(item.reason || "")}</span></li>`).join("");
  const shortfalls = (proposal.shortfalls || []).map(item => `<li>${esc(titleOf(item.taskId))}：${item.reason === "no_deadline" ? "没有截止日期，未安排" : item.reason === "no_estimate" ? "还不知道要多久，先拆解或在编辑里填写预计用时" : item.missingMinutes > 0 ? `截止前还差 ${esc(minutesText(item.missingMinutes))}` : "暂时无法安排"}</li>`).join("");
  const warnings = (proposal.warnings || []).map(text => `<li>${esc(text)}</li>`).join("");
  const replaced = proposal.replannedTaskIds?.length ? `<p class="planner-note">采纳后会替换 ${proposal.replannedTaskIds.map(id => `「${esc(titleOf(id))}」`).join("")}原有未锁定、尚未开始的安排。</p>` : "";
  return `${(proposal.blocks || []).length ? `<p class="planner-summary">本次安排 ${(proposal.blocks || []).length} 段，共 ${esc(minutesText(scheduled))}${missing ? `；截止前还差 ${esc(minutesText(missing))}` : ""}</p><ol class="planner-days">${days}</ol>` : '<p class="planner-summary">没有可以安排的时间段</p>'}
    ${shortfalls ? `<div class="planner-shortfall"><strong>没能安排</strong><ul>${shortfalls}</ul></div>` : ""}
    ${warnings ? `<ul class="planner-warnings">${warnings}</ul>` : ""}${replaced}
    ${priorities ? `<details class="planner-priority"><summary>为什么这样排</summary><ol>${priorities}</ol></details>` : ""}`;
}

export function createStudyPlanner({ api, apply, lock, onApplied, esc, flush, guard, refresh, tasks, icon }) {
  const dialog = document.createElement("dialog");
  dialog.className = "planner-dialog";
  dialog.setAttribute("aria-labelledby", "planner-title");
  document.body.append(dialog);
  const locking = new Set();
  let scope = null; // { key?, fixed?, taskIds?, body, label }
  let proposal = null, pinned = null, error = null, busy = false, adopting = false, saved = false, visit = 0;

  const isOpenTask = task => !["done", "completed"].includes(task.status) && task.content_type !== "notice" && !task.recycleBin;
  const scopes = () => {
    const planned = tasks().some(task => isOpenTask(task) && task.plans?.length);
    return [
      { key: "new", label: "还没有安排的任务", hint: "只为尚未安排学习时间、且有截止日期的任务排时间", body: {} },
      ...(planned ? [{ key: "all", label: "全部重新安排", hint: "已锁定或已经开始的安排保持不动", body: { replan: true } }] : []),
    ];
  };
  const currentChoice = () => scope?.fixed ? scope : scopes().find(item => item.key === scope?.key) || scopes()[0];

  function paint(focus) {
    const locked = busy || adopting;
    const options = scopes();
    const choices = scope?.fixed || saved || options.length === 1 ? "" : `<fieldset class="planner-scope"${adopting ? " disabled" : ""}><legend>安排哪些任务</legend>${options.map(choice => `<label><input type="radio" name="planner-scope" value="${choice.key}" ${currentChoice().key === choice.key ? "checked" : ""}><span><strong>${esc(choice.label)}</strong><small>${esc(choice.hint)}</small></span></label>`).join("")}</fieldset>`;
    const body = saved ? `<p class="planner-summary" role="status">已写入日历，但页面没能刷新。</p><p class="planner-intro">安排已经保存，不需要重新采纳。</p>${error ? userErrorMarkup(error, "study_plan") : ""}`
      : busy ? '<p class="planner-loading" role="status">正在计算可用时间并安排…</p>'
      : `${error ? userErrorMarkup(error, "study_plan") : ""}${proposal ? previewMarkup(proposal, tasks(), esc)
        : error ? "" : '<p class="planner-intro">按北京时间，在课表和已有安排之外为任务预留时间。你可以在「设置」里调整学习时间。确认后才写入日历。</p>'}`;
    const canApply = proposal && !locked && (proposal.blocks || []).length > 0;
    const actions = saved
      ? '<button type="button" class="btn quiet" data-planner-close>关闭</button><button type="button" class="btn primary" data-planner-reload>重新读取</button>'
      : `<button type="button" class="btn quiet" data-planner-close>取消</button>${proposal
        ? `<button type="button" class="btn quiet" data-planner-generate${locked ? " disabled" : ""}>重新生成</button><button type="button" class="btn primary" data-planner-apply${canApply ? "" : " disabled"}>${adopting ? "正在写入…" : "采纳并写入日历"}</button>`
        : `<button type="button" class="btn primary" data-planner-generate${locked ? " disabled" : ""}>生成安排</button>`}`;
    dialog.innerHTML = `<header class="planner-header"><h2 id="planner-title" tabindex="-1">${esc(scope?.fixed ? `安排学习时间 · ${scope.label}` : "安排学习时间")}</h2><button type="button" class="icon-button" data-planner-close aria-label="关闭">${icon("close")}</button></header>
      <div class="planner-body" aria-live="polite">${choices}${body}</div>
      <footer class="planner-footer">${actions}</footer>`;
    if (focus) dialog.querySelector(focus)?.focus();
  }

  async function generate() {
    const mine = ++visit;
    // The scope is fixed now; changing it later discards this request.
    const choice = currentChoice();
    busy = true; error = null; proposal = null;
    paint();
    try {
      await flush();
      if (mine !== visit) return;
      pinned = guard();
      const result = await api("/api/planning/proposals", { ...choice.body, ...pinned }, "POST", { timeoutMs: 60000 });
      if (mine !== visit) return;
      proposal = { ...result, scopeKey: choice.key ?? "fixed" };
    } catch (failure) {
      if (mine !== visit) return;
      error = failure;
      // A changed workspace needs a fresh read before anything is generated again.
      if (failure.status === 409) await refresh().catch(() => {});
      if (mine !== visit) return;
    }
    busy = false;
    paint(proposal ? "[data-planner-apply]" : "#planner-title");
  }

  async function adopt() {
    if (!proposal || adopting || busy) return;
    if (proposal.scopeKey !== (currentChoice().key ?? "fixed")) { proposal = null; paint(); return; }
    const mine = visit, request = { requestId: proposal.requestId, ...pinned };
    adopting = true; error = null;
    paint();
    let written = false;
    try {
      const accepted = await apply(request);
      written = true;
      // The write queue installs the returned snapshot even after this dialog closes.
      if (!accepted) await refresh();
      if (mine !== visit) return;
      adopting = false;
      if (dialog.open) {
        dialog.close();
        const first = proposal.blocks[0];
        onApplied?.(partsOf(first.startAt)?.day, first.taskId, proposal.blocks.length);
      }
    } catch (failure) {
      if (mine !== visit) return;
      adopting = false;
      if (written) { saved = true; proposal = null; paint("[data-planner-reload]"); return; }
      error = failure; proposal = null;
      if (failure.status === 409) await refresh().catch(() => {});
      if (mine === visit) paint("#planner-title");
    }
  }

  function close() {
    visit++;
    busy = false; adopting = false;
    if (dialog.open) dialog.close();
  }

  dialog.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (event.target === dialog || button && "plannerClose" in button.dataset) { close(); return; }
    if (!button || button.disabled) return;
    if ("plannerGenerate" in button.dataset) void generate();
    else if ("plannerApply" in button.dataset) void adopt();
    else if ("plannerReload" in button.dataset) {
      const mine = visit;
      void refresh().then(() => { if (mine === visit) close(); }, failure => {
        if (mine !== visit) return;
        error = failure; paint("[data-planner-reload]");
      });
    }
  });
  dialog.addEventListener("cancel", () => { visit++; busy = false; adopting = false; });
  dialog.addEventListener("change", event => {
    if (event.target.name !== "planner-scope") return;
    // While writing, the scope cannot change; while generating, a new choice discards the pending answer.
    if (adopting) { paint(); return; }
    visit++;
    busy = false;
    scope = { key: event.target.value }; proposal = null; error = null;
    paint(`[name="planner-scope"][value="${event.target.value}"]`);
  });

  return {
    open(task) {
      visit++;
      proposal = null; error = null; busy = false; adopting = false; saved = false;
      scope = task ? { fixed: true, label: task.title, body: { taskIds: [task.id], replan: (task.plans || []).length > 0 } } : { key: "new" };
      paint();
      dialog.showModal();
      if (task) void generate();
    },
    reset() {
      close();
      dialog.innerHTML = ""; proposal = null; pinned = null; error = null; saved = false; scope = null;
    },
    async toggleLock(taskId, blockId) {
      const task = tasks().find(item => item.id === taskId);
      const plan = (task?.plans || []).find(item => item.id === blockId);
      if (!plan) return;
      const pinned = guard();
      const key = JSON.stringify([pinned.owner, pinned.generation, taskId, blockId]);
      if (locking.has(key)) return;
      locking.add(key);
      try {
        const accepted = await lock({ taskId, blockId, isLocked: !plan.isLocked, ...pinned });
        if (!accepted) await refresh();
      } catch (failure) {
        if (failure.status === 409 || !failure.status) await refresh().catch(() => {});
        throw failure;
      } finally {
        locking.delete(key);
      }
    },
  };
}
