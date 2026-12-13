import { mountStudyAvailability, studyAvailabilityForm } from "./study-availability.js";
import {
  api,
  session,
  readStore,
  readSavedTasks,
  readProjectedStore,
  taskWritesAreOnlineOnly,
  readCancelledTasks,
  initSession,
  reconnectStore,
  revalidateSession,
  dismissRecoveredDraft,
  reloadStore,
  refreshStore,
  supportsTaskUpdates,
  readTaskUpdates,
  saveStoredTask,
  setStoredTaskStatus,
  flushStore,
  taskWriteGuard,
  saveStoredStep,
  applyStoredSteps,
  saveDuplicateDecision,
  applyStudyPlan,
  setStudyLock,
  retrySave,
  trashStoredTasks,
  restoreStoredTasks,
  accountVersion,
  setStoredTaskDeadline,
  bulkStoredTasks,
  pendingBulkTaskIds,
  readStoredTimetable,
  acceptStoredTimetable,
} from "./team-store.js";
import { icon } from "./icons.js";
import { playCompletion, snapshotRows, glideRows, enterPage } from "./motion.js";
import { avatarContent } from "./account-avatar.js";
import { newId } from "./id.js";
import {
  todayKey,
  beijingToday,
  shiftDay,
  filterTasks,
  countTaskScopes,
  isNotice,
  assertCurrentTaskEdit,
  deadlineLabel,
  deadlineSummary,
} from "./task-model.js";
import { renderTaskList, renderTaskRow, renderDayPanel } from "./task-views.js";
import { isBulkSelectable, selectedBulkTasks, recoveredBulkTasks, renderBulkToolbar, renderBulkCheckbox, renderBulkDeadlineForm } from './task-bulk-ui.js';
import { renderCalendar, renderCalendarActivityLegend } from "./calendar.js";
import { createTimetableUI } from "./timetable.js";
import { buildCalendarActivity, nextCalendarActivityChange } from "./calendar-activity.js";
import { createCalendarDrag } from "./calendar-drag.js";
import { renderQuickEntry, bindQuickEntry } from "./quick-entry.js";
import { createQuickAddJobs } from "./quick-add-jobs.js";
import { submitMaterialFiles } from "./quick-import-data.js";
import { renderTaskDrawer } from "./task-drawer.js";
import { renderPageHeading } from "./page-layout.js";
import { renderSettingsPage } from "./settings-page.js";
import { readGuide, writeGuide, renderGuide, guideComplete, manualTask, GUIDE_TASK_EXAMPLE } from "./guide.js";
import { readDeviceReminder } from "./system-push.js";
import { createCoach } from "./coach.js";
import { guideTour, GUIDE_TOURS } from "./guide-tours.js";
import { createSyncHealth, createTaskWatcher } from "./sync-health.js";
import { loadTaskEvidence } from "./task-evidence.js";
import { createStepsController } from "./task-steps.js";
import { createStudyPlanner, studyBlocks, studyDayMarkup, studyTasksByDay } from "./study-plan.js";
import { createDuplicateReview, createDuplicateSummary } from "./task-duplicates.js";
import { updateDOM, isComposing } from "./dom-update.js";
import { demoWorkspace } from "./demo.js";
import { createImportUI } from "./import-ui.js";
import { ignoreSender, mailAdditions } from "./mail-ui.js";
import { createAccountUI } from "./account-ui.js";
import { mountFocusTimer, focusDock } from "./focus-timer.js";
import { readNavigation, navigationURL } from "./navigation.js";
import { feedbackBox } from "./usage-feedback.js";
import { describeEnvironment } from "./environment-badge.js";
import { createWeeklyReview } from "./review-page.js";
import { createCompletionMinutes } from "./completion-minutes.js";
import { renderCourseBadge, renderCourseDot, syncCourseColors } from "./course-identity.js";
import { describeUserError, userErrorMarkup, submitErrorFeedback, resetErrorFeedback, pruneErrorFeedback } from "./user-errors.js";

const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const brandLogo = new URL("./assets/brand-logo.webp", import.meta.url).href;
const mascotPeek = new URL("./assets/mascot-peek.png", import.meta.url).href;

const app = document.querySelector("#app"),
  dialog = document.querySelector("#dialog"),
  drawer = document.querySelector("#task-drawer"),
  sidebarTooltip = document.querySelector("#sidebar-tooltip");
const params = new URLSearchParams(location.search);
let today = todayKey(), reviewDay = beijingToday(), dayTimer, deadlineTimer, nextDeadline = Infinity;
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  month: "long", day: "numeric", weekday: "long",
});
const dateLabel = () => dateFormat.format(new Date(today + "T12:00:00"));
let demo = params.get("demo") === "1",
  state = demo ? demoWorkspace(today) : readStore(),
  loading = !demo,
  loadError = "",

  drawerId = null,
  drawerEditing = false,
  drawerError = null,
  lastFocus = null,
  toastTimer,
  sidebarTooltipTimer,
  sidebarTooltipTarget,
  environment = null,
  backendRevision = "unknown";
