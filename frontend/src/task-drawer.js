import { sourceLink } from "./task-evidence.js";
import { isNotice, taskEditSnapshot } from "./task-model.js";
import { renderCourseBadge } from "./course-identity.js";

function activityTime(value, zone) {
  const date = new Date(value);
  try {
    return date.toLocaleString("zh-CN", { timeZone: zone, timeZoneName: "short" });
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
    return date.toLocaleString("zh-CN", { timeZone: "UTC", timeZoneName: "short" });
  }
}

function durationLabel(task) {
  const range = Object.hasOwn(task, "calendarTimeRange") ? task.calendarTimeRange : task.sourceTimeRange;
  if (!task.due || !range || range.precision !== (task.dueTime ? "datetime" : "date")) return "";
  const elapsed = Date.parse(range.end) - Date.parse(range.start);
  if (!Number.isFinite(elapsed) || elapsed <= 0) return "";
  return range.precision === "date" ? `${Math.round(elapsed / 86400000) + 1} 天` : `${Math.round(elapsed / 60000)} 分钟`;
}

export function renderTaskDrawer({
  task,
  editing = false,
  tasks = [],
  escapeHtml: esc,
  icon,
  deadlineLabel,
}) {
  const notice = isNotice(task);
  const kind = notice ? "通知" : "任务";
  const dateLabel = notice ? "关键日期" : "任务日期";
  const original = task.originalText || task.quickRecognition?.text;
  const header = `<header class="drawer-header"><span>${editing ? "编辑" : ""}${kind}${editing ? "" : "详情"}</span><button type="button" class="icon-button" data-action="drawer-close" aria-label="关闭${kind}详情">${icon("close")}</button></header>`;
  if (editing)
    return `${header}<form id="task-edit-form" data-id="${esc(task.id || "")}" data-task-edit-snapshot="${esc(taskEditSnapshot(task))}"><div class="drawer-body"><h2 id="drawer-heading">${task.id ? `编辑${kind}` : "添加任务"}</h2><label class="field">${kind}名称<input name="title" value="${esc(task.title || "")}" required maxlength="200" autofocus></label><label class="field">内容类型<select name="content_type"><option value="task" ${task.content_type !== "notice" ? "selected" : ""}>任务</option><option value="notice" ${task.content_type === "notice" ? "selected" : ""}>通知</option></select></label><label class="field">课程<input name="course" value="${esc(task.course || "")}" maxlength="100" list="course-options" placeholder="可不填写"></label><div class="field-pair"><label class="field">${dateLabel}<input name="due" type="date" value="${esc(task.due || "")}"></label><label class="field">具体时刻<input name="dueTime" type="time" value="${esc(task.dueTime || "")}"></label></div><p class="field-hint">只知道日期时，可以不填写时刻。</p><label class="field">说明<textarea name="notes" rows="5" maxlength="4000" placeholder="可不填写">${esc(task.notes || "")}</textarea></label><div class="error" id="task-edit-error"></div></div><footer class="drawer-footer"><button type="button" class="btn quiet" data-action="drawer-cancel">取消</button><button type="submit" class="btn primary">保存${kind}</button></footer></form>`;
  const targets = notice && task.recognitionHistory?.some(entry => entry.noticeType)
    ? tasks.filter(item => !isNotice(item) && !item.recycleBin && item.status !== "cancelled") : [];
  const changeTarget = targets.length ? `<form class="drawer-notes" data-change-target><label class="field">修改已有任务<select name="change-target" required><option value="">选择任务</option>${targets.map(item => `<option value="${esc(item.id)}">${esc([item.title, item.course, item.due].filter(Boolean).join(" · "))}</option>`).join("")}</select></label><button type="button" class="btn quiet" data-action="open-change-target">打开编辑</button></form>` : "";
  const dateValue = (notice && !task.due ? "未注明时间" : deadlineLabel(task));
  const override = task.calendarActivityTime;
  const duration = durationLabel(task);
  const activityTimes = (duration ? `<div><span>时段长度</span><strong>${esc(duration)}</strong></div>` : "") + [["活动开始", override ? override.start : task.publicEvent?.start_time],
    ["活动结束", override ? override.end : task.publicEvent?.end_time]]
    .filter(([, value]) => value)
    .map(([label, value]) => {
      const text = override?.precision === "date" ? value : activityTime(value, override?.timezone || task.timeZone || "Asia/Shanghai");
      return `<div><span>${label}</span><strong>${esc(text)}</strong></div>`;
    }).join("") + (task.calendarActivityHidden ? '<div><span>设备日历</span><button type="button" class="btn quiet" data-action="restore-calendar-activity">恢复活动时段</button></div>' : "");
  const state = notice
    ? `<div><span>类型</span><strong>通知</strong></div><div><span>状态</span><strong>${task.status === "done" ? "已阅读" : "未阅读"}</strong></div>`
    : `<div><span>状态</span><strong>${task.status === "done" ? "已完成" : "未完成"}</strong></div>`;
  const complete = notice
    ? `<label class="notice-read-control"><input type="checkbox" data-notice-read="${esc(task.id)}" ${task.status === "done" ? "checked" : ""}>已阅读</label>`
    : `<button type="button" class="btn primary" data-task-complete="${esc(task.id)}">${icon("check")}${task.status === "done" ? "重新打开" : "完成任务"}</button>`;
  return `${header}<div class="drawer-body"><h2 id="drawer-heading">${esc(task.title)}</h2><div class="drawer-properties"><div><span>${notice ? "关键时间" : "任务时间"}</span><strong>${esc(dateValue)}</strong></div><div><span>课程或分类</span>${renderCourseBadge(task.course)}</div><div><span>来源</span><strong>${esc(task.source || "手动添加")}</strong></div>${activityTimes}${state}</div><div id="task-action-error"></div>${task.notes ? `<section class="drawer-notes"><h3>说明</h3><p>${esc(task.notes)}</p></section>` : ""}${changeTarget}${sourceLink(task.sourceUrl || task.url, task.publicEvent ? "打开活动原网页" : undefined)}<section class="drawer-evidence"><h3>原文</h3>${original ? `<p class="quick-original">${esc(original)}</p>` : '<div id="task-evidence"><p class="status-note">正在读取…</p></div>'}</section></div><footer class="drawer-footer"><button type="button" class="icon-button" data-action="drawer-trash" aria-label="移入回收站">${icon("trash")}</button><button type="button" class="btn quiet" data-action="drawer-edit">编辑</button>${complete}</footer>`;
}
