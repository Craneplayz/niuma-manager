// Same-event review inside the task drawer: possible duplicates, linked
// changes, the sources folded into this task and reversible decisions.
import { userErrorMarkup } from "./user-errors.js";

const SOURCE_LABELS = {
  teaching_web: "教学网",
  email: "邮箱",
  manual: "手动添加",
  wechat: "微信",
  public: "公开活动",
};
const REASONS = [
  [["action_overlap"], "课程和截止时间相符，行动对象或编号吻合"],
  [["native_action", "attachment_action", "repeated_evidence"], "原记录、附件或已确认的证据相同"],
  [["action_date", "course_number", "similar_title"], "日期、课程编号或标题相近"],
  [["named_event"], "活动名称相同，只有一条带日期"],
  [["shared_source", "same_record", "distinct_records"], "来自同一份材料，可能包含多项行动"],
  [["change_target", "weak_reference"], "日期或要求有变化，请核对原任务"],
  [["date_conflict", "time_conflict", "conflicting_evidence"], "两处日期、时间或内容不一致"],
  [["content_type", "unknown_course_alias", "insufficient_context", "recurrence_without_date"], "信息不足，无法自动判断"],
];
const reasonText = code => REASONS.find(([codes]) => codes.includes(code))?.[1] || "请核对来源";
export const sourceLabel = source => SOURCE_LABELS[source] || source || "未知来源";

function dueText(due) {
  if (!due) return "未注明时间";
  if (typeof due === "string") {
    const day = due.match(/^\d{4}-(\d{2})-(\d{2})$/);
    if (day) return `${Number(day[1])}月${Number(day[2])}日`;
    const date = new Date(due);
    return Number.isNaN(date.getTime()) ? due
      : date.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }
  const [, month, day] = String(due.date || "").split("-").map(Number);
  if (!month) return "未注明时间";
  return `${month}月${day}日${due.precision === "datetime" && due.time ? ` ${due.time}` : ""}`;
}
function statusText(item) {
  const done = item.status === "done" || item.status === "completed";
  return item.content_type === "notice" ? (done ? "已阅读" : "未阅读") : (done ? "已完成" : "未完成");
}

function summary(item, esc) {
  return `<strong>${esc(item.title || "未命名")}</strong><span>${esc([item.course, dueText(item.due), statusText(item)].filter(Boolean).join(" · "))}</span>`;
}

const SUGGESTIONS = { same: "AI 也认为是同一件事", different: "AI 倾向于分开保留", review: "AI 也无法确定" };
function suggestionMarkup(suggestion, esc) {
  const label = SUGGESTIONS[suggestion?.decision];
  if (!label) return "";
  return `<p class="duplicate-suggestion">${esc(label)}${suggestion.reason ? `：${esc(suggestion.reason)}` : ""}</p>`;
}

// List-level flags: one cheap summary per workspace version, never per task.
export function createDuplicateSummary({ api, guard, onChange }) {
  let key = "", flags = new Map(), loading = null;
  const snapshotKey = snapshot => snapshot?.owner
    ? JSON.stringify([snapshot.owner, snapshot.generation, snapshot.version]) : "";
  function ensure() {
    const want = snapshotKey(guard());
    if (!want) { reset(); return flags; }
    if (key === want || loading?.key === want) return flags;
    // A reset may reuse both task IDs and versions. Hide the old flags immediately.
    reset();
    const request = loading = { key: want };
    api("/api/tasks/duplicates/summary").then(result => {
      if (request !== loading) return;
      loading = null;
      if (snapshotKey(guard()) !== want || snapshotKey({ ...result, version: result.tasks_version }) !== want) return;
      flags = new Map(result.items.map(item => [item.task_id, item]));
      key = want;
      if (flags.size) onChange();
    }, () => { if (request === loading) loading = null; });
    return flags;
  }
  function reset() { key = ""; flags = new Map(); loading = null; }
  return { ensure, reset, get: () => flags };
}