let butler = null;
const busyTasks = new Set();
// Row positions for the next render to glide from.
let rowGlide = null, renderedPage = "";
function taskLocks() {
  const pending = demo ? null : pendingBulkTaskIds();
  return id => busyTasks.has(id) || Boolean(pending?.has(id));
}
const taskBusy = id => taskLocks()(id);
const bulkSelection = new Set(), trashBulkSelection = new Set();
let bulkMode = false, trashBulkMode = false, bulkRunning = false, bulkFailure = null, bulkSaveReceipt = 0;
function clearBulkSelection(exit = false) {
  bulkSelection.clear();
  trashBulkSelection.clear();
  bulkFailure = null;
  if (exit) bulkMode = trashBulkMode = false;
}
function canChangeTask(id, isBusy = taskBusy) {
  if (isBusy(id) || loading || session.changing) return false;
  if (!demo && session.sync === "error") {
    toast("请先重试保存或重新读取任务");
    return false;
  }
  return true;
}
function syncTaskControls() {
  if (recentTaskId) document.querySelector(`.task-row[data-task-id="${CSS.escape(recentTaskId)}"]`)?.setAttribute("data-just-added", "");
  const pending = demo ? null : pendingBulkTaskIds();
  const failed = !demo && session.sync === "error";
  const selector = busyTasks.size || pending?.size || failed
    ? "[data-task-complete],[data-restore-task]" : "[data-task-complete]:disabled,[data-restore-task]:disabled";
  document.querySelectorAll(selector).forEach(button => {
    const id = button.dataset.taskComplete ?? button.dataset.restoreTask;
    const disabled = failed || busyTasks.has(id) || Boolean(pending?.has(id));
    if (button.disabled !== disabled) button.disabled = disabled;
  });
}
function finishTask(id, epoch, repaint = false) {
  if (epoch !== accountVersion()) return;
  busyTasks.delete(id);
  if (repaint) render();
  else syncTaskControls();
  // Another operation must not replace an open editor's unsent draft.
  if (drawer.open && drawerId === id && !drawerEditing) updateDrawer();
}
async function stageTaskSave(saving, id, epoch, form) {
  const fields = !demo && taskWritesAreOnlineOnly() && form
    ? [...form.querySelectorAll('input,textarea,select,button')]
      .filter(field => !['drawer-cancel', 'drawer-close'].includes(field.dataset.action))
      .map(field => ({ field, disabled: field.disabled })) : [];
  for (const { field } of fields) field.disabled = true;
  try {
    await saving.staged;
    return epoch === accountVersion();
  } catch (error) {
    if (epoch === accountVersion()) {
      const message = form?.isConnected && form.querySelector("#task-edit-error");
      if (message) message.textContent = error.message;
      else toast(error.message);
      finishTask(id, epoch);
    }
    return false;
  } finally {
    if (epoch === accountVersion() && form?.isConnected)
      for (const { field, disabled } of fields) field.disabled = disabled;
  }
}
let preferences = {};
try {
  preferences = JSON.parse(localStorage.getItem("niuma.task-ui.v2") || "{}");
} catch {}
const ui = {
  ...readNavigation(params, { today, preferences }),
  query: "",
  course: "",
  source: "",
  dateFrom: "",
  dateTo: "",
  kind: "",
  filterOpen: false,
  noticesOpen: false,
  guideOpen: false,
  feedbackOpen: false,
  sidebarCollapsed: preferences.sidebarCollapsed === true,
};
const host = {
  escapeHtml: esc,
  icon,
  toast,
  render,
  renderPageHeading: workspaceHeading,
  revealImportResult(id) {
    const target = document.getElementById(id);
    if (!target) return;
    const root = document.documentElement;
    root.style.removeProperty("--recovery-scroll-space");
    // Allow even a result near the end of the page to align with the viewport top.
    const top = window.scrollY + target.getBoundingClientRect().top - 24;
    const pageBottom = window.scrollY + document.querySelector(".import-page").getBoundingClientRect().bottom;
    const space = Math.max(0, Math.ceil(top + window.innerHeight - pageBottom));
    root.style.setProperty("--recovery-scroll-space", `${space}px`);
    target?.focus({ preventScroll: true });
    target.scrollIntoView({ block: "start", inline: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  },
  clearImportResultHighlight() {
    document.querySelectorAll("[data-source-sync-highlight]").forEach(target => {
      target.removeAttribute("data-source-sync-highlight");
      target.removeAttribute("aria-description");
    });
    document.documentElement.style.removeProperty("--recovery-scroll-space");
  },
  openDialog,
  closeDialog,
  confirm: confirmAction,
  toastError,
  showSettings: () => navigatePage("settings"),
  afterSignIn() {
    // Signing in from the "我的" page leads to the tasks it unlocks.
    if (ui.page === "settings") {
      ui.page = "tasks";
      syncNavigation("replace");
    }
  },
  isDialogOpen: selector => dialog.open && Boolean(dialog.querySelector(selector)),
  refresh,
  async refreshSyncTasks(current) {
    if (!supportsTaskUpdates()) return refresh();
    const update = await readTaskUpdates(current);
    if (!current()) return;
    if (!update) return refresh();
    if (update.state) { state = update.state; render(); }
  },
  openTask(id) {
    if (state.tasks.some(task => task.id === id && !task.recycleBin)) openTask(id);
    else toast("这条任务或通知已不在当前列表中");
  },
  getState: () => state,
  onWorkspaceChange() {
    if (demo) return;
    state = readProjectedStore();
    render();
    if (drawer.open && !drawerEditing && editableTask(drawerId)) updateDrawer();
  },
  getCancelledTasks: () => demo ? [] : readCancelledTasks(),
  isDemo: () => demo,
  getImportSource: () => ui.importSource,
  isImportVisible: () => ui.page === "import",
  onTeachingStarted() { coach.refresh(); },
  onDeviceReminderChange(enabled) {
    guideReminderRead = null;
    if (guideReminder === enabled) return;
    guideReminder = enabled;
    if (ui.page === "tasks") render();
  },
  setState(next) {
    state = next;
    demo = false;
    const url = new URL(location.href);
    url.searchParams.delete("demo");
    history.replaceState(null, "", url);
    loadError = "";
    render();
    if (new URLSearchParams(location.search).has("reminder")) setTimeout(openReminder, 0);
    if (ui.page === "import") void imports.load();
  },
};
const imports = createImportUI(host),
  account = createAccountUI(host);
const timetable = createTimetableUI(host, { api, session, accountVersion, readStoredTimetable, acceptStoredTimetable });
const quickAdds = createQuickAddJobs({ render, toast, escapeHtml: esc, openHistory: id => openImportResult("text", id),
  updateProgress(id, label) {
    const note = document.querySelector(`[data-quick-status="${CSS.escape(id)}"]`);
    if (note) note.textContent = label;
  },
  async refreshTasks(requestIds) {
    const epoch = accountVersion();
    await flushStore();
    if (epoch !== accountVersion()) throw new Error("账号已切换");
    const update = supportsTaskUpdates() ? await readTaskUpdates() : null;
    if (epoch !== accountVersion()) throw new Error("账号已切换");
    const next = update ? update.state || readProjectedStore() : await refreshStore();
    const counts = new Map(requestIds.map(id => [id, 0])), first = new Map();
    if (epoch !== accountVersion()) return counts;
    state = next;
    for (const task of state.tasks) {
      const matched = new Set();
      for (const event of task.recognitionHistory || []) {
        if (counts.has(event.requestId)) matched.add(event.requestId);
      }
      for (const id of matched) {
        counts.set(id, counts.get(id) + 1);
        if (!first.has(id)) first.set(id, task.id);
      }
    }
    for (const id of requestIds) if (first.has(id)) recentTaskId = first.get(id);
    return counts;
  },
});
const calendarDrag = createCalendarDrag({ root: app, getTask: draggableTask, onDrop: dropTaskOnDate });
let renderedAccount = null, renderedDrawer = null, drawerVisit = 0;
let readQuickDraft = null, recentTaskId = "";
function draggableTask(id) {
  if (taskBusy(id) || loading || session.changing || ui.page !== "tasks" ||
      taskView() !== "calendar" ||
      dialog.open || drawer.open || !demo && !session.user) return null;
  return state.tasks.find((task) => task.id === id &&
    task.status !== "done" && !task.recycleBin);
}
function clearUndo() {
  clearTimeout(toastTimer);
  const el = document.querySelector("#toast");
  el.innerHTML = "";
  el.classList.remove("visible");
}
function clearQuickEntry() {
  if (!readQuickDraft) return;
  readQuickDraft.dispose();
  readQuickDraft = null;
  drawer.replaceChildren();
  drawer.classList.remove("is-quick-entry", "is-anchored");
}
function syncNavigation(method = "push") {
  const url = navigationURL(location.href, ui);
  if (!demo) url.searchParams.delete("demo");
  if (url.href !== location.href) history[method === "replace" ? "replaceState" : "pushState"](null, "", url);
}
function remember() {
  try {
    localStorage.setItem(
      "niuma.task-ui.v2",
      JSON.stringify({
        view: ui.view,
        mode: ui.mode,
        sidebarCollapsed: ui.sidebarCollapsed,
      }),
    );
  } catch {}
}
function toast(message, undo, extra) {
  const epoch = accountVersion();
  clearTimeout(toastTimer);
  const el = document.querySelector("#toast");
  el.innerHTML = extra?.linkMessage
    ? `<button type="button" id="toast-extra" class="import-toast"><span>${esc(message)}</span>${esc(extra.label)}</button>`
    : `<span>${esc(message)}</span>${undo ? '<button type="button" id="toast-undo">撤销</button>' : ""}${extra ? `<button type="button" id="toast-extra">${esc(extra.label)}</button>` : ""}`;
  el.classList.add("visible");
  if (extra)
    el.querySelector("#toast-extra").onclick = async () => {
      if (epoch !== accountVersion()) return;
      el.classList.remove("visible");
      try {
        await extra.run();
      } catch (e) {
        toastError(e);
      }
    };
  if (undo)
    el.querySelector("#toast-undo").onclick = async () => {
      if (epoch !== accountVersion()) return;
      try {
        const button = el.querySelector("#toast-undo");
        await undo();
        if (button === el.querySelector("#toast-undo")) el.classList.remove("visible");
      } catch (e) {
        toastError(e);
      }
    };
  toastTimer = setTimeout(
    () => el.classList.remove("visible"),
    undo || extra ? 7000 : 4000,
  );
}
function toastError(error, action = "general") {
  if (dialog.open) {
    let target = dialog.querySelector("[data-dialog-operation-error]");
    if (!target) {
      target = document.createElement("div");
      target.dataset.dialogOperationError = "";
      dialog.append(target);
    }
    target.innerHTML = userErrorMarkup(error, action);
    return;
  }
  if (drawer.open && !drawerEditing) {
    drawerError = { error, action };
    updateDrawer();
    return;
  }
  clearTimeout(toastTimer);
  const el = document.querySelector("#toast");
  el.innerHTML = `${userErrorMarkup(error, action)}<button type="button" class="btn quiet" data-action="error-dismiss">关闭提示</button>`;
  el.classList.add("visible");
}
// The app's own confirmation in place of the browser's confirm(), which looks foreign and
// is answered "cancel" automatically by some embedded browsers. Resolves false on cancel; on
// confirm, true, or { checked } when the dialog offers an extra choice (option: its label).
let confirmResolve = null;
function confirmAction({ title, message = "", confirmLabel = "确定", cancelLabel = "取消", danger = false, option = "" }) {
  confirmResolve?.(false);
  return new Promise(resolve => {
    confirmResolve = resolve;
    const lines = String(message).split(/\n+/).filter(Boolean).map(line => `<p>${esc(line)}</p>`).join("");
    openDialog(`<div class="confirm-dialog" role="alertdialog" aria-labelledby="dialog-heading"><h2 id="dialog-heading">${esc(title)}</h2>${lines ? `<div class="confirm-message">${lines}</div>` : ""}${option ? `<label class="confirm-option"><input type="checkbox" data-confirm-option><span>${esc(option)}</span></label>` : ""}<div class="dialog-actions"><button type="button" class="btn" data-confirm-answer="no">${esc(cancelLabel)}</button><button type="button" class="btn primary${danger ? " danger" : ""}" data-confirm-answer="yes">${esc(confirmLabel)}</button></div></div>`);
    dialog.querySelector('[data-confirm-answer="yes"]')?.focus();
  });
}
function settleConfirm(answer) {
  const resolve = confirmResolve;
  confirmResolve = null;
  resolve?.(answer);
}
function openDialog(html) {
  if (confirmResolve && !html.includes("confirm-dialog")) settleConfirm(false);
  hideSidebarTooltip();
  dialog.innerHTML = html;
  if (!dialog.querySelector("#dialog-heading")) {
    const heading = dialog.querySelector("h1,h2,h3");
    if (heading) heading.id = "dialog-heading";
    else dialog.setAttribute("aria-label", "操作面板");
  }
  if (!dialog.open) dialog.showModal();
}
// The floating focus button; during a round it carries the countdown.
function focusLauncher() {
  const dock = focusDock(session.user?.id);
  const state = dock ? dock.running ? " is-live" : " is-live is-paused" : "";
  scheduleLauncherTick(dock);
  return `<button type="button" id="focus-launcher" class="focus-launcher${state}" data-action="open-focus" aria-label="专注计时" aria-haspopup="dialog" aria-controls="dialog"${dock ? ` title="${dock.running ? "专注中" : "已暂停"}，剩余 ${dock.text}"` : ""}>${dock ? `<i class="focus-launcher-dot" aria-hidden="true"></i><span class="focus-launcher-time">${dock.text}</span>` : `${icon("timer")}<span>专注</span>`}</button>`;
}
let launcherTick;
let trackedRound = 0;
function scheduleLauncherTick(dock) {
  clearTimeout(launcherTick);
  if (!dock?.running) {
    // A running round that disappeared because its time ran out asks for confirmation.
    if (!dock && trackedRound && Date.now() >= trackedRound - 1000) promptFinishedFocus(trackedRound);
    trackedRound = 0;
    return;
  }
  trackedRound = dock.endsAt;
  // Same cadence as the panel's clock, so both show the same second.
  launcherTick = setTimeout(() => {
    const next = focusDock(session.user?.id);
    const launcher = document.querySelector("#focus-launcher");
    if (next?.running) {
      const time = launcher?.querySelector(".focus-launcher-time");
      if (time) {
        if (time.textContent !== next.text) time.textContent = next.text;
        launcher.title = `专注中，剩余 ${next.text}`;
      } else if (launcher) paintLauncher(launcher);
      return scheduleLauncherTick(next);
    }
    if (launcher) paintLauncher(launcher);
    else scheduleLauncherTick(next);
  }, 250);
}
// When a round runs out with the panel closed, reopen it so the result can be confirmed.
let promptedRound = 0;
function promptFinishedFocus(endsAt) {
  if (promptedRound === endsAt) return;
  promptedRound = endsAt;
  if (dialog.open && dialog.querySelector("#focus-timer")) return;
  const epoch = accountVersion();
  const open = () => {
    if (epoch === accountVersion() && session.user && !dialog.open) void actions["open-focus"]();
  };
  if (dialog.open) dialog.addEventListener("close", () => setTimeout(open, 0), { once: true });
  else open();
}
// Repaints the launcher in place so it keeps keyboard focus.
function paintLauncher(launcher) {
  const next = document.createElement("template");
  next.innerHTML = focusLauncher();
  const fresh = next.content.firstElementChild;
  launcher.className = fresh.className;
  if (fresh.title) launcher.title = fresh.title;
  else launcher.removeAttribute("title");
  launcher.innerHTML = fresh.innerHTML;
}
// After the focus panel closes, the launcher picks up the round's countdown.
function dockFocusPanel() {
  const launcher = document.querySelector("#focus-launcher");
  if (launcher) paintLauncher(launcher);
}
function closeDialog() {
  dialog.close();
  trashBulkMode = false;
  trashBulkSelection.clear();
}
dialog.addEventListener("click", event => {
  const answer = event.target.closest?.("[data-confirm-answer]")?.dataset.confirmAnswer;
  if (!answer) return;
  const option = dialog.querySelector("[data-confirm-option]");
  settleConfirm(answer === "yes" && (option ? { checked: option.checked } : true));
  closeDialog();
});
dialog.addEventListener("close", () => {
  settleConfirm(false);
  if (!dialog.open && dialog.querySelector("#focus-timer")) dockFocusPanel();
  if (!dialog.open) {
    trashBulkMode = false;
    trashBulkSelection.clear();
    account.closed?.();
    if (pendingTours.length) scheduleTour();
  }
});
async function refresh() {
  if (demo) return;
  state = await refreshStore();
  render();
}
const syncCourseIdentity = () => syncCourseColors(state.tasks.map(task => task.course), {
  scope: demo ? "demo" : session.user?.id ? `account:${session.user.id}` : "anonymous",
});
const editableTask = id => state.tasks.find(task => task.id === id);
let lastFilter;
function filtered() {
  const key = JSON.stringify([today, ui.scope, ui.query, ui.course, ui.source, ui.kind, ui.dateFrom, ui.dateTo]);
  if (!demo && lastFilter?.tasks === state.tasks && lastFilter.key === key) return lastFilter.rows;
  const rows = filterTasks(state.tasks, { ...ui, today });
  lastFilter = demo ? null : { tasks: state.tasks, key, rows };
  return rows;
}
const taskView = () => (ui.scope === "all" ? ui.view : "list");
const syncHealth = createSyncHealth({ onChange() {
  const alert = document.querySelector("#sync-alert");
  if (alert && ui.page === "tasks") updateDOM(alert, syncAlert());
} });
let teachingSummary = null;
const watchTasks = createTaskWatcher({ read(current) {
  const idle = () => current() && !calendarDrag.tracking();
  return idle() ? readTaskUpdates(idle) : null;
}, apply(update) {
  teachingSummary = { epoch: accountVersion(), active: update.active, last_check: update.last_check };
  if (imports.teachingConnected() === true) syncHealth.observe(session.user, teachingSummary);
  if (!update.state) return;
  state = update.state;
  render();
  if (drawer.open && !drawerEditing && editableTask(drawerId)) updateDrawer();
} });
function watchVisibleTasks(wake = false) {
  const visible = !loading && !demo && ui.page === "tasks" && document.visibilityState !== "hidden";
  watchTasks(visible && supportsTaskUpdates() && session.user ? accountVersion() : null, wake);
}
const calendarItems = () => filterTasks(state.tasks, { scope: "calendar", today });
const courses = () =>
  [...new Set(state.tasks.map((t) => t.course).filter(Boolean))].sort((a, b) =>
    a.localeCompare(b, "zh"),
  );
const sources = () =>
  [...new Set(state.tasks.map((t) => t.source || "手动添加"))].sort();
// The sidebar lists task views only; every entry switches to a real page.
const navTargets = {
  all: { label: "全部任务", icon: "tasks" },
  near: { label: "临近截止", icon: "clock" },
  done: { label: "已完成", icon: "check" },
  trash: { label: "回收站", icon: "trash" },
  review: { label: "周回顾", icon: "chart" },
};
function activeNav() {
  // Import sources are settings sub-pages.
  if (ui.page === "settings" || ui.page === "import") return "settings";
  if (ui.page === "review") return "review";
  return ui.scope;
}
function taskCounts() {
  return { ...countTaskScopes(state.tasks, today), trash: state.trash.length };
}
function navItem(key, count) {
  const { label, icon: name } = navTargets[key], active = activeNav() === key;
  if (!demo && !session.user) count = null; // Counts mean nothing before signing in.
  return `<button type="button" class="nav-item${active ? " active" : ""}" data-nav="${key}" aria-label="${label}" data-sidebar-label="${label}"${active ? ' aria-current="page"' : ""}>${icon(name)}<span class="nav-text">${label}</span>${count == null ? "" : `<span class="nav-count">${loading ? "…" : count}</span>`}</button>`;
}
function accountEntry() {
  const label = session.user ? "账号与设置" : "登录账号";
  const active = activeNav() === "settings";
  return `<button type="button" class="account-entry${active ? " active" : ""}" ${session.user ? 'data-nav="settings"' : 'data-account-action="open"'} aria-label="${label}" data-sidebar-label="${label}"${active ? ' aria-current="page"' : ""}><span class="avatar">${avatarContent(session.user, esc)}</span><span class="account-name">${esc(session.user?.name || "登录账号")}<small id="save-status">${demo ? "示例数据" : saveLabel()}</small>${!demo && session.user && !session.user.emailVerified ? '<small class="account-verification-hint">邮箱待验证</small>' : ""}</span>${icon("chevron")}</button>`;
}
// The shell renders before the account request settles. Quick entry must not open
// a login prompt for a returning student while the assistant is still hidden.
function quickEntryState() {
  return loading ? ' disabled aria-busy="true"' : "";
}
function sidebar(counts) {
  const toggleLabel = ui.sidebarCollapsed ? "展开侧栏" : "收起侧栏";
  return `<aside id="sidebar" class="sidebar" aria-label="主导航"><div class="sidebar-top"><button type="button" id="sidebar-toggle" class="icon-button sidebar-toggle" data-action="sidebar-toggle" aria-controls="sidebar" aria-expanded="${!ui.sidebarCollapsed}" aria-label="${toggleLabel}" data-sidebar-label="${toggleLabel}">${icon("sidebar")}</button><a href="/" class="brand" aria-label="牛马管理器"><img class="brand-logo" src="${esc(brandLogo)}" width="36" height="32" alt="" aria-hidden="true" decoding="async"><span>牛马管理器</span></a></div><button type="button" class="btn primary sidebar-add" data-action="task-new" aria-label="添加任务"${quickEntryState()} data-sidebar-label="添加任务">${icon("plus")}<span>添加任务</span></button><nav class="sidebar-nav" aria-label="页面"><div class="nav-group">${navItem("all", counts.all)}${navItem("near", counts.near)}${navItem("done", counts.done)}${navItem("trash", counts.trash)}</div>${demo || !session.user ? "" : `<div class="nav-group">${navItem("review", null)}</div>`}</nav><div class="sidebar-bottom">${demo ? '<div class="preview-note">示例预览 <a href="/">使用我的账号 ↗</a></div>' : ""}${accountEntry()}</div></aside>`;
}
function tabBar() {
  const active = activeNav();
  const tab = (key, label, markup, isActive) => `<button type="button" class="tab-item${isActive ? " active" : ""}" data-nav="${key}"${isActive ? ' aria-current="page"' : ""}>${markup}<span>${label}</span></button>`;
  return `<nav class="tab-bar" aria-label="主导航">${tab("all", "任务", icon("tasks"), ui.page === "tasks")}<button type="button" class="tab-add" data-action="task-new" aria-label="添加任务"${quickEntryState()}>${icon("plus")}</button>${tab("settings", "我的", session.user ? `<span class="avatar">${avatarContent(session.user, esc)}</span>` : icon("user"), active === "settings" || active === "review")}</nav>`;
}
function scopeChips(counts) {
  const active = activeNav();
  const chips = [["all", "全部"], ["near", "临近截止"], ["done", "已完成"], ["trash", "回收站"]]
    .map(([key, label]) => `<button type="button" class="scope-chip" data-nav="${key}" aria-pressed="${active === key}">${label}<span>${loading ? "…" : counts[key]}</span></button>`).join("");
  return `<div class="scope-chips" role="group" aria-label="任务范围">${chips}</div>`;
}
const mobileLayout = () => matchMedia("(max-width: 700px)").matches;
function hideSidebarTooltip() {
  clearTimeout(sidebarTooltipTimer);
  sidebarTooltipTarget?.removeAttribute("aria-describedby");
  sidebarTooltipTarget = null;
  sidebarTooltip.hidden = true;
}
function hasSidebarTooltip(button) {
  return button?.isConnected && !mobileLayout() &&
    (ui.sidebarCollapsed || button.id === "sidebar-toggle") &&
    !dialog.open && !drawer.open;
}
function showSidebarTooltip(button) {
  if (!hasSidebarTooltip(button)) return;
  sidebarTooltipTarget = button;
  sidebarTooltip.textContent = button.dataset.sidebarLabel;
  sidebarTooltip.hidden = false;
  const anchor = button.getBoundingClientRect();
  const tip = sidebarTooltip.getBoundingClientRect();
  sidebarTooltip.style.left = `${Math.max(8, Math.min(anchor.right + 10, innerWidth - tip.width - 8))}px`;
  sidebarTooltip.style.top = `${Math.max(8, Math.min(anchor.top + (anchor.height - tip.height) / 2, innerHeight - tip.height - 8))}px`;
  button.setAttribute("aria-describedby", "sidebar-tooltip");
}
function updateSidebarState() {
  hideSidebarTooltip();
  const toggleLabel = ui.sidebarCollapsed ? "展开侧栏" : "收起侧栏";
  document.querySelector(".workspace").classList.toggle("sidebar-collapsed", ui.sidebarCollapsed);
  const toggle = document.querySelector("#sidebar-toggle");
  toggle.setAttribute("aria-expanded", String(!ui.sidebarCollapsed));
  toggle.setAttribute("aria-label", toggleLabel);
  toggle.dataset.sidebarLabel = toggleLabel;
  if (environment) {
    const accountEntry = document.querySelector(".account-entry");
    if (ui.sidebarCollapsed) accountEntry.removeAttribute("title");
    else accountEntry.title = environment.detail;
  }
}
function saveLabel() {
  if (loading) return "连接中…";
  if (!session.user) return loadError ? "连接失败" : "未登录";
  return (
    { saving: "正在保存…", error: "保存失败", saved: "已保存" }[session.sync] ||
    "已保存"
  );
}
function bulkToggle(active, trash = false) {
  return `<button type="button" class="btn bulk-toggle${active ? ' selected' : ''}" data-bulk-action="${active ? 'exit' : 'enter'}"${trash ? ' data-bulk-context="trash"' : ''} ${bulkRunning ? 'disabled' : ''}>${icon(active ? 'close' : 'check')}${active ? '退出批量操作' : '批量操作'}</button>`;
}
function toolbar() {
  const searchLabel = ui.kind === "notice" ? "搜索通知" : ui.kind === "task" ? "搜索任务" : "搜索任务与通知";
  const dateLabel = ui.kind === "notice" ? "关键日期" : ui.kind === "task" ? "截止日期" : "日期范围";
  return `<div class="query-toolbar"><div class="query-search"><label class="search-field">${icon("search")}<input id="task-search" type="search" aria-label="${searchLabel}" placeholder="${searchLabel}" value="${esc(ui.query)}" autocomplete="off"></label>${hasFilters() ? '<button type="button" class="btn quiet reset-filters" data-action="filter-reset">清除</button>' : ""}</div><label class="course-filter filter-select${ui.course ? " has-course" : ""}"><span class="sr-only">课程筛选</span>${ui.course ? renderCourseDot(ui.course) : ""}<select id="course-filter" aria-label="课程筛选" title="${esc(ui.course || "全部课程")}"><option value="">全部课程</option>${courses()
    .map(
      (c) =>
        `<option ${ui.course === c ? "selected" : ""} value="${esc(c)}">${esc(c)}</option>`,
    )
    .join(
      "",
    )}</select>${icon("chevron")}</label><div class="filter-disclosure"><button type="button" class="btn filter-button ${ui.filterOpen || ui.kind || ui.source || ui.dateFrom || ui.dateTo ? "selected" : ""}" data-action="filter-toggle" aria-expanded="${ui.filterOpen}" aria-controls="advanced-filters">${icon("filter")}筛选${ui.kind || ui.source || ui.dateFrom || ui.dateTo ? '<span class="filter-dot"></span>' : ""}</button>${
    ui.filterOpen
      ? `<div id="advanced-filters" class="advanced-filters"><div class="filter-field"><label for="kind-filter">类型</label><span class="filter-select"><select id="kind-filter"><option value="">作业与通知</option><option value="task" ${ui.kind === "task" ? "selected" : ""}>只看作业</option><option value="notice" ${ui.kind === "notice" ? "selected" : ""}>只看通知</option></select>${icon("chevron")}</span></div><div class="filter-field"><label for="source-filter">来源</label><span class="filter-select"><select id="source-filter"><option value="">全部来源</option>${sources()
          .map(
            (s) =>
              `<option ${ui.source === s ? "selected" : ""} value="${esc(s)}">${esc(s)}</option>`,
          )
          .join(
            "",
          )}</select>${icon("chevron")}</span></div>
        <fieldset class="filter-dates"><legend>${dateLabel}</legend><div class="filter-range">
          <span class="filter-from" aria-hidden="true">从</span>
          <input id="date-from" aria-label="${dateLabel}起始日期" type="date" value="${esc(ui.dateFrom)}">
          <span aria-hidden="true">至</span>
          <input id="date-to" aria-label="${dateLabel}结束日期" type="date" value="${esc(ui.dateTo)}">
        </div></fieldset></div>`
      : ""
  }</div>${bulkToggle(bulkMode)}</div>`;
}
function monthLabel() {
  const d = new Date(ui.anchor + "T12:00:00");
  return `${d.getFullYear()}年 ${d.getMonth() + 1}月`;
}
function calendarTools() {
  return `<div class="calendar-tools"><div class="calendar-period"><h2>${monthLabel()}</h2><div class="calendar-arrows"><button type="button" class="icon-button" data-action="calendar-prev" aria-label="${ui.mode === "month" ? "上个月" : "上一周"}">${icon("chevron", "flip")}</button><button type="button" class="icon-button" data-action="calendar-next" aria-label="${ui.mode === "month" ? "下个月" : "下一周"}">${icon("chevron")}</button><button type="button" class="btn quiet" data-action="calendar-today">今天</button></div></div><div class="calendar-options">${demo ? "" : `<button type="button" class="btn quiet planner-entry" data-action="planner-open" aria-label="安排学习" aria-haspopup="dialog" title="把剩余工作排进学习时间">${icon("clock")}<span>安排学习</span></button>`}<button type="button" class="btn quiet timetable-entry" data-timetable-open aria-haspopup="dialog" aria-label="导入课表" title="导入课表">${icon("grid")}<span>课表</span></button><label class="jump-control" title="跳转日期">${icon("calendar")}<span class="sr-only">跳转日期</span><input id="calendar-jump" type="date" value="${esc(ui.selectedDate)}" aria-label="跳转日期"></label><div class="segmented" aria-label="日历范围"><button type="button" data-calendar-mode="month" aria-pressed="${ui.mode === "month"}">月</button><button type="button" data-calendar-mode="week" aria-pressed="${ui.mode === "week"}">周</button></div></div></div>`;
}
const hasFilters = () => Boolean(ui.query || ui.course || ui.kind || ui.source || ui.dateFrom || ui.dateTo);
const isFirstRun = () => !demo && !state.tasks.length && !state.trash.length;
function listEmptyState() {
  const noun = ui.kind === "notice" ? "通知" : ui.kind === "task" ? "作业" : "任务或通知";
  if (hasFilters())
    return `<div class="empty-panel" role="status"><p class="empty-title">没有符合条件的${noun}</p><p class="empty-copy">换个关键词，或清除筛选条件后再看看。</p><button type="button" class="btn" data-action="filter-reset">清除筛选</button></div>`;
  const [title, copy] = {
    all: ["没有待完成的任务", "完成的任务可以在「已完成」中查看。"],
    near: ["未来 7 天没有要截止的任务", "临近截止的任务和通知会集中显示在这里。"],
    done: ["还没有已完成的任务", "勾选完成的任务和已读的通知会保留在这里，可以随时恢复。"],
  }[ui.scope] || ["没有任务", ""];
  return `<div class="empty-panel" role="status"><p class="empty-title">${title}</p><p class="empty-copy">${copy}</p></div>`;
}
// "开始使用" guide state lives per account in localStorage; step status is derived.
let guideReminder = null, guideReminderRead = null, teachingStateRequested = "", mailStateRequested = "";
// Read the teaching connection once per account, outside the render that asked for it.
function requestTeachingState() {
  const owner = session.user?.id;
  if (!owner || session.changing || demo || teachingStateRequested === owner || imports.teachingConnected() !== null) return;
  teachingStateRequested = owner;
  queueMicrotask(() => { if (session.user?.id === owner) void imports.ensureCredentials(); });
}
function requestMailState() {
  const owner = session.user?.id;
  if (!owner || session.changing || demo || mailStateRequested === owner || imports.mailGuideDone() !== null) return;
  mailStateRequested = owner;
  queueMicrotask(() => { if (session.user?.id === owner) void imports.ensureMail(); });
}
function guideStatus(saved) {
  if (!guideReminderRead && guideReminder === null && !session.changing) {
    const read = readDeviceReminder(session.user.id);
    guideReminderRead = read;
    void read.then(enabled => {
      if (guideReminderRead === read) host.onDeviceReminderChange(enabled);
    });
  }
  requestMailState();
  const tried = saved.taskTried || state.tasks.some(manualTask) || state.trash.some(manualTask);
  return { teaching: imports.teachingConnected(), mail: imports.mailGuideDone(), task: tried, reminder: guideReminder };
}
// When a guide step turns done during this visit, walk the user to where that
// feature lives so they can find it again. Each tour runs once per account;
// the finished step keeps an "入口在哪？" link to replay it.
const coach = createCoach({ escapeHtml: esc, mascot: mascotPeek, onEnd: scheduleTour });
let guideSeen = { owner: "", status: {} }, pendingTours = [], tourTimer = 0;
function watchGuideProgress() {
  if (demo || loading || !session.user) return;
  const owner = session.user.id;
  if (guideSeen.owner !== owner) { guideSeen = { owner, status: {} }; pendingTours = []; }
  // The task step is queued by the quick entry itself: task lists arrive and
  // change for many reasons, so a status change there says nothing.
  const status = guideStatus(readGuide(owner));
  for (const key of ["teaching", "mail", "reminder"]) {
    if (status[key] === null || status[key] === undefined) continue;
    if (guideSeen.status[key] === false && status[key] === true) queueTour(key);
    guideSeen.status[key] = status[key];
  }
  if (pendingTours.length) scheduleTour();
}
function queueTour(key) {
  if (!session.user) return;
  const saved = readGuide(session.user.id);
  if (!saved.dismissed && !saved.toured?.[key] && !pendingTours.includes(key)) pendingTours.push(key);
}
function cancelTours() {
  clearTimeout(tourTimer);
  pendingTours = [];
  coach.end();
}
drawer.addEventListener("close", scheduleTour);
function scheduleTour() {
  if (!pendingTours.length) return;
  clearTimeout(tourTimer);
  // Let a closing dialog or a page change settle before dimming the screen.
  tourTimer = setTimeout(() => {
    if (!pendingTours.length || coach.active() || dialog.open || drawer.open || butler?.isOpen() || !session.user) return;
    if (guideSeen.owner !== session.user.id) return cancelTours();
    const saved = readGuide(session.user.id);
    if (saved.dismissed) return cancelTours();
    pendingTours = pendingTours.filter(key => !saved.toured?.[key]);
    if (pendingTours.length) startTour(pendingTours.shift(), { auto: true });
  }, 600);
}
function startTour(key, { auto = false } = {}) {
  if (!session.user || !GUIDE_TOURS.includes(key)) return;
  const saved = readGuide(session.user.id);
  writeGuide(session.user.id, { ...saved, toured: { ...saved.toured, [key]: true } });
  hideSidebarTooltip();
  // Saving the account is not the end: the sync still has to be switched on.
  const starts = imports.teachingStarts();
  const setup = key === "teaching" && auto && ui.page === "import" && ui.importSource === "teaching" &&
    document.querySelector(".teaching-controls") ? { started: () => imports.teachingStarts() > starts } : null;
  coach.start(() => guideTour(key, { mobile: mobileLayout(), setup }));
}
function guideMarkup(full) {
  if (demo || !session.user || ui.scope !== "all") return "";
  const saved = readGuide(session.user.id);
  if (saved.dismissed) return "";
  const status = guideStatus(saved);
  const mode = guideComplete(status) && !ui.guideOpen ? "finished" : full ? "full" : "compact";
  return renderGuide({ status, mode, expanded: ui.guideOpen, mobile: mobileLayout(), mascot: mascotPeek, escapeHtml: esc, icon });
}
function onboardingPanel() {
  return guideMarkup(true) || `<div class="empty-panel" role="status"><p class="empty-title">当前还没有任务</p><p class="empty-copy">点「添加任务」手动输入或粘贴通知，也可以在设置里连接教学网自动同步。</p></div>`;
}
function welcomePage() {
  const features = [
    ["import", "教学网同步", "连接账号后自动整理课程作业与通知"],
    ["mail", "邮件自动整理", "绑定邮箱后每小时从新邮件中提取任务与通知"],
    ["plus", "粘贴即识别", "粘贴通知或拖入文件，自动提取任务和截止时间"],
    ["bell", "日历与提醒", "在日历中安排，截止前通过系统通知提醒"],
  ].map(([name, title, copy]) => `<li>${icon(name)}<div><strong>${title}</strong><span>${copy}</span></div></li>`).join("");
  return `<section class="welcome" aria-labelledby="page-title"><img class="welcome-mascot" src="${esc(mascotPeek)}" width="156" height="84" alt="" aria-hidden="true" decoding="async"><h1 id="page-title" tabindex="-1">把截止日期交给牛马管理器</h1><p class="welcome-copy">自动收集教学网作业与通知，所有截止日期汇总在清单和日历里，快到期时提醒你。</p><div class="welcome-actions"><button type="button" class="btn primary" data-account-action="open">登录</button><button type="button" class="btn" data-account-action="register">注册账号</button><a class="btn quiet" href="/?demo=1">先看示例 ↗</a></div><ul class="welcome-features">${features}</ul></section>`;
}
function taskResults(tasks) {
  const now = new Date();
  if (taskView() === "list") {
    if (ui.scope === "all" && isFirstRun()) return onboardingPanel();
    scheduleDeadlineRefresh(tasks, now);
    const recent = recentTaskId && !tasks.some(task => task.id === recentTaskId)
      ? state.tasks.find(task => task.id === recentTaskId && task.status !== "done" && !task.recycleBin) : null;
    const outsideView = recent ? `<section class="quick-outside-result"><h3>刚添加 · 当前列表之外</h3>${renderTaskRow(recent, { escapeHtml: esc, icon, today, now })}</section>` : "";
    return `${outsideView}${tasks.length ? renderTaskList(tasks, { escapeHtml: esc, icon, today, now, sorted: true, flags: duplicateSummary.ensure(), noticesOpen: ui.noticesOpen || ui.kind === "notice", bulk: { active: bulkMode, selected: bulkSelection, busy: bulkRunning, isBusy: bulkMode ? taskLocks() : null } }) : listEmptyState()}`;
  }
  const items = calendarItems();
  const activityTasks = demo ? state.tasks : readSavedTasks();
  scheduleDeadlineRefresh(activityTasks, now);
  const studies = studyBlocks(state.tasks);
  const studiesByDay = studyTasksByDay(studies);
  const activityByDay = buildCalendarActivity(activityTasks, { today, now, studiesByDay });
  const grid = renderCalendar({ tasks: items, activityByDay, classes: timetable.events(), studiesByDay,
    anchorDate: ui.anchor, mode: ui.mode, selectedDate: ui.selectedDate, today, now, allowDateDrag: true, escapeHtml: esc });
  const panel = renderDayPanel({ tasks: items, activityTasks, activityByDay, selectedDate: ui.selectedDate, pane: ui.pane,
    classesMarkup: ui.pane === "day" ? timetable.day(ui.selectedDate) : "",
    studyMarkup: ui.pane === "day" ? studyDayMarkup(studies, ui.selectedDate, esc, icon) : "",
    allowDateDrag: true, escapeHtml: esc, icon, today, now });
  return `${calendarTools()}${renderCalendarActivityLegend()}<div class="calendar-layout${studies.length ? " has-study" : ""}"><div class="calendar-grid-wrap" id="calendar-grid">${grid}</div>${panel}</div>`;
}
function bulkControls(trash = false, rows = trash ? state.trash : filtered()) {
  const visible = rows.filter(isBulkSelectable);
  const selected = trash ? trashBulkSelection : bulkSelection;
  const tasks = selectedBulkTasks(visible, selected);
  const isBusy = taskLocks();
  return renderBulkToolbar({ tasks, available: visible, selected, busy: bulkRunning,
    blocked: tasks.some(task => isBusy(task.id)) || !demo && session.sync === 'error',
    error: bulkFailure?.trash === trash ? bulkFailure.error.message || '保存未完成，请重试' : '',
    trash, escapeHtml: esc });
}
function trashResults() {
  const isBusy = taskLocks();
  const rows = state.trash.map(task => `<div class="trash-row">${trashBulkMode ? renderBulkCheckbox(task, { selected: trashBulkSelection, escapeHtml: esc, trash: true, disabled: bulkRunning || isBusy(task.id) }) : ''}<span class="trash-title">${esc(task.title)}</span>${task.course ? renderCourseBadge(task.course) : ''}<button type="button" class="btn quiet" data-restore-task="${esc(task.id)}" ${isBusy(task.id) ? 'disabled' : ''}>恢复</button></div>`).join('');
  return rows ? `<div class="trash-list">${rows}</div>` : '<div class="empty-panel" role="status"><p class="empty-title">回收站是空的</p><p class="empty-copy">在任务详情里删除的任务会先放在这里，可以随时恢复。</p></div>';
}
function trashPage(heading, counts) {
  const controls = trashBulkMode || state.trash.length ? bulkToggle(trashBulkMode, true) : '';
  return `<section class="task-page is-trash${trashBulkMode ? " is-bulk-mode" : ""}">${heading}${scopeChips(counts)}${controls ? `<div class="query-toolbar trash-toolbar"><p class="status-note">删除的任务会保留在这里，恢复后回到原来的清单。</p>${controls}</div>` : ''}<div id="bulk-controls">${trashBulkMode ? bulkControls(true) : ''}</div><div id="task-results">${trashResults()}</div></section>`;
}
function repaintBulkControls() {
  const controls = document.querySelector('#bulk-controls');
  const trash = ui.scope === 'trash';
  if (controls) updateDOM(controls, (trash ? trashBulkMode : bulkMode && taskView() === 'list') ? bulkControls(trash) : '');
}
function workspaceHeading({ summary = false, ...options }) {
  return renderPageHeading({
    ...options,
    metadata: options.metadata ?? `${summary ? summaryMarkup() : ""}<time class="main-date" datetime="${today}">${esc(dateLabel())}</time>`,
    escapeHtml: esc,
  });
}
// What is due soon, at a glance, in place of a bare date.
function summaryMarkup() {
  const { overdue, today: dueToday, week } = deadlineSummary(state.tasks, today, new Date());
  const parts = [];
  if (overdue) parts.push(`<span class="is-overdue">已逾期 <b>${overdue}</b></span>`);
  parts.push(dueToday ? `<span class="is-today">今天截止 <b>${dueToday}</b></span>` : "<span>今天没有截止</span>");
  if (week > dueToday) parts.push(`<span>7 天内 <b>${week}</b></span>`);
  return `<p class="deadline-summary">${parts.join("")}</p>`;
}
function describeRecoveredEdit(intent) {
  const actions = { save: "编辑任务", status: "更改完成状态", deadline: "更改日期", trash: "移入回收站",
    restore: "从回收站恢复", complete: "标为已完成", reopen: "标为未完成", undo: "撤销批量操作" };
  const action = actions[intent.action || intent.kind] || "更新任务";
  const titles = [intent.draft?.title, intent.expected?.title, ...(intent.tasks || []).map(task => task.expected?.title)];
  return [action, ...titles.filter(Boolean)].join(" · ");
}
function recoveredDraftsMarkup() {
  return session.recoveredDrafts.map(({id, intent}) => {
    const original = intent.quickRecognition;
    const content = original
      ? `<span>旧录入尚未提交 · ${esc(original.referenceDay)} · ${esc(original.text.slice(0, 70))}</span>
         <button type="button" class="btn quiet" data-recover-draft="${esc(id)}">取回原文</button>`
      : `<details><summary>有一项修改涉及尚未创建的旧任务，需手动处理</summary><p>${esc(describeRecoveredEdit(intent))}</p><details><summary>查看原始修改记录</summary><pre>${esc(JSON.stringify(intent, null, 2))}</pre></details></details>`;
    return `<div class="connection-alert">${content}<button type="button" class="btn quiet" data-dismiss-draft="${esc(id)}">移除本地记录</button></div>`;
  }).join("");
}
function tasksPage(counts) {
  if (!demo && !session.user) return welcomePage();
  const view = taskView();
  const label = navTargets[ui.scope]?.label || "全部任务";
  if (ui.scope === "trash") return trashPage(workspaceHeading({ title: label, count: state.trash.length, countId: "result-count" }), counts);
  // The calendar is another way to look at all tasks, so it is a view switch, not a page.
  const viewSwitch = ui.scope === "all" ? `<div class="segmented view-switch" role="group" aria-label="显示方式"><button type="button" data-task-view="list" aria-pressed="${view === "list"}">${icon("tasks")}<span>列表</span></button><button type="button" data-task-view="calendar" aria-pressed="${view === "calendar"}">${icon("calendar")}<span>日历</span></button></div>` : "";
  const tasks = view === "list" ? filtered() : null;
  const firstRun = ui.scope === "all" && isFirstRun();
  const heading = workspaceHeading({ title: label, count: tasks?.length ?? counts.all, countId: "result-count", controls: viewSwitch, summary: !firstRun && ["all", "near"].includes(ui.scope) });
  const guide = firstRun ? "" : guideMarkup(false);
  return `<section class="task-page ${view === "calendar" ? "is-calendar" : ""}${bulkMode ? " is-bulk-mode" : ""}">${heading}${scopeChips(counts)}${guide}${view === "list" && !firstRun ? toolbar() : ""}<div id="bulk-controls">${view === "list" && bulkMode ? bulkControls(false, tasks) : ""}</div>${recoveredDraftsMarkup()}${quickAdds.markup()}<div id="task-results">${taskResults(tasks)}</div><datalist id="course-options">${courses()
    .map((c) => `<option value="${esc(c)}">`)
    .join("")}</datalist></section>`;
}
function teachingAlert() {
  const failure = !demo && session.user && ui.page === "tasks" ? syncHealth.alert() : null;
  return failure ? `<div class="connection-alert teaching-sync-alert" role="alert"><div class="sync-error-message"><strong>教学网同步出现问题</strong><p>${esc(failure.message)}</p></div><div class="alert-actions"><button type="button" class="btn" data-history-focus="teaching" data-history-target="${esc(failure.id)}">查看详情</button><button type="button" class="btn quiet" data-action="sync-alert-dismiss">忽略</button></div></div>` : "";
}
const MAIL_ALERT_KEY = "niuma.mail-alert-dismissed";
const mailAlertDismissed = () => { try { return new Set(JSON.parse(localStorage.getItem(MAIL_ALERT_KEY) || "[]")); } catch { return new Set(); } };
function mailAlert() {
  if (demo || !session.user || ui.page !== "tasks") return "";
  const alert = imports.mailPauseAlert(mailAlertDismissed());
  if (alert === null) requestMailState();
  return alert ? `<div class="connection-alert mail-pause-alert" role="alert"><div class="sync-error-message"><strong>邮箱暂停检查</strong><p>${esc(alert.message)}</p></div><div class="alert-actions"><button type="button" class="btn" data-nav="mail">去处理</button><button type="button" class="btn quiet" data-action="mail-alert-dismiss" data-mail-alert-keys="${esc(alert.keys.join(" "))}">忽略</button></div></div>` : "";
}
// After a flagged mail task is deleted: ignore its sender, or stop extracting its type.
async function openMailFollowUp(origin, epoch) {
  const type = await imports.mailTypeChoice(origin.type).catch(() => null);
  if (epoch !== accountVersion()) return;
  const choices = [
    type && `<button type="button" class="btn" data-follow-up="type"><strong>不再提取「${esc(type.label)}」</strong><small>所有邮箱都不再自动加入这一类，可以随时在识别偏好里打开</small></button>`,
    origin.senderAddress && `<button type="button" class="btn" data-follow-up="sender"><strong>忽略 ${esc(origin.senderAddress)}</strong><small>这个发件人以后的邮件都不再识别</small></button>`,
  ].filter(Boolean).join("");
  if (!choices) return;
  openDialog(`<header class="dialog-header"><h2>以后少收到这类内容</h2><button type="button" class="icon-button" data-action="dialog-close" aria-label="关闭">${icon("close")}</button></header><p class="status-note">刚删除的任务来自邮件${origin.subject ? `「${esc(origin.subject)}」` : ""}。选一种方式，以后少加入类似内容：</p><div class="mail-follow-up">${choices}</div><p class="error" data-follow-up-error role="alert"></p>`);
  for (const button of dialog.querySelectorAll("[data-follow-up]")) button.onclick = async () => {
    const kind = button.dataset.followUp;
    for (const other of dialog.querySelectorAll("[data-follow-up]")) other.disabled = true;
    try {
      if (kind === "type") {
        closeDialog();
        if (await imports.disableMailType(type.id) && epoch === accountVersion()) toast(`以后不再提取「${type.label}」，可在识别偏好里重新打开`);
      } else {
        await ignoreSender(origin.accountId, origin.senderAddress);
        closeDialog();
        if (epoch === accountVersion()) toast(`以后不再识别 ${origin.senderAddress} 的邮件`);
      }
    } catch (error) {
      if (dialog.open) {
        dialog.querySelector("[data-follow-up-error]").textContent = describeUserError(error).message;
        for (const other of dialog.querySelectorAll("[data-follow-up]")) other.disabled = false;
      } else toastError(error);
    }
  };
}
function syncAlert() {
  return loadError
    ? `<div class="connection-alert">${userErrorMarkup(loadError, "tasks_load")}<button type="button" class="btn quiet" data-action="reconnect">重新连接</button></div>`
    : session.sync === "error" && !demo
      ? `<div class="connection-alert task-save-alert"><div class="sync-error-message"><strong>修改未能确认，请核对后重试。</strong>${userErrorMarkup(session.failure || session.error, "tasks_save")}<p>${taskWritesAreOnlineOnly() ? '待保存操作仅保留在当前页面，刷新或关闭后无法自动恢复。' : '待保存操作保留在当前浏览器。'}${session.conflict ? '重新读取将放弃本页待保存的修改。' : '重试前会先核对服务器是否已经保存。'}</p></div><button type="button" class="btn quiet" data-action="${session.conflict ? "reload" : "retry-save"}">${session.conflict ? "重新读取" : "重试保存"}</button></div>`
      : (!demo && session.user && taskWritesAreOnlineOnly()
        ? '<p class="status-note">当前入口使用在线保存，请等到“已保存”后再刷新或关闭页面。</p>' : '') + teachingAlert() + mailAlert();
}
function focusToken(el) {
  if (el?.id) return { id: el.id };
  const key = Object.keys(el?.dataset || {}).find((key) =>
    [
      "action",
      "taskOpen",
      "taskComplete",
      "noticeRead",
      "nav",
      "calendarDay",
      "agendaDay",
      "calendarMode",
      "calendarPane",
      "accountAction",
      "bulkAction",
      "bulkSelect",
      "bulkTrashSelect",
    ].includes(key),
  );
  return key ? { key, value: el.dataset[key] } : null;
}
function restoreFocus(token) {
  if (!token) return;
  const active = document.activeElement;
  if (token.id ? active?.id === token.id : active?.dataset?.[token.key] === token.value) return;
  const el = token.id
    ? document.getElementById(token.id)
    : [...document.querySelectorAll("button,input")].find(
        (el) => el.dataset[token.key] === token.value,
      );
  if (el && !el.disabled) el.focus({ preventScroll: true });
}
function refreshToday() {
  const next = todayKey();
  if (next === today) return false;
  today = next;
  readQuickDraft?.refreshDay();
  if (drawer.open && !drawerEditing) updateDrawer();
  return true;
}
function syncToday() {
  watchVisibleTasks(true);
  const beijing = beijingToday();
  if (document.visibilityState !== "hidden" && reviewDay !== beijing) {
    reviewDay = beijing;
    weeklyReview.invalidate();
  }
  if (document.visibilityState !== "hidden" && refreshToday()) {
    if (ui.page === "tasks") render();
    else {
      // Keep the import form and any unsaved review draft intact.
      const label = document.querySelector(".main-date");
      if (label) {
        label.dateTime = today;
        label.textContent = dateLabel();
      }
    }
  } else if (document.visibilityState !== "hidden" && ui.page === "tasks" && Date.now() >= nextDeadline) renderResults();
  clearTimeout(dayTimer);
  const now = new Date();
  const localMidnight = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  const beijingMidnight = Date.parse(beijing + "T00:00:00+08:00") + 86_400_000;
  dayTimer = setTimeout(syncToday, Math.min(localMidnight, beijingMidnight) - now);
}
function scheduleDeadlineRefresh(tasks, now) {
  clearTimeout(deadlineTimer);
  const next = nextCalendarActivityChange(tasks, { today, now });
  nextDeadline = next ?? Infinity;
  if (next === null || loading) return;
  const update = () => {
    if (document.visibilityState === "hidden" || ui.page !== "tasks") return;
    if (taskView() === "calendar" && (busyTasks.size || document.body.classList.contains?.("is-calendar-dragging"))) {
      deadlineTimer = setTimeout(update, 500);
      return;
    }
    renderResults();
  };
  deadlineTimer = setTimeout(update, Math.max(1, next - Date.now()));
}
function render() {
  clearTimeout(deadlineTimer);
  calendarDrag.cancel();
  refreshToday();
  syncCourseIdentity();
  hideSidebarTooltip();
  imports.setVisible(ui.page === "import" && !demo && !loading);
  const focus = document.activeElement,
    token = focusToken(focus),
    focusId = focus?.id,
    start = focus?.selectionStart,
    end = focus?.selectionEnd;
  const epoch = accountVersion();
  const counts = taskCounts();
  if (!loading && (ui.page === "tasks" || ui.page === "settings")) requestTeachingState();
  const page = loading ? `${workspaceHeading({ title: "全部任务" })}${loadingSkeleton()}`
    : ui.page === "import" ? `<section class="import-page">${imports.render()}</section>`
    : ui.page === "settings" ? settingsPage()
    : ui.page === "review" && !demo && session.user ? reviewPage()
    : tasksPage(counts);
  watchVisibleTasks();
  // Sync health only matters once a teaching account is connected.
  if (!demo && session.user && ui.page === "tasks" && !loading && imports.teachingConnected() === true) {
    if (!supportsTaskUpdates()) syncHealth.check(session.user);
    else if (teachingSummary?.epoch === epoch) syncHealth.observe(session.user, teachingSummary);
  }
  const launcher = !demo && session.user && !loading
    ? focusLauncher() : "";
  updateDOM(app, `<div class="workspace ${ui.sidebarCollapsed ? "sidebar-collapsed" : ""}">${sidebar(counts)}<main id="main"><div class="page-frame"><div id="sync-alert">${syncAlert()}</div>${page}</div>${launcher}</main>${tabBar()}</div>`, { reset: renderedAccount !== epoch });
  renderedAccount = epoch;
  butler?.sync(!demo && !loading && !session.changing ? session.user?.id : null, epoch);
  if (!focusId) restoreFocus(token);
  if (focusId) {
    const next = document.getElementById(focusId);
    if (next) {
      if (next !== document.activeElement) next.focus({ preventScroll: true });
      if (!isComposing(next) && typeof start === "number" && next.setSelectionRange)
        try {
          next.setSelectionRange(start, end);
        } catch {}
    }
  }
  syncTaskControls();
  playRowGlide();
  const pageKey = loading ? "loading" : `${ui.page}:${ui.page === "tasks" ? ui.scope : ""}`;
  if (renderedPage && pageKey !== renderedPage) enterPage(document.querySelector("#main .page-frame"));
  renderedPage = pageKey;
  if (environment && !ui.sidebarCollapsed)
    document.querySelector(".account-entry").title = environment.detail;
  pruneErrorFeedback();
  watchGuideProgress();
}
// Placeholder rows shaped like the task list, so the page does not jump when tasks arrive.
function loadingSkeleton() {
  const row = (width) => `<div class="skeleton-row"><i class="skeleton-dot"></i><span><i style="width:${width}%"></i><i></i></span></div>`;
  return `<div class="loading-state" role="status"><span class="sr-only">正在读取任务…</span><div class="skeleton-card" aria-hidden="true"><i class="skeleton-heading"></i>${[46, 62, 38, 54].map(row).join("")}</div></div>`;
}
function renderResults() {
  calendarDrag.cancel();
  if (refreshToday()) return render();
  syncCourseIdentity();
  const token = focusToken(document.activeElement);
  const restore = document.querySelector("#task-results")?.contains(document.activeElement);
  const results = document.querySelector("#task-results");
  if (!results) return;
  if (ui.scope === "trash") return render();
  const tasks = taskView() === "list" ? filtered() : null;
  updateDOM(results, taskResults(tasks));
  repaintBulkControls();
  syncTaskControls();
  document.querySelector("#result-count").textContent = tasks?.length ?? taskCounts().all;
  const summary = document.querySelector(".deadline-summary");
  if (summary) summary.outerHTML = summaryMarkup();
  if (restore && token) restoreFocus(token);
  playRowGlide();
}
function playRowGlide() {
  const before = rowGlide;
  rowGlide = null;
  glideRows(before);
}
function navigatePage(page, scope = ui.scope) {
  clearBulkSelection(true);
  recentTaskId = "";
  ui.page = page;
  ui.scope = scope;
  syncNavigation();
  render();
  window.scrollTo(0, 0);
}
function openImportResult(focus, id) {
  navigateTo("history");
  return imports.locateHistory(focus, id);
}
function navigateTo(key) {
  if (key === "calendar") {
    ui.view = "calendar";
    remember();
    navigatePage("tasks", "all");
  } else if (["all", "near", "done", "trash"].includes(key)) navigatePage("tasks", key);
  else if (key.startsWith("history:")) {
    imports.focusHistory(key.slice("history:".length));
    navigateTo("history");
  }
  else if (key === "teaching" || key === "public" || key === "history" || key === "mail") {
    if (ui.page === "import" && ui.importSource !== key) imports.dismissRecoveryHighlight();
    ui.importSource = key;
    navigatePage("import");
    void imports.load();
  } else if (key === "settings") navigatePage("settings");
  else if (key === "review" && !demo) {
    if (!requireAccount()) return;
    navigatePage("review");
    void weeklyReview.load();
  }
}
function reviewPage() {
  if (!weeklyReview.loaded()) queueMicrotask(() => {
    if (ui.page === "review" && !weeklyReview.loaded()) void weeklyReview.load();
  });
  return weeklyReview.render();
}
async function refreshButler(changes) {
  if (demo || !session.user || !changes.length) return;
  if (changes.some(key => ["tasks", "focus", "feedback", "availability", "profile", "preferences", "timetable"].includes(key))) {
    const epoch = accountVersion();
    const next = await refreshStore();
    if (epoch !== accountVersion()) return;
    state = next;
    if (changes.includes("tasks") || changes.includes("focus") || changes.includes("feedback")) weeklyReview.invalidate();
    render();
    if (drawer.open && !drawerEditing && editableTask(drawerId)) updateDrawer();
  }
  if (ui.page === "import" && (changes.includes("sources") || changes.includes("tasks"))) void imports.load();
}
async function navigateButler({ target, date, taskId, focus, record }) {
  if (!session.user || demo) return;
  if (taskId) {
    const task = editableTask(taskId);
    if (!task) {
      if (state.trash.some(t => t.id === taskId)) navigateTo("trash");
      else toast("这项任务已变化，请重新查询");
      return;
    }
    openTask(taskId);
  } else if (target === "history" && ["text", "teaching", "mail", "public"].includes(focus) && record) {
    await openImportResult(focus, record);
  } else if (target === "tasks") {
    ui.view = "list";
    navigateTo("all");
  } else if (target === "calendar") {
    if (date && shiftDay(date, 0) === date) Object.assign(ui, { selectedDate: date, anchor: date, pane: "day" });
    navigateTo("calendar");
  } else if (target === "review" && date) {
    navigatePage("review");
    void weeklyReview.load(date);
  } else if (["password", "avatar", "push"].includes(target)) {
    navigateTo("settings");
    await account.click({ dataset: { accountAction: target === "push" ? "system-push" : target } });
  } else if (target === "credentials" || target === "timetable") {
    navigateTo("settings");
    app.querySelector(target === "credentials" ? '[data-import-action="credentials"]' : "[data-timetable-open]")?.click();
  } else if (target === "focus") await actions["open-focus"]();
  else if (target === "availability") actions["open-study-availability"]();
  else if (target === "guide") actions["guide-reset"]();
  else if (target === "quick") openTask(null, true);
  else if (target === "planning") studyPlanner.open();
  else if (target === "feedback") {
    ui.feedbackOpen = true;
    navigateTo("settings");
    app.querySelector(".settings-feedback")?.scrollIntoView({ block: "center" });
  } else if (target === "account") navigateTo("settings");
  else if (target === "duplicates") navigateTo("all");
  else if (["history", "settings", "mail", "public", "teaching", "near", "done", "trash", "review"].includes(target))
    navigateTo(target);
}
function settingsCompletionPrompt() {
  const prompt = completionMinutes.settingsState();
  if (!prompt.loaded && !prompt.busy && !prompt.error && session.user && !demo)
    void completionMinutes.loadPrefs().then(() => { if (ui.page === "settings") render(); }, () => { if (ui.page === "settings") render(); });
  return prompt;
}
function settingsPage() {
  return renderSettingsPage({
    heading: workspaceHeading, escapeHtml: esc, icon, mascot: mascotPeek, demo, user: session.user,
    profile: () => account.profile(), tools: () => host.accountTools?.render(account.isBusy()) || "",
    feedback: feedbackBox, feedbackOpen: ui.feedbackOpen, signingOut: account.isSigningOut(), accountBusy: account.isBusy(),
    teaching: imports.teachingConnected(), readingCredentials: imports.credentialsBusy(),
    completionPrompt: settingsCompletionPrompt(), butler: Boolean(butler),
  });
}
function requireAccount() {
  if (demo || session.user) return true;
  account.click({ dataset: { accountAction: "open" } });
  return false;
}
// On wide screens quick entry opens beside the sidebar's add button instead of over the page toolbar.
function anchorQuickEntry() {
  const add = document.querySelector(".sidebar .sidebar-add")?.getBoundingClientRect?.();
  const anchored = Boolean(add?.width) && window.innerWidth > 700;
  drawer.classList.toggle("is-anchored", anchored);
  if (!anchored) return;
  drawer.style.setProperty("--quick-left", `${Math.round(add.right + 14)}px`);
  drawer.style.setProperty("--quick-top", `${Math.round(add.top)}px`);
}
function openTask(id, editing = false, selectedDate = "", recovered = null, example = "") {
  hideSidebarTooltip();
  if (!requireAccount()) return;
  taskSteps.reset();
  drawerVisit++;
  lastFocus = document.activeElement;
  drawerId = id;
  drawerEditing = editing;
  drawerError = null;
  const quick = !id && editing;
  if (quick) {
    drawer.classList.add("is-quick-entry");
    anchorQuickEntry();
    drawer.innerHTML = renderQuickEntry({ icon });
    const timetableCourses = readStoredTimetable().value.flatMap(table => table.meetings.map(meeting => meeting.title));
    readQuickDraft = bindQuickEntry(drawer.querySelector("form"), {
      isDemo: demo, recovered: recovered?.intent, example,
      async submitNotice(body, signal) {
        await flushStore();
        const receipt = await api("/api/recognition/text-jobs", body, "POST", { signal });
        const job = receipt.jobs?.find(item => item.request_id === body.request_id);
        if (!job) throw new Error("服务器未确认这次录入，请重试");
        return { kind: "text", id: body.request_id, requestId: body.request_id, queued: job.state === "queued" };
      },
      async submitFiles(files, draft, signal) {
        const epoch = accountVersion();
        const valid = () => !signal.aborted && epoch === accountVersion();
        const { limits } = await api("/api/materials/limits", undefined, "GET", { signal });
        await flushStore();
        const job = await submitMaterialFiles(files, draft, { limits, signal, valid, text: draft.text });
        return { kind: "files", id: job.job_id, requestId: draft.id };
      },
      added(job) {
        quickAdds.track(job);
        if (session.user && !demo) {
          // Only the add that completes the step earns the tour.
          const before = guideStatus(readGuide(session.user.id)).task;
          writeGuide(session.user.id, { ...readGuide(session.user.id), taskTried: true });
          if (!before) queueTour("task");
        }
        if (recovered) {
          const epoch = accountVersion();
          dismissRecoveredDraft(recovered.id).then(() => {
            if (epoch === accountVersion()) render();
          }).catch(() => {
            if (epoch === accountVersion()) toast("已提交，旧录入仍保留在本机，可手动移除");
          });
        }
        closeDrawer();
        render();
      },
      today: todayKey(), getToday: todayKey, defaultDate: selectedDate,
      defaultCourse: !recovered && taskView() === "list" ? ui.course : "",
      courses: [...new Set([...courses(), ...timetableCourses])],
    });
  } else {
    drawer.classList.remove("is-quick-entry", "is-anchored");
    readQuickDraft = null;
    updateDrawer();
  }
  if (!drawer.open) drawer.showModal();
  if (quick) {
    const input = drawer.querySelector("#quick-text");
    input.focus();
    // Typing replaces the example; one click on 加入 keeps it.
    if (example && !recovered) input.select();
  }
}
const weeklyReview = createWeeklyReview({
  api, esc, today: () => beijingToday(), heading: workspaceHeading,
  rerender: () => { if (ui.page === "review") render(); },
  isVisible: () => ui.page === "review",
  onRecorded: (id, version) => completionMinutes.remember(id, version),
});
const completionMinutes = createCompletionMinutes({ api, esc, owner: () => session.user?.id, onRecorded: () => weeklyReview.invalidate() });
const studyPlanner = createStudyPlanner({
  api,
  apply: applyStudyPlan,
  lock: setStudyLock,
  onApplied(day, taskId, count) {
    if (drawer.open && drawerId === taskId && !drawerEditing) closeDrawer();
    toast(`已安排 ${count} 段学习时间`, null, day && { label: "查看安排", run() {
      ui.selectedDate = ui.anchor = day;
      ui.pane = "day";
      navigateTo("calendar");
      const row = document.querySelector(`.study-row[data-task-open="${CSS.escape(taskId)}"]`);
      row?.focus({ preventScroll: true });
      row?.scrollIntoView({ block: "center" });
    } });
  },
  esc,
  icon,
  flush: flushStore,
  guard: taskWriteGuard,
  tasks: () => state.tasks,
  refresh: async () => {
    state = await refreshStore();
    render();
    if (drawer.open && editableTask(drawerId)) { renderedDrawer = null; updateDrawer(); }
  },
});
const taskSteps = createStepsController({
  notify: (message) => toast(message),
  apply: async body => {
    if (!await applyStoredSteps(body)) return false;
    state = readProjectedStore();
    render();
    return true;
  },
  saveStep: async (...args) => {
    await saveStoredStep(...args);
    state = readProjectedStore();
  },
  api,
  esc,
  flush: flushStore,
  guard: taskWriteGuard,
  refresh: async () => {
    state = await refreshStore();
    render();
    if (drawer.open && !drawerEditing && editableTask(drawerId)) updateDrawer();
  },
  currentTask: () => editableTask(drawerId),
});
const duplicateSummary = createDuplicateSummary({
  api, guard: () => demo || loading ? null : taskWriteGuard(),
  onChange: () => { if (ui.page === "tasks") render(); },
});
const duplicateReview = createDuplicateReview({
  api,
  esc,
  flush: flushStore,
  commit: saveDuplicateDecision,
  refresh: async (nextId, accepted, stillHere) => {
    state = accepted ? readProjectedStore() : await refreshStore();
    render();
    if (!drawer.open || drawerEditing) return;
    if (stillHere() && nextId !== drawerId && editableTask(nextId)) openTask(nextId);
    else if (editableTask(drawerId)) updateDrawer();
    else closeDrawer();
  },
  openTask: id => { if (editableTask(id)) openTask(id); },
  currentTask: () => editableTask(drawerId),
  tasks: () => state.tasks,
});
function updateDrawer() {
  syncCourseIdentity();
  const task = editableTask(drawerId) || {
    title: "",
    due: "",
    dueTime: "",
    course: "",
    notes: "",
  };
  const identity = JSON.stringify([accountVersion(), drawerId, drawerEditing,
    task.recognitionHistory || []]);
  const reuse = renderedDrawer === identity;
  updateDOM(drawer, renderTaskDrawer({
    task,
    editing: drawerEditing,
    tasks: state.tasks,
    escapeHtml: esc,
    icon,
    deadlineLabel,
  }).replace('id="task-evidence"', `id="task-evidence"${reuse ? ' data-preserve-content' : ''}`), { reset: !reuse });
  renderedDrawer = identity;
  const steps = drawer.querySelector("#task-steps");
  if (steps && !demo) taskSteps.mount(steps);
  else if (steps) steps.hidden = true;
  const actionError = drawer.querySelector("#task-action-error");
  if (actionError) actionError.innerHTML = drawerError ? userErrorMarkup(drawerError.error, drawerError.action) : "";
  if (!reuse && !drawerEditing && task.id && !task.originalText && !task.quickRecognition?.text) {
    const evidence = drawer.querySelector("#task-evidence");
    if (demo)
      evidence.innerHTML = `<p>${esc(task.notes || "这项任务由手动添加。")}</p>`;
    else void loadTaskEvidence(task.id, evidence, api);
  }
  const duplicates = drawer.querySelector("#task-duplicates");
  if (duplicates && !demo) void duplicateReview.load(task.id, duplicates, taskWriteGuard());
  if (taskBusy(drawerId))
    drawer.querySelectorAll("button,input,textarea,select").forEach(el => {
      if (!["drawer-close", "drawer-cancel"].includes(el.dataset.action)) el.disabled = true;
    });
}
function closeDrawer() {
  taskSteps.reset();
  duplicateReview.cancel();
  if (readQuickDraft?.isImporting()) return;
  drawerVisit++;
  drawer.close();
  clearQuickEntry();
  renderedDrawer = null;
  drawerId = null;
  drawerEditing = false;
  drawerError = null;
  const fallback = document.querySelector('[data-action="task-new"]');
  if (lastFocus?.isConnected) lastFocus.focus({ preventScroll: true });
  else fallback?.focus({ preventScroll: true });
}
const taskDate = (task) => ({ due: task.due || "", dueTime: task.dueTime || "" });
async function saveTaskDeadline(id, next, expected) {
  const epoch = accountVersion();
  if (demo) {
    const task = state.tasks.find((item) => item.id === id);
    if (!task || task.due !== expected.due || (task.dueTime || "") !== expected.dueTime)
      throw new Error("任务日期已变化，请重新核对");
    Object.assign(task, next);
  } else {
    const saved = await setStoredTaskDeadline(id, next, expected);
    if (epoch !== accountVersion()) throw new Error("账号已切换");
    const current = state.tasks.find(task => task.id === id);
    const updated = saved.tasks.find(task => task.id === id);
    if (current && updated) {
      Object.assign(current, taskDate(updated));
      // A drag or undo can move a row across a date filter without replacing the task array.
      lastFilter = null;
    }
  }
}
async function dropTaskOnDate(id, date) {
  const task = draggableTask(id);
  if (!task || !canChangeTask(id) || !shiftDay(date, 0) || task.due === date) return;
  const epoch = accountVersion(), previous = taskDate(task), applied = { due: date, dueTime: previous.dueTime };
  const verb = shiftDay(previous.due, 0) ? "更改" : "设置";
  const dateLabel = isNotice(task) ? "关键日期" : "任务日期";
  const origin = { anchor: ui.anchor, selectedDate: ui.selectedDate, mode: ui.mode, pane: ui.pane };
  busyTasks.add(id);
  render();
  toast(`正在${verb}${dateLabel}…`);
  try {
    await saveTaskDeadline(id, applied, previous);
    if (epoch !== accountVersion()) return;
    if (ui.page === "tasks" && taskView() === "calendar" && ui.mode === origin.mode && ui.pane === origin.pane &&
        ui.anchor === origin.anchor && ui.selectedDate === origin.selectedDate) {
      ui.selectedDate = date;
      syncNavigation("replace");
    }
    toast(`${dateLabel}已${verb === "更改" ? "改为" : "设为"} ${date}${applied.dueTime ? ` ${applied.dueTime}` : ""}`, async () => {
      if (!canChangeTask(id)) throw new Error("正在保存或需要处理保存错误，请稍候再撤销");
      if (drawerEditing && drawer.open) throw new Error("请先关闭任务编辑再撤销");
      const current = state.tasks.find((item) => item.id === id);
      if (!current || current.due !== applied.due || (current.dueTime || "") !== applied.dueTime)
        throw new Error("任务日期已变化，无法撤销这次操作");
      busyTasks.add(id);
      render();
      try {
        await saveTaskDeadline(id, previous, applied);
      } finally {
        finishTask(id, epoch, true);
      }
    });
  } catch (error) {
    if (epoch === accountVersion()) toast(`未${verb}${dateLabel}：${error.message}，${session.conflict ? "请先重新读取任务" : "可重新拖动重试"}`);
  } finally {
    finishTask(id, epoch, true);
  }
}
// Clearing the review mark is a plain save of the unchanged task (team-store drops the flag).
async function keepTask(id) {
  if (!canChangeTask(id) || !requireAccount()) return;
  const task = editableTask(id);
  if (!task?.reviewPending) return;
  const epoch = accountVersion();
  busyTasks.add(id);
  const saving = demo ? Promise.resolve() : saveStoredTask(task, taskEditSnapshot(task));
  try {
    if (!await stageTaskSave(saving, id, epoch)) return;
    if (demo) delete task.reviewPending;
    else state = readProjectedStore();
    render();
    await saving;
    if (epoch === accountVersion()) toast("已保留，去掉待核对标记");
  } catch (error) {
    if (epoch === accountVersion() && session.sync !== "error") toastError(error, "tasks_save");
  } finally {
    finishTask(id, epoch);
  }
}
async function toggleTask(id) {
  if (!canChangeTask(id) || !requireAccount()) return;
  const task = editableTask(id);
  if (!task) return;
  drawerError = null;
  const previous = { status: task.status, completedAt: task.completedAt || "" };
  const next = { status: task.status === "done" ? "todo" : "done", completedAt: task.status === "done" ? "" : beijingToday() };
  await saveStatus(id, next, previous);
}
async function completeFocusTask(id) {
  const epoch = accountVersion();
  await flushStore();
  const update = await readTaskUpdates();
  if (epoch !== accountVersion()) throw new Error("账号已切换，请重新打开专注计时");
  const latest = update ? update.state || readProjectedStore() : await refreshStore();
  if (epoch !== accountVersion()) throw new Error("账号已切换，请重新打开专注计时");
  state = latest;
  const task = state.tasks.find(item => item.id === id && !isNotice(item));
  if (!task) throw new Error("关联任务已不可用，请重新读取");
  if (task.status === "done") {
    render();
    return;
  }
  if (!canChangeTask(id)) throw new Error("请先处理待保存的任务，再完成此任务");
  const expected = { status: task.status, completedAt: task.completedAt || "" };
  busyTasks.add(id);
  try {
    await setStoredTaskStatus(id, { status: "done", completedAt: beijingToday() }, expected);
    if (epoch !== accountVersion()) throw new Error("账号已切换，请重新打开专注计时");
  } finally {
    if (epoch === accountVersion()) state = readProjectedStore();
    finishTask(id, epoch, true);
  }
}
async function saveStatus(id, next, expected) {
  if (!canChangeTask(id)) throw new Error("请等待当前任务保存，或先处理保存错误");
  const epoch = accountVersion(), task = editableTask(id);
  if (!task || task.status !== expected.status || (task.completedAt || "") !== expected.completedAt)
    throw new Error("任务状态已变化，无法撤销这次操作");
  const notice = isNotice(task);
  busyTasks.add(id);
  const saving = demo ? Promise.resolve() : setStoredTaskStatus(id, next, expected);
  if (!await stageTaskSave(saving, id, epoch)) return;
  if (demo) Object.assign(task, next);
  else state = readProjectedStore();
  // Allow undo to queue against the projected status before the first receipt.
  finishTask(id, epoch, true);
  const offer = !demo && !notice && next.status === "done" ? completionMinutes.offer(task, saving) : null;
  if (!offer) completionMinutes.forget(id);
  // The global toast is inert while the task detail dialog is open.
  if (offer && drawer.open && drawerId === id && !drawerEditing) closeDrawer();
  toast(notice
    ? next.status === "done" ? "通知已标记为已阅读" : "通知已标记为未阅读"
    : next.status === "done" ? "任务已完成" : "任务已重新打开",
  () => saveStatus(id, expected, next), offer);
  try {
    await saving;
  } catch (error) {
    if (epoch !== accountVersion()) return;
    completionMinutes.forget(id);
    clearUndo();
    host.onWorkspaceChange();
    if (session.sync !== "error") toastError(error, "tasks_save");
  }
}
async function trashTask() {
  const id = drawerId;
  if (!id || !canChangeTask(id)) return;
  const task = state.tasks.find(task => task.id === id);
  if (!task) return;
  const epoch = accountVersion(), visit = drawerVisit;
  busyTasks.add(id);
  const saving = demo ? Promise.resolve() : trashStoredTasks([id]);
  if (!await stageTaskSave(saving, id, epoch)) return;
  if (demo) {
    state.tasks = state.tasks.filter(task => task.id !== id);
    state.trash.push(task);
  } else state = readProjectedStore();
  if (drawer.open && drawerVisit === visit) closeDrawer();
  render();
  try {
    await saving;
    if (epoch !== accountVersion()) return;
    // Deleting a still-flagged mail item may mean the sender or the whole type is noise (R41, R92).
    const origin = task.reviewPending && task.mailOrigin?.accountId ? task.mailOrigin : null;
    toast("已移入回收站", () => restoreTask(id), origin && (origin.senderAddress || origin.type) && {
      label: "以后少收到这类", run: () => openMailFollowUp(origin, epoch),
    });
  } catch (error) {
    if (epoch === accountVersion() && session.sync !== "error") {
      state.trash = state.trash.filter(item => item.id !== id);
      state.tasks.push(task);
      render();
      toastError(error, "tasks_delete");
    }
  } finally {
    finishTask(id, epoch);
  }
}
async function restoreTask(id) {
  if (!canChangeTask(id)) throw new Error("请等待当前任务保存，或先处理保存错误");
  const task = state.trash.find(task => task.id === id);
  if (!task) return;
  const epoch = accountVersion();
  busyTasks.add(id);
  const saving = demo ? Promise.resolve() : restoreStoredTasks([id]);
  if (!await stageTaskSave(saving, id, epoch)) return;
  if (demo) {
    state.trash = state.trash.filter(task => task.id !== id);
    const { recycleBin, ...restored } = task;
    state.tasks.push(restored);
  } else state = readProjectedStore();
  render();
  try {
    await saving;
    if (epoch === accountVersion()) toast("任务已恢复");
  } catch (error) {
    if (epoch === accountVersion()) {
      if (session.sync !== "error") {
        state.tasks = state.tasks.filter(item => item.id !== id);
        state.trash.push(task);
        render();
      }
      if (session.sync !== "error" || ui.scope === "trash") toastError(error, "tasks_restore");
    }
  } finally {
    finishTask(id, epoch);
  }
}
function demoBulk(action, tasks, options) {
  const ids = new Set(tasks.map(task => task.id));
  if (action === 'undo') {
    const undo = options.undo;
    for (const applied of undo.applied) {
      const current = [...state.tasks, ...state.trash].find(task => task.id === applied.id);
      if (JSON.stringify(current) !== JSON.stringify(applied)) throw new Error('部分内容已变化，请重新核对后操作');
    }
    const affected = new Set(undo.applied.map(task => task.id));
    return { tasks: [...state.tasks.filter(task => !affected.has(task.id)), ...undo.tasks],
      trash: [...state.trash.filter(task => !affected.has(task.id)), ...undo.trash] };
  }
  const before = { tasks: structuredClone(state.tasks.filter(task => ids.has(task.id))), trash: structuredClone(state.trash.filter(task => ids.has(task.id))) };
  const next = { tasks: structuredClone(state.tasks), trash: structuredClone(state.trash) };
  if (action === 'trash') {
    next.tasks = next.tasks.filter(task => !ids.has(task.id));
    next.trash.push(...structuredClone(tasks));
  } else if (action === 'restore') {
    next.trash = next.trash.filter(task => !ids.has(task.id));
    next.tasks.push(...structuredClone(tasks));
  } else {
    for (const task of next.tasks.filter(task => ids.has(task.id))) {
      if (action === 'deadline') {
        task.due = options.date;
        if (!options.date) task.dueTime = '';
      } else {
        if (action === 'complete' && task.status === 'done' || action === 'reopen' && task.status !== 'done') continue;
        task.status = action === 'complete' ? 'done' : 'todo';
        task.completedAt = action === 'complete' ? beijingToday() : '';
      }
    }
  }
  return { ...next, undo: { ...before, applied: structuredClone([...next.tasks, ...next.trash].filter(task => ids.has(task.id))) } };
}
async function runBulk(action, { trash = false, date, undo, undoTasks = [] } = {}) {
  if (bulkRunning || !requireAccount()) return;
  const tasks = action === 'undo' ? undoTasks : selectedBulkTasks(trash ? state.trash : filtered(), trash ? trashBulkSelection : bulkSelection);
  if (!tasks.length) return;
  const isBusy = taskLocks();
  if (tasks.some(task => !canChangeTask(task.id, isBusy))) return;
  const epoch = accountVersion(), ids = new Set(tasks.map(task => task.id));
  const dateForm = dialog.open ? dialog.querySelector('#bulk-deadline-form') : null;
  bulkRunning = true;
  bulkFailure = null;
  ids.forEach(id => busyTasks.add(id));
  if (dateForm) dateForm.querySelectorAll('input,button[type="submit"]').forEach(field => { field.disabled = true; });
  // Staging the batch repaints the affected rows, including undo previews.
  if (demo) render();
  else repaintBulkControls();
  toast(`正在保存 ${tasks.length} 项…`);
  try {
    const result = demo ? demoBulk(action, tasks, { date, undo }) : await bulkStoredTasks(action, tasks, { date, undo });
    if (epoch !== accountVersion()) return;
    state = demo ? { ...state, tasks: result.tasks, trash: result.trash } : readProjectedStore();
    clearBulkSelection();
    if (dateForm?.isConnected && dialog.open) closeDialog();
    if (drawer.open && ids.has(drawerId)) closeDrawer();
    const verb = ({ complete: '已完成 / 已阅读', reopen: '已重新打开 / 标记未阅读', deadline: date ? '已修改日期' : '已清除日期', trash: '已移入回收站', restore: '已恢复', undo: '已撤销本批操作' })[action];
    const restored = result.tasks.filter(task => ids.has(task.id));
    toast(`${verb}，共 ${tasks.length} 项`, result.undo ? () => runBulk('undo', { undo: result.undo, undoTasks: restored.length ? restored : tasks }) : undefined);
  } catch (error) {
    if (epoch !== accountVersion()) return;
    if (!demo) state = readProjectedStore();
    bulkFailure = { action, trash, date, undo, undoTasks, tasks, error,
      awaitingSave: !demo && tasks.some(task => pendingBulkTaskIds().has(task.id)) };
    const target = dateForm?.isConnected && dialog.open ? dateForm.querySelector('#bulk-deadline-error') : null;
    if (target) target.innerHTML = userErrorMarkup(error, 'tasks_save');
    clearUndo();
  } finally {
    if (epoch === accountVersion()) {
      bulkRunning = false;
      ids.forEach(id => busyTasks.delete(id));
      if (dateForm?.isConnected && dialog.open) dateForm.querySelectorAll('input,button[type="submit"]').forEach(field => { field.disabled = false; });
      render();
    }
  }
}
async function handleBulkAction(button) {
  const action = button.dataset.bulkAction, trash = button.dataset.bulkContext === 'trash';
  const selected = trash ? trashBulkSelection : bulkSelection;
  if (action === 'enter') {
    if (!requireAccount()) return;
    clearBulkSelection();
    if (trash) trashBulkMode = true;
    else bulkMode = true;
  } else if (bulkRunning) return;
  else if (action === 'exit') {
    selected.clear();
    bulkFailure = null;
    if (trash) trashBulkMode = false;
    else bulkMode = false;
  } else if (action === 'select-all') {
    const isBusy = taskLocks();
    const available = (trash ? state.trash : filtered()).filter(task => isBulkSelectable(task) && !isBusy(task.id));
    const all = available.length && available.every(task => selected.has(task.id));
    selected.clear();
    if (!all) available.forEach(task => selected.add(task.id));
    bulkFailure = null;
    for (const input of document.querySelectorAll(trash ? '[data-bulk-trash-select]' : '[data-bulk-select]')) {
      input.checked = selected.has(input.dataset.bulkSelect || input.dataset.bulkTrashSelect);
      input.closest('.task-row')?.classList.toggle('is-bulk-selected', input.checked);
    }
    repaintBulkControls();
    return;
  } else if (action === 'deadline') {
    const tasks = selectedBulkTasks(filtered(), selected);
    if (tasks.length) openDialog(renderBulkDeadlineForm(tasks.length, esc));
    return;
  } else if (action === 'retry') {
    if (bulkFailure) await runBulk(bulkFailure.action, bulkFailure);
    return;
  } else {
    await runBulk(action, { trash });
    return;
  }
  render();
}
function showMobileDay(focusDate = false) {
  if (!matchMedia("(max-width: 700px)").matches) return;
  const panel = document.querySelector(".day-panel");
  if (focusDate) panel?.querySelector('[data-agenda-day][aria-pressed="true"]')?.focus({ preventScroll: true });
  panel?.scrollIntoView({
    behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
    block: "start",
  });
}
function selectAgendaDay(date, focusDay = false) {
  if (!shiftDay(date, 0)) return;
  ui.selectedDate = date;
  ui.anchor = date;
  ui.pane = "day";
  syncNavigation();
  renderResults();
  if (focusDay) document.querySelector(`[data-agenda-day="${date}"]`)?.focus({ preventScroll: true });
}
function showAgendaMonth() {
  ui.mode = "month";
  ui.anchor = ui.selectedDate;
  remember();
  syncNavigation();
  renderResults();
  document.querySelector('#calendar-grid .calendar-date-button[aria-pressed="true"]')?.focus({ preventScroll: true });
  document.querySelector(".calendar-tools")?.scrollIntoView({ block: "start" });
}
function calendarStep(direction) {
  const d = new Date(ui.anchor + "T12:00:00");
  if (ui.mode === "week") {
    ui.anchor = shiftDay(ui.anchor, direction * 7);
    ui.selectedDate = shiftDay(ui.selectedDate, direction * 7);
  } else {
    d.setDate(1);
    d.setMonth(d.getMonth() + direction);
    ui.anchor = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-01`;
    ui.selectedDate = ui.anchor;
  }
  ui.pane = "day";
  syncNavigation();
  renderResults();
}
const actions = {
  "error-dismiss": clearUndo,
  "sidebar-toggle": () => {
    if (mobileLayout()) return;
    ui.sidebarCollapsed = !ui.sidebarCollapsed;
    remember();
    updateSidebarState();
    document.querySelector("#sidebar-toggle").focus({ preventScroll: true });
  },
  "drawer-close": closeDrawer,
  "open-change-target": () => {
    const id = drawer.querySelector('[name="change-target"]')?.value;
    if (id && editableTask(id) && canChangeTask(id)) openTask(id, true);
  },
  "drawer-edit": () => {
    if (!canChangeTask(drawerId)) return;
    taskSteps.reset();
    drawerEditing = true;
    updateDrawer();
    drawer.querySelector('[name="title"]').focus();
  },
  "drawer-cancel": () => {
    if (drawerId) {
      drawerEditing = false;
      updateDrawer();
    } else closeDrawer();
  },
  "drawer-trash": trashTask,
  "planner-open": () => { if (requireAccount()) studyPlanner.open(); },
  "filter-toggle": () => {
    ui.filterOpen = !ui.filterOpen;
    render();
  },
  "filter-reset": () => {
    recentTaskId = "";
    clearBulkSelection();
    ui.query = "";
    ui.course = "";
    ui.source = "";
    ui.kind = "";
    ui.dateFrom = "";
    ui.dateTo = "";
    render();
  },
  "calendar-prev": () => calendarStep(-1),
  "calendar-next": () => calendarStep(1),
  "agenda-prev-week": () => selectAgendaDay(shiftDay(ui.selectedDate, -7)),
  "agenda-next-week": () => selectAgendaDay(shiftDay(ui.selectedDate, 7)),
  "agenda-month": showAgendaMonth,
  "calendar-today": () => {
    ui.anchor = todayKey();
    ui.selectedDate = ui.anchor;
    ui.pane = "day";
    syncNavigation();
    renderResults();
  },
  "butler-settings": () => butler?.open("butler"),
  "dialog-close": closeDialog,
  "open-focus": () => {
    if (loading || session.changing || !requireAccount()) return;
    openDialog(`<header class="dialog-header"><h2 id="dialog-heading">专注计时</h2><button type="button" class="icon-button" data-action="dialog-close" aria-label="关闭专注计时">${icon("close")}</button></header><div id="focus-timer"></div>`);
    return mountFocusTimer(dialog.querySelector("#focus-timer"), esc, completeFocusTask, () => {
      const launcher = document.querySelector("#focus-launcher");
      if (launcher) paintLauncher(launcher);
    }, (name, record) => {
      if (name === "feedback") completionMinutes.acceptFeedback(record);
      if (name === "feedback" || !record.value.running) weeklyReview.invalidate();
    });
  },
  "notices-toggle": () => {
    ui.noticesOpen = !ui.noticesOpen;
    renderResults();
  },
  "guide-toggle": () => {
    ui.guideOpen = !ui.guideOpen;
    render();
  },
  "guide-close": () => {
    if (!session.user) return;
    cancelTours();
    writeGuide(session.user.id, { ...readGuide(session.user.id), dismissed: true });
    render();
  },
  "guide-reset": () => {
    if (!session.user) return;
    writeGuide(session.user.id, { ...readGuide(session.user.id), dismissed: false });
    guideReminderRead = guideReminder = null;
    ui.guideOpen = true;
    if (isFirstRun()) ui.view = "list";
    navigatePage("tasks", "all");
  },
  "guide-task": () => {
    if (!requireAccount()) return;
    if (ui.page !== "tasks") navigatePage("tasks");
    openTask(null, true, "", null, GUIDE_TASK_EXAMPLE);
  },
  "guide-mail": async () => {
    if (!requireAccount()) return;
    navigateTo("mail");
    await imports.connectMail();
  },
  "guide-teaching": async () => {
    if (!requireAccount()) return;
    navigateTo("teaching");
    await imports.connectTeaching();
  },
  "sync-alert-dismiss": () => syncHealth.dismiss(),
  "completion-ask-toggle": () => {
    if (!session.user || session.changing) return;
    const { enabled } = completionMinutes.settingsState();
    return completionMinutes.setAsk(!enabled, () => { if (ui.page === "settings") render(); });
  },
  "mail-alert-dismiss": () => {
    const keys = document.querySelector("[data-mail-alert-keys]")?.dataset.mailAlertKeys.split(" ").filter(Boolean) || [];
    try { localStorage.setItem(MAIL_ALERT_KEY, JSON.stringify([...new Set([...mailAlertDismissed(), ...keys])].slice(-50))); } catch {}
    render();
  },
  "open-study-availability": () => {
    if (!session.user || session.changing) return;
    openDialog(`<header class="dialog-header"><h2>学习时间</h2><button type="button" class="icon-button" data-action="dialog-close" aria-label="关闭学习时间">${icon("close")}</button></header>${studyAvailabilityForm()}`);
    return mountStudyAvailability(dialog.querySelector("[data-study-availability]"));
  },
  "retry-save": async () => {
    const epoch = accountVersion(), receipt = bulkSaveReceipt;
    try {
      await retrySave();
      await refresh();
      if (epoch === accountVersion() && receipt === bulkSaveReceipt) toast("已保存");
    } catch (e) {
      toastError(e);
    }
  },
  reconnect: () => actions.reload(false),
  reload: async (discard = true) => {
    loading = true;
    loadError = "";
    render();
    try {
      state = await (discard ? reloadStore() : reconnectStore());
    } catch (e) {
      loadError = e;
    } finally {
      loading = false;
      render();
    }
  },
};
document.addEventListener("pointerover", (event) => {
  const button = event.target.closest?.("#sidebar [data-sidebar-label]");
  if (!button || button.contains(event.relatedTarget)) return;
  hideSidebarTooltip();
  if (!hasSidebarTooltip(button)) return;
  if (button.matches(":focus-visible")) showSidebarTooltip(button);
  else sidebarTooltipTimer = setTimeout(() => showSidebarTooltip(button), 500);
});
document.addEventListener("pointerout", (event) => {
  const button = event.target.closest?.("#sidebar [data-sidebar-label]");
  if (button && !button.contains(event.relatedTarget)) hideSidebarTooltip();
});
document.addEventListener("focusin", (event) => {
  const button = event.target.closest?.("#sidebar [data-sidebar-label]");
  if (button?.matches(":focus-visible") && hasSidebarTooltip(button)) {
    hideSidebarTooltip();
    showSidebarTooltip(button);
  }
});
document.addEventListener("focusout", hideSidebarTooltip);
document.addEventListener("pointerdown", () => {
  hideSidebarTooltip();
  imports.cancelRecoveryNavigation();
});
let agendaTouch;
document.addEventListener("touchstart", event => {
  const touch = event.touches[0];
  agendaTouch = event.touches.length === 1 && event.target.closest?.(".agenda-week-days")
    ? { x: touch.clientX, y: touch.clientY, date: ui.selectedDate } : null;
}, { passive: true });
document.addEventListener("touchcancel", () => { agendaTouch = null; });
document.addEventListener("touchend", event => {
  const start = agendaTouch;
  agendaTouch = null;
  if (!start || event.touches.length || start.date !== ui.selectedDate) return;
  const touch = event.changedTouches[0], dx = touch.clientX - start.x, dy = touch.clientY - start.y;
  if (Math.abs(dx) < 40 || Math.abs(dx) < Math.abs(dy) * 2) return;
  event.preventDefault(); // Do not activate the button under the end of a swipe.
  selectAgendaDay(shiftDay(start.date, dx < 0 ? 1 : -1), true);
}, { passive: false });
window.addEventListener("wheel", () => imports.cancelRecoveryNavigation(), { passive: true });
window.addEventListener("scroll", hideSidebarTooltip, true);
window.addEventListener("resize", hideSidebarTooltip);
document.addEventListener("click", async (e) => {
  imports.cancelRecoveryNavigation();
  const button = e.target.closest("button");
  if (ui.filterOpen && !e.target.closest(".filter-disclosure")) {
    ui.filterOpen = false;
    render();
  }
  if (!button) return;
  if (button.dataset.quickJob) return quickAdds.action(button);
  if (button.dataset.errorFeedback) {
    await submitErrorFeedback(button, {
      send: body => api("/api/error-reports", body, "POST", { timeoutMs: 10000 }),
      frontendRevision: import.meta.env?.VITE_BUILD_REVISION,
      backendRevision,
    });
    return;
  }
  hideSidebarTooltip();
  try {
    if (button.dataset.recoverDraft) {
      const draft = session.recoveredDrafts.find(item => item.id === button.dataset.recoverDraft);
      if (draft) openTask(null, true, "", draft);
      return;
    }
    if (button.dataset.dismissDraft) {
      await dismissRecoveredDraft(button.dataset.dismissDraft);
      render();
      return;
    }
    if (button.dataset.bulkAction) {
      await handleBulkAction(button);
      return;
    } else if (button.dataset.action === "guide-tour") {
      startTour(button.dataset.tour);
      return;
    } else if (button.dataset.action === "task-new") {
      if (!requireAccount()) return;
      if (ui.page !== "tasks") navigatePage("tasks");
      const selected = button.dataset.quickDate || (taskView() === "calendar" && ui.pane === "day" ? ui.selectedDate : "");
      openTask(null, true, selected);
      return;
    }
    if (button.dataset.historyTarget) {
      await openImportResult(button.dataset.historyFocus, button.dataset.historyTarget);
      return;
    }
    if (button.dataset.nav) {
      navigateTo(button.dataset.nav);
      return;
    }
    if (button.dataset.action && actions[button.dataset.action]) {
      await actions[button.dataset.action]();
      return;
    }
    if (ui.page === "review" && weeklyReview.click(button)) return;
    if (button.dataset.studyLock) {
      await studyPlanner.toggleLock(button.dataset.studyLock, button.dataset.studyBlock);
      return;
    }
    if ("plannerTask" in button.dataset) {
      const task = editableTask(drawerId);
      if (task) studyPlanner.open(task);
      return;
    }
    if (Object.keys(button.dataset).some(key => key.startsWith("steps"))) {
      await taskSteps.handle(button);
      return;
    }
    if (Object.keys(button.dataset).some(key => key.startsWith("dup"))) {
      await duplicateReview.handle(button, drawer.querySelector("#task-duplicates"));
      return;
    }
    if (button.dataset.taskEvidence) {
      updateDrawer();
      return;
    }
    if (button.dataset.taskOpen) {
      openTask(button.dataset.taskOpen);
      return;
    }
    if (button.dataset.taskKeep) {
      await keepTask(button.dataset.taskKeep);
      return;
    }
    if (button.dataset.taskComplete) {
      const id = button.dataset.taskComplete, row = button.closest?.(".task-row");
      if (row && !row.matches(".is-completed, .is-read") && !taskBusy(id) && !loading && (demo || session.user)) {
        rowGlide = snapshotRows();
        playCompletion(row, icon("check"));
      }
      await toggleTask(id);
      rowGlide = null;
      return;
    }
    if (button.dataset.restoreTask) {
      await restoreTask(button.dataset.restoreTask);
      return;
    }
    if (button.dataset.taskView) {
      clearBulkSelection(true);
      ui.view = button.dataset.taskView === "calendar" ? "calendar" : "list";
      remember();
      syncNavigation();
      render();
      return;
    }
    if (button.dataset.calendarMode) {
      ui.mode = button.dataset.calendarMode;
      if (ui.mode === "week") ui.anchor = ui.selectedDate;
      remember();
      syncNavigation();
      renderResults();
      return;
    }
    if (button.dataset.agendaDay) {
      selectAgendaDay(button.dataset.agendaDay);
      return;
    }
    if (button.dataset.calendarDay) {
      ui.selectedDate = button.dataset.calendarDay;
      ui.pane = "day";
      syncNavigation();
      renderResults();
      showMobileDay(true);
      return;
    }
    if (button.dataset.calendarPane) {
      ui.pane = button.dataset.calendarPane;
      syncNavigation();
      renderResults();
      showMobileDay();
      return;
    }
    if (button.dataset.accountAction) {
      await account.click(button);
      return;
    }
    await imports.click(button);
  } catch (error) {
    toastError(error, button.dataset.restoreTask ? "tasks_restore" : "general");
  }
});
document.addEventListener("input", (e) => {
  if (ui.page === "review") weeklyReview.input(e.target);
  imports.cancelRecoveryNavigation();
  if (e.target.id === "task-search") {
    recentTaskId = "";
    clearBulkSelection();
    ui.query = e.target.value;
    renderResults();
    return;
  }
  if (account.input?.(e)) return;
  imports.input?.(e);
});
document.addEventListener("change", (e) => {
  imports.cancelRecoveryNavigation();
  const selectedId = e.target.dataset.bulkSelect || e.target.dataset.bulkTrashSelect;
  if (selectedId) {
    if (bulkRunning || taskBusy(selectedId)) return;
    const selected = e.target.dataset.bulkTrashSelect ? trashBulkSelection : bulkSelection;
    if (e.target.checked) selected.add(selectedId);
    else selected.delete(selectedId);
    bulkFailure = null;
    e.target.closest?.('.task-row')?.classList.toggle('is-bulk-selected', e.target.checked);
    repaintBulkControls();
    return;
  }
  if (account.change?.(e)) return;
  if (e.target.dataset.noticeRead) {
    void toggleTask(e.target.dataset.noticeRead);
    return;
  }
  if (imports.input?.(e)) return;
  const id = e.target.id,
    value = e.target.value;
  if (["course-filter", "kind-filter", "source-filter", "date-from", "date-to"].includes(id)) recentTaskId = "";
  if (id === "course-filter") ui.course = value;
  else if (id === "kind-filter") ui.kind = ["task", "notice"].includes(value) ? value : "";
  else if (id === "source-filter") ui.source = value;
  else if (id === "date-from") ui.dateFrom = value;
  else if (id === "date-to") ui.dateTo = value;
  else if (id === "calendar-jump") {
    if (value) {
      ui.anchor = value;
      ui.selectedDate = value;
      ui.pane = "day";
      syncNavigation();
    }
  } else return;
  clearBulkSelection();
  render();
});
document.addEventListener("toggle", (event) => {
  if (event.target?.classList?.contains("settings-feedback")) ui.feedbackOpen = event.target.open;
  void imports.toggle(event);
}, true);
document.addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  if (form.dataset.reviewMinutesForm) {
    await weeklyReview.submit(form);
    return;
  }
  if (form.id === 'bulk-deadline-form') {
    const date = String(new FormData(form).get('date') || '');
    if (date && !shiftDay(date, 0)) {
      form.querySelector('#bulk-deadline-error').textContent = '请选择有效日期';
      return;
    }
    await runBulk('deadline', { date });
    return;
  }
  const quick = form.id === "quick-task-form";
  if ((quick && demo) || form.id === "task-edit-form") {
    if (!canChangeTask(form.dataset.id || form.dataset.savingId)) return;
    if (quick && (!readQuickDraft || !drawer.open)) return;
    const values = quick ? readQuickDraft() : Object.fromEntries(new FormData(form)),
      error = form.querySelector("#task-edit-error");
    if (!values.title.trim()) {
      error.textContent = "请输入任务名称";
      return;
    }
    if (values.title.trim().length > 200 || values.course.trim().length > 100) {
      error.textContent = "任务名称最多 200 个字符，课程最多 100 个字符";
      return;
    }
    if (values.dueTime && !values.due) {
      error.textContent = "请先填写截止日期";
      return;
    }
    if (values.estimatedMinutesInput && !/^\d+$/.test(values.estimatedMinutesInput.trim()) ||
        values.estimatedMinutesInput && !(Number(values.estimatedMinutesInput) >= 1 && Number(values.estimatedMinutesInput) <= 100000)) {
      error.textContent = "预计用时请填写 1 到 100000 之间的整数分钟";
      return;
    }
    const existing = editableTask(form.dataset.id);
    // Send the estimate only when it was actually changed, so an untouched field never overwrites another window.
    if (existing && String(values.estimatedMinutesInput ?? "").trim() === String(Number.isInteger(existing.estimatedMinutes) ? existing.estimatedMinutes : ""))
      delete values.estimatedMinutesInput;
    if (form.dataset.id) {
      try {
        assertCurrentTaskEdit(existing, form.dataset.taskEditSnapshot);
      } catch (cause) {
        error.textContent = cause.message;
        return;
      }
    }
    const epoch = accountVersion();
    const draftId = form.dataset.id || form.dataset.savingId || newId();
    const task = {
      ...(existing || { id: draftId, status: "todo", source: "手动添加" }),
      ...values, title: values.title.trim(), course: values.course.trim(),
    };
    const expected = existing ? form.dataset.taskEditSnapshot : undefined;
    form.dataset.savingId = draftId;
    busyTasks.add(draftId);
    const bulkReceipt = bulkSaveReceipt;
    if (demo && quick) task.originalText = form.querySelector("#quick-text").value.trim();
    const saving = demo ? Promise.resolve() : saveStoredTask(task, expected);
    if (!await stageTaskSave(saving, draftId, epoch, form)) return;
    if (demo) {
      if (existing) Object.assign(existing, task);
      else state.tasks.push(task);
    } else state = readProjectedStore();
    const ownsDrawer = form.isConnected && drawer.open;
    if (ownsDrawer) {
      closeDrawer();
      if (quick) {
        recentTaskId = draftId;
        if (taskView() === "calendar") {
          if (task.due) ui.anchor = ui.selectedDate = task.due;
          ui.pane = task.due ? "day" : "undated";
          syncNavigation();
        }
      }
    }
    render();
    if (ownsDrawer && quick) {
      const target = document.querySelector(`.task-row[data-task-id="${CSS.escape(draftId)}"] .task-open`);
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: "nearest", inline: "nearest" });
    } else if (ownsDrawer) restoreFocus({ key: "taskOpen", value: draftId });
    try {
      await saving;
      // A preceding batch can finish while this edit waits in the same queue.
      // Its whole-batch undo must survive this unrelated save confirmation.
      if (epoch === accountVersion() && bulkReceipt === bulkSaveReceipt)
        toast(isNotice(task) ? "通知已保存" : "任务已保存");
    } catch (error) {
      if (epoch === accountVersion() && session.sync !== "error") toastError(error, "tasks_save");
    } finally {
      finishTask(draftId, epoch);
    }
    return;
  }
  try {
    if (await account.submit(form)) return;
    await imports.submit(form);
  } catch (error) {
    toastError(error);
  }
});
document.addEventListener("keydown", (e) => {
  imports.cancelRecoveryNavigation();
  if (e.target.dataset?.agendaDay && !e.altKey && !e.ctrlKey && !e.metaKey &&
      (e.key === "ArrowLeft" || e.key === "ArrowRight")) {
    e.preventDefault();
    selectAgendaDay(shiftDay(e.target.dataset.agendaDay, e.key === "ArrowRight" ? 1 : -1), true);
    return;
  }
  if (e.key === "Escape") hideSidebarTooltip();
  const modalOpen = dialog.open || drawer.open;
  if (e.key === "Escape" && ui.filterOpen && !modalOpen) {
    ui.filterOpen = false;
    render();
    document.querySelector('[data-action="filter-toggle"]')?.focus({ preventScroll: true });
    return;
  }
  if (
    (e.metaKey || e.ctrlKey) &&
    e.key === "b" &&
    !modalOpen &&
    !["INPUT", "TEXTAREA"].includes(e.target.tagName)
  ) {
    e.preventDefault();
    actions["sidebar-toggle"]();
  }
});
for (const modal of [dialog, drawer]) {
  let pointerStartedOnBackdrop = false;
  const isBackdrop = (e) => {
    if (e.target !== modal) return false;
    const rect = modal.getBoundingClientRect();
    return (
      e.clientX < rect.left ||
      e.clientX > rect.right ||
      e.clientY < rect.top ||
      e.clientY > rect.bottom
    );
  };
  const resetBackdropPointer = () => {
    pointerStartedOnBackdrop = false;
  };
  // Dragging from inside to outside can also target the modal with a click.
  modal.addEventListener("pointerdown", (e) => {
    pointerStartedOnBackdrop = e.isPrimary && e.button === 0 && isBackdrop(e);
  });
  modal.addEventListener("pointercancel", resetBackdropPointer);
  modal.addEventListener("close", resetBackdropPointer);
  modal.addEventListener("click", (e) => {
    const dismiss = pointerStartedOnBackdrop && isBackdrop(e);
    resetBackdropPointer();
    if (dismiss) modal === drawer ? closeDrawer() : closeDialog();
  });
}
drawer.addEventListener("change", e => {
  if (e.target.matches?.("[data-step-toggle]")) void taskSteps.handle(e.target);
});
drawer.addEventListener("cancel", (e) => {
  e.preventDefault();
  closeDrawer();
});
window.addEventListener("niuma:account-reset", () => {
  butler?.sync(null, accountVersion());
  weeklyReview.reset();
  completionMinutes.reset();
  studyPlanner.reset();
  taskSteps.forget();
  duplicateReview.cancel();
  duplicateSummary.reset();
  cancelTours();
  guideSeen = { owner: "", status: {} };
  clearTimeout(launcherTick);
  trackedRound = promptedRound = 0;
  clearBulkSelection(true);
  bulkRunning = false;
  resetErrorFeedback();
  clearQuickEntry();
  recentTaskId = "";
  const authForm = dialog.querySelector("[data-account-form]");
  if (
    !(
      session.changing &&
      ["login", "register"].includes(authForm?.dataset.accountForm)
    )
  ) {
    dialog.close();
    dialog.replaceChildren();
  }
  clearUndo();
  state = readStore();
  busyTasks.clear();
  syncHealth.reset();
  teachingSummary = null;
  teachingStateRequested = mailStateRequested = "";
  guideReminderRead = guideReminder = null;
  ui.guideOpen = ui.feedbackOpen = false;
  timetable.reset();
  drawer.close();
  drawerId = null;
  ui.query = "";
  ui.course = "";
  ui.source = "";
  ui.kind = "";
  ui.dateFrom = "";
  ui.dateTo = "";
  render();
});
window.addEventListener("popstate", () => {
  cancelTours();
  recentTaskId = "";
  clearBulkSelection(true);
  Object.assign(ui, readNavigation(new URLSearchParams(location.search), { today: todayKey(), preferences }));
  imports.cancelRecoveryNavigation();
  imports.dismissRecoveryHighlight();
  closeDialog();
  closeDrawer();
  syncNavigation("replace");
  render();
  if (ui.page === "import") void imports.load();
});
// Any completed sign-in (including ones started outside the account dialog) shows the new account.
window.addEventListener("niuma:workspace-preferences", ({ detail }) => completionMinutes.seed(detail));
window.addEventListener("niuma:session-ready", () => {
  if (demo || loading || !session.user) return;
  state = readProjectedStore();
  render();
  announceMailAdditions();
});
window.addEventListener("niuma:sync", () => {
  const label = document.querySelector("#save-status");
  if (label) label.textContent = saveLabel();
  const alert = document.querySelector("#sync-alert");
  if (alert) updateDOM(alert, syncAlert());
  syncTaskControls();
  repaintBulkControls();
  if (session.sync === "saved" && !loading && ui.page === "tasks" && taskView() === "calendar") renderResults();
});
window.addEventListener('niuma:bulk-saved', event => {
  if (demo || !event.detail?.state) return;
  bulkSaveReceipt++;
  state = event.detail.state;
  // A retry can complete after the initiating promise already rejected. Clear
  // that batch's stale error only once its persisted locks have been released.
  if (!bulkRunning) {
    const failure = bulkFailure;
    const finishedFailure = failure?.awaitingSave && failure.tasks.every(task => !pendingBulkTaskIds().has(task.id));
    const affectedIds = event.detail.affectedIds || (finishedFailure ? failure.tasks.map(task => task.id) : []);
    const recovered = recoveredBulkTasks(state, affectedIds, failure?.tasks || []);
    if (finishedFailure) clearBulkSelection();
    if (finishedFailure || event.detail.undo && recovered.length)
      toast('本批操作已保存', event.detail.undo && recovered.length ? () => runBulk('undo', { undo: event.detail.undo, undoTasks: recovered }) : undefined);
  }
  if (!bulkRunning) render();
  if (drawer.open && !drawerEditing && editableTask(drawerId)) updateDrawer();
});
matchMedia("(max-width: 700px)").addEventListener("change", () => {
  hideSidebarTooltip();
  coach.retarget();
});
document.addEventListener("visibilitychange", () => {
  syncToday();
});
window.addEventListener("niuma:task-commit", () => weeklyReview.invalidate());
window.addEventListener("niuma:task-revision", () => { watchVisibleTasks("revision"); weeklyReview.invalidate(); });
window.addEventListener("focus", syncToday);
window.addEventListener("pageshow", syncToday);
syncNavigation("replace");
render();
syncToday();
async function openReminder() {
  const url = new URL(location.href);
  const id = url.searchParams.get('reminder');
  if (!id || demo) return;
  if (!session.user) {
    if (!loadError) await account.click({ dataset: { accountAction: 'open' } });
    return;
  }
  const clearLink = () => {
    const current = new URL(location.href);
    current.searchParams.delete('reminder');
    history.replaceState(null, '', current);
  };
  const epoch = accountVersion();
  try {
    const { taskId } = await api('/api/push/open', { id });
    if (epoch !== accountVersion()) return;
    clearLink();
    if (taskId) host.openTask(taskId);
    else await account.click({ dataset: { accountAction: 'system-push' } });
  } catch (error) {
    if (epoch !== accountVersion()) return;
    if (error.status === 404) {
      clearLink();
      toast('这条提醒已失效，请在当前账号中查看任务。');
    } else {
      toast('暂时无法打开提醒，请检查连接后刷新页面。');
    }
  }
}
function announceMailAdditions() {
  if (demo || !session.user) return;
  const key = "niuma.mail.seen:" + session.user.id;
  let since = null;
  try { since = localStorage.getItem(key); localStorage.setItem(key, new Date().toISOString()); } catch { return; }
  const added = mailAdditions(state.tasks, since);
  if (added?.count) toast(`邮件新增了 ${added.count} 项${added.flagged ? `，其中 ${added.flagged} 项待核对` : ""}`);
}
async function initialize() {
  if (!demo) {
    try {
      state = await initSession();
    } catch (e) {
      loadError = e;
    } finally {
      loading = false;
      render();
      void openReminder();
      if (!loadError) announceMailAdditions();
      if (ui.page === "import") void imports.load();
    }
  }
}
void initialize();
// Another tab switched or signed out the shared account: start over with whoever is signed in now.
window.addEventListener("niuma:session-changed", () => {
  if (demo) return;
  loading = true;
  loadError = "";
  render();
  void initialize();
});
// Coming back to the tab is a cheap moment to notice a switch made elsewhere.
window.addEventListener("focus", () => { if (!demo && session.user) void revalidateSession(); });
api("/api/version")
  .then(async (version) => {
    backendRevision = version.revision;
    if (version.butler && !demo) {
      void import("./butler.js").then(({ createButler }) => {
        butler = createButler({ api, esc, flushStore, refresh: refreshButler, navigate: navigateButler, onClose: scheduleTour });
        butler.sync(!loading && !session.changing ? session.user?.id : null, accountVersion());
        if (ui.page === "settings" && !loading) render();
      }).catch(() => toast("管家加载失败，请刷新后重试"));
    }
    environment = describeEnvironment(
      version,
      import.meta.env?.VITE_BUILD_REVISION,
      import.meta.env?.VITE_SOURCE_DIRTY,
    );
    const el = document.querySelector(".account-entry");
    if (el) el.title = environment.detail;
    if (!demo && ["development", "test"].includes(version.environment) && version.accountTools === "/api/environment-tools.js") {
      const module = await import(/* @vite-ignore */ version.accountTools);
      host.accountTools = module.createAccountTools({ ...host, api, session, accountVersion, flushStore,
        reload: () => location.reload() });
    }
  })
  .catch(() => {});
