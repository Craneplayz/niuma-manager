// Study planning: adopted study blocks on the calendar and the planner dialog
// (preview a schedule, read priorities and shortfalls, then adopt it).
import { userErrorMarkup } from "./user-errors.js";

const ZONE = "Asia/Shanghai";
const partsOf = value => {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", { timeZone: ZONE, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(date).map(part => [part.type, part.value]));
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
export function studyBlocks(tasks = []) {
  const blocks = [];
  for (const task of tasks) {
    if (task.recycleBin || task.status === "cancelled" || task.content_type === "notice") continue;
    for (const plan of Array.isArray(task.plans) ? task.plans : []) {
      const start = partsOf(plan?.startAt), end = partsOf(plan?.endAt);
      if (!start) continue;
      const step = plan.stepId && (task.subtasks || []).find(item => item.id === plan.stepId);
      blocks.push({ id: plan.id, taskId: task.id, title: step?.title || task.title, taskTitle: task.title, course: task.course,
        day: start.day, start: start.time, end: end?.day === start.day ? end.time : end ? `${end.time}（次日）` : "",
        startAt: plan.startAt, isLocked: Boolean(plan.isLocked), done: ["done", "completed"].includes(task.status) || step?.status === "completed" });
    }
  }
  return blocks.sort((a, b) => String(a.startAt).localeCompare(String(b.startAt)));
}

export function studyChip(block, esc) {
  return `<button type="button" class="calendar-study${block.done ? " is-done" : ""}" data-task-open="${esc(block.taskId)}" aria-label="${esc(`学习安排：${block.start}–${block.end} ${block.title}`)}"><span class="calendar-study-time">${esc(block.start)}</span><span class="calendar-study-title">${esc(block.title)}</span></button>`;
}

export function studyDayMarkup(blocks, day, esc, icon = () => "") {
  const list = blocks.filter(block => block.day === day);
  if (!list.length) return "";
  return `<section class="day-panel-study" aria-label="学习安排"><h3>学习安排<span>${list.length}</span></h3><ul>${list.map(block => `<li class="${block.done ? "is-done" : ""}">
    <button type="button" class="study-row" data-task-open="${esc(block.taskId)}"><span class="study-row-time">${esc(block.start)}–${esc(block.end)}</span><span class="study-row-title">${esc(block.title)}</span>${block.title !== block.taskTitle ? `<span class="study-row-task">${esc(block.taskTitle)}</span>` : ""}</button>
    <button type="button" class="icon-button study-lock${block.isLocked ? " is-locked" : ""}" data-study-lock="${esc(block.taskId)}" data-study-block="${esc(block.id)}" aria-pressed="${block.isLocked}" title="${block.isLocked ? "已锁定：重新规划时不会移动，点击解锁" : "锁定这段时间，重新规划时保持不动"}" aria-label="${block.isLocked ? "解锁" : "锁定"}这段学习时间">${icon(block.isLocked ? "lock" : "unlock")}</button>
  </li>`).join("")}</ul></section>`;
}

function previewMarkup(proposal, tasks, esc) {
  const titleOf = id => tasks.find(task => task.id === id)?.title || "任务";
  const byDay = new Map();
  for (const block of proposal.blocks || []) {
    const start = partsOf(block.startAt), end = partsOf(block.endAt);
    if (!start) continue;
    if (!byDay.has(start.day)) byDay.set(start.day, []);
    byDay.get(start.day).push({ ...block, start: start.time, end: end?.time || "" });
  }
  const days = [...byDay].map(([day, list]) => `<li><h4>${esc(dayLabel(day))}</h4><ul>${list.map(block => `<li><span class="plan-time">${esc(block.start)}–${esc(block.end)}</span><span>${esc(block.title)}${block.title !== titleOf(block.taskId) ? `<small>${esc(titleOf(block.taskId))}</small>` : ""}</span></li>`).join("")}</ul></li>`).join("");
  const total = Object.values(proposal.estimates || {}).reduce((sum, value) => sum + (Number(value) || 0), 0);
  const priorities = (proposal.priorityOrder || []).map(item => `<li><strong>${esc(titleOf(item.taskId))}</strong><span>${esc(item.reason || "")}</span></li>`).join("");
  const shortfalls = (proposal.shortfalls || []).map(item => `<li>${esc(titleOf(item.taskId))}：${item.reason === "no_deadline" ? "没有截止日期，未安排" : item.reason === "no_estimate" ? "还不知道要多久，先拆解或在编辑里填写预计用时" : `截止前还差 ${esc(minutesText(item.missingMinutes))}`}</li>`).join("");
  const warnings = (proposal.warnings || []).map(text => `<li>${esc(text)}</li>`).join("");
  const replaced = proposal.replannedTaskIds?.length ? `<p class="planner-note">采纳后会替换 ${proposal.replannedTaskIds.map(id => `「${esc(titleOf(id))}」`).join("")}原有未锁定、尚未开始的安排。</p>` : "";
  return `${(proposal.blocks || []).length ? `<p class="planner-summary">共 ${(proposal.blocks || []).length} 段，约 ${esc(minutesText(total))}</p><ol class="planner-days">${days}</ol>` : '<p class="planner-summary">没有可以安排的时间段</p>'}
    ${shortfalls ? `<div class="planner-shortfall"><strong>没能安排</strong><ul>${shortfalls}</ul></div>` : ""}
    ${warnings ? `<ul class="planner-warnings">${warnings}</ul>` : ""}${replaced}
    ${priorities ? `<details class="planner-priority"><summary>为什么这样排</summary><ol>${priorities}</ol></details>` : ""}`;
}

export function createStudyPlanner({ api, esc, flush, guard, refresh, tasks, icon }) {
  const dialog = document.createElement("dialog");
  dialog.className = "planner-dialog";
  dialog.setAttribute("aria-labelledby", "planner-title");
  document.body.append(dialog);
  let scope = null; // { taskIds?, replan, label }
  let proposal = null, pinned = null, error = null, busy = false, visit = 0;

  const scopes = () => {
    const open = tasks().filter(task => !["done", "completed"].includes(task.status) && task.content_type !== "notice" && !task.recycleBin);
    const planned = open.some(task => (task.plans || []).length);
    return [
      { key: "new", label: "还没有安排的任务", hint: "只为尚未安排学习时间、且有截止日期的任务排时间", body: {} },
      ...(planned ? [{ key: "all", label: "全部重新安排", hint: "已锁定或已经开始的安排保持不动", body: { replan: true } }] : []),
    ];
  };

  function paint() {
    const choices = scope?.fixed ? "" : `<fieldset class="planner-scope"><legend>安排哪些任务</legend>${scopes().map(choice => `<label><input type="radio" name="planner-scope" value="${choice.key}" ${scope?.key === choice.key ? "checked" : ""}><span><strong>${esc(choice.label)}</strong><small>${esc(choice.hint)}</small></span></label>`).join("")}</fieldset>`;
    const body = busy ? '<p class="planner-loading">正在计算可用时间并安排…</p>'
      : error ? userErrorMarkup(error, "study_plan")
      : proposal ? previewMarkup(proposal, tasks(), esc)
      : '<p class="planner-intro">根据「设置 → 学习时间」、课表和截止日期，把剩余工作排进空闲时间。生成后先预览，确认后才写入日历。</p>';
    const canApply = proposal && !busy && (proposal.blocks || []).length > 0;
    dialog.innerHTML = `<header class="planner-header"><h2 id="planner-title">${esc(scope?.fixed ? `安排学习时间 · ${scope.label}` : "安排学习时间")}</h2><button type="button" class="icon-button" data-planner-close aria-label="关闭">${icon("close")}</button></header>
      <div class="planner-body">${choices}${body}</div>
      <footer class="planner-footer"><button type="button" class="btn quiet" data-planner-close>取消</button>${proposal ? '<button type="button" class="btn quiet" data-planner-generate>重新生成</button>' : `<button type="button" class="btn primary" data-planner-generate ${busy ? "disabled" : ""}>生成安排</button>`}${proposal ? `<button type="button" class="btn primary" data-planner-apply ${canApply ? "" : "disabled"}>采纳并写入日历</button>` : ""}</footer>`;
  }

  async function generate() {
    const mine = ++visit;
    busy = true; error = null; proposal = null;
    paint();
    try {
      await flush();
      pinned = guard();
      const choice = scope?.fixed ? scope : scopes().find(item => item.key === (dialog.querySelector('[name="planner-scope"]:checked')?.value || scope?.key)) || scopes()[0];
      scope = { ...scope, ...choice };
      const result = await api("/api/planning/proposals", { ...choice.body, ...pinned }, "POST", { timeoutMs: 60000 });
      if (mine !== visit) return;
      proposal = result;
    } catch (failure) {
      if (mine !== visit) return;
      error = failure;
    }
    busy = false;
    paint();
  }

  async function adopt() {
    busy = true;
    paint();
    try {
      await api("/api/planning/apply", { requestId: proposal.requestId, ...pinned }, "POST");
      busy = false;
      dialog.close();
      await refresh();
    } catch (failure) {
      busy = false;
      error = failure;
      proposal = null;
      paint();
      if (failure.status === 409) await refresh().catch(() => {});
    }
  }

  dialog.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (event.target === dialog || button && "plannerClose" in button.dataset) {
      visit++;
      dialog.close();
      return;
    }
    if (!button) return;
    if ("plannerGenerate" in button.dataset) void generate();
    else if ("plannerApply" in button.dataset) void adopt();
  });
  dialog.addEventListener("change", event => {
    if (event.target.name === "planner-scope") { scope = { key: event.target.value }; proposal = null; error = null; paint(); }
  });

  return {
    open(task) {
      visit++;
      proposal = null; error = null; busy = false;
      scope = task ? { fixed: true, label: task.title, body: { taskIds: [task.id], replan: (task.plans || []).length > 0 } } : { key: "new" };
      paint();
      dialog.showModal();
      if (task) void generate();
    },
    async toggleLock(taskId, blockId) {
      const task = tasks().find(item => item.id === taskId);
      const plan = (task?.plans || []).find(item => item.id === blockId);
      if (!plan) return;
      try {
        await flush();
        await api("/api/planning/blocks/lock", { taskId, blockId, isLocked: !plan.isLocked, ...guard() }, "POST");
      } finally {
        await refresh();
      }
    },
  };
}