export function duplicatesMarkup(data, { current, esc, tasks = [] }) {
  if (!data) return "";
  const titleOf = id => tasks.find(task => task.id === id)?.title;
  const possible = data.items.filter(item => item.relation === "possible_duplicate");
  const changes = data.items.filter(item => item.relation === "change");
  const parts = [];
  for (const item of possible) {
    const id = esc(item.task_id);
    const singleDate = current.content_type !== "notice" && item.content_type !== "notice" &&
      Boolean(current.due) !== Boolean(item.due);
    const preferOther = singleDate && Boolean(item.due);
    const warning = singleDate ? `<p class="duplicate-deadline">建议保留${preferOther ? "另一条" : "当前任务"}的日期。保留无日期的任务后，将不再按这个日期提醒。</p>` : "";
    parts.push(`<article class="duplicate-card" data-duplicate="${id}">
      <p class="duplicate-lead">请核对这两条任务 <span class="duplicate-reason">${esc(reasonText(item.reason))}</span></p>${suggestionMarkup(item.suggestion, esc)}
      <div class="duplicate-compare">
        <div><span class="duplicate-side">当前</span>${summary({ ...current, content_type: current.content_type || "task",
          due: current.due ? { date: current.due, time: current.dueTime || "", precision: current.dueTime ? "datetime" : "date" } : null }, esc)}</div>
        <div><span class="duplicate-side">另一条</span>${summary(item, esc)}</div>
      </div>
      ${warning}<div class="duplicate-actions">
        <button type="button" class="btn ${preferOther ? "quiet" : "primary"}" data-dup-merge="${id}">合并，保留当前</button>
        <button type="button" class="btn ${preferOther ? "primary" : "quiet"}" data-dup-keep-other="${id}">合并，保留另一条</button>
        <button type="button" class="btn quiet" data-dup-different="${id}">不是同一件事</button>
        <button type="button" class="btn quiet" data-dup-open="${id}">查看另一条</button>
      </div>
      <p class="field-hint">合并后沿用所选任务的内容和进度，保留两边的来源。之后可以撤销。</p>
    </article>`);
  }
  for (const item of changes) {
    const id = esc(item.task_id);
    parts.push(`<article class="duplicate-card is-change" data-duplicate="${id}">
      <p class="duplicate-lead">${current.content_type === "notice" ? "这条通知涉及的任务" : "与此任务有关的变更通知"} <span class="duplicate-reason">${esc(reasonText(item.reason))}</span></p>
      <div class="duplicate-compare single"><div>${summary(item, esc)}</div></div>
      <div class="duplicate-actions">
        <button type="button" class="btn quiet" data-dup-open="${id}">打开</button>
        <button type="button" class="btn quiet" data-dup-different="${id}">关联错了</button>
      </div>
    </article>`);
  }
  if (data.sources.length > 1)
    parts.push(`<div class="duplicate-sources"><h4>来源（${data.sources.length}）</h4><ul>${data.sources.map(source =>
      `<li><span class="source-tag">${esc(sourceLabel(source.source))}</span><span>${esc(source.title)}</span><span class="muted">${esc(dueText(source.due))}</span></li>`).join("")}</ul></div>`);
  if (data.decisions.length)
    parts.push(`<div class="duplicate-decisions"><h4>处理记录</h4><ul>${data.decisions.map(decision => {
      const other = decision.other_title || titleOf(decision.other_id);
      const label = decision.action === "different"
        ? `已标记与${other ? `「${esc(other)}」` : "另一条"}不是同一件事`
        : `${decision.action === "auto" ? "已自动合并" : "已合并"}${other ? `「${esc(other)}」` : "另一条记录"}`;
      return `<li><span>${label}${decision.other_source ? ` <span class="source-tag">${esc(sourceLabel(decision.other_source))}</span>` : ""}</span><button type="button" class="btn quiet small" data-dup-undo="${esc(decision.decision_id)}">撤销</button></li>`;
    }).join("")}</ul></div>`);
  if (!parts.length) return "";
  return `<h3>${possible.length ? "可能重复" : "关联与来源"}</h3>${parts.join("")}`;
}

const operationId = () => (globalThis.crypto?.randomUUID?.() || `op-${Date.now()}-${Math.random().toString(16).slice(2)}`);

export function createDuplicateReview({ api, commit = api, esc, flush, refresh, openTask, currentTask, tasks }) {
  let loaded = null, reading = null;
  let busy = false;
  let visit = 0;
  // A decision whose answer was lost is retried with the same operation, so the server can recognise it.
  let unsent = null; // { taskId, path, body, nextId }
  let notice = null; // { taskId, error } shown until the next decision on that task
  const path = (id, action = "") => `/api/tasks/${encodeURIComponent(id)}/duplicates${action ? `/${action}` : ""}`;
  const matchesWorkspace = (data, guard) => data.owner === guard.owner &&
    data.generation === guard.generation && data.tasks_version === guard.version;

  function paint(container, error) {
    if (!container?.isConnected) return;
    const task = currentTask();
    const kept = !error && notice && notice.taskId === task?.id ? userErrorMarkup(notice.error, "task_duplicates") : "";
    const markup = error ? `<h3>可能重复</h3>${userErrorMarkup(error, "task_duplicates")}<button type="button" class="btn quiet" data-dup-retry>重试</button>`
      : kept + duplicatesMarkup(loaded, { current: task || {}, esc, tasks: tasks() });
    container.hidden = !markup;
    container.innerHTML = markup;
    if (busy) container.querySelectorAll("button").forEach(button => { button.disabled = true; });
  }

  async function load(taskId, container, guard) {
    // The drawer can redraw without changing evidence. A step or plan write
    // still advances the version needed for the next duplicate decision.
    if (guard && loaded?.task_id === taskId && matchesWorkspace(loaded, guard)) {
      paint(container);
      return;
    }
    const key = JSON.stringify([taskId, guard?.owner, guard?.generation, guard?.version]);
    if (reading?.key === key && reading.container === container) return reading.promise;
    const mine = ++visit;
    loaded = null;
    busy = false;
    container.hidden = true;
    const pending = { key, container };
    reading = pending;
    pending.promise = api(path(taskId), undefined, "GET").then(data => {
      if (mine !== visit || data.task_id !== taskId) return;
      // The current side of the comparison comes from the drawer's workspace.
      if (guard && !matchesWorkspace(data, guard)) {
        unsent = notice = null;
        paint(container, { status: 409 });
        return;
      }
      loaded = data;
      paint(container);
    }, error => {
      // A missing route on an older server is not worth surfacing.
      if (mine === visit && error.status !== 404) paint(container, error);
    }).finally(() => { if (reading === pending) reading = null; });
    await pending.promise;
  }

  async function send(container, request, here) {
    const mine = visit;
    busy = true; notice = null;
    paint(container);
    try {
      await flush();
      if (mine !== visit) return;
      unsent = request;
      const accepted = await commit(request.path, request.body, "POST");
      if (unsent === request) unsent = null;
      // A closed drawer does not cancel a committed change to the list.
      if (mine === visit) busy = false;
      await refresh(mine === visit ? request.nextId : null, accepted, () => mine === visit);
    } catch (error) {
      if (mine !== visit) return;
      busy = false;
      // Only a lost answer (no status) is worth replaying; a refusal is final for this operation.
      if (error.status) unsent = null;
      if (error.status === 409) {
        // Stay on the task being looked at and keep the explanation visible after the reread.
        notice = { taskId: here, error };
        await refresh(here, false, () => mine === visit).catch(() => {});
        if (mine === visit) paint(container);
      } else paint(container, error);
    }
  }
  async function decide(container, taskId, action, field, value, nextId = taskId) {
    if (busy || !loaded) return;
    const here = currentTask()?.id || taskId;
    const body = { owner: loaded.owner, generation: loaded.generation, tasks_version: loaded.tasks_version,
      operation_id: operationId(), [field]: value };
    await send(container, { taskId: here, path: path(taskId, action), body, nextId }, here);
  }

  async function handle(button, container) {
    const task = currentTask();
    if (!task?.id || !container) return false;
    const data = button.dataset;
    if ("dupRetry" in data) {
      if (busy) return true;
      if (unsent && unsent.taskId === task.id) await send(container, unsent, task.id);
      else {
        // Refresh both sides together. The drawer reloads details with the new guard.
        const mine = visit;
        busy = true;
        let failure;
        try { await refresh(task.id, false, () => mine === visit); }
        catch (error) { failure = error; }
        if (mine === visit) {
          busy = false;
          if (failure) paint(container, failure);
        }
      }
    }
    else if (data.dupOpen) openTask(data.dupOpen);
    else if (data.dupMerge) await decide(container, task.id, "merge", "other_id", data.dupMerge);
    else if (data.dupKeepOther) await decide(container, data.dupKeepOther, "merge", "other_id", task.id, data.dupKeepOther);
    else if (data.dupDifferent) await decide(container, task.id, "different", "other_id", data.dupDifferent);
    else if (data.dupUndo) await decide(container, task.id, "undo", "decision_id", data.dupUndo);
    else return false;
    return true;
  }

  return { load, handle, cancel: () => { visit++; loaded = reading = unsent = notice = null; busy = false; } };
}
