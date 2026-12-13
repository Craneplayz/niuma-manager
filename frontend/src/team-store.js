// Maps the task UI to the account workspace API.
import { beijingToday, shiftDay, assertCurrentTaskEdit, dueParts } from "./task-model.js";
import { appendOperation, readOperations, removeOperations, archiveQuickDrafts, readQuickDrafts, removeQuickDraft, clearJournal } from './task-journal.js';
export const session = {
  user: null,
  recoveredDrafts: [],
  sync: "saved",
  error: "",
  failure: null,
  conflict: false,
  changing: false,
};
const empty = () => ({ tasks: [], trash: [] });
let canonicalTasks = [],
  taskVersion = 0,
  queue = Promise.resolve(),
  latest = null,
  failed = false,
  pendingChanges = [];
let canonicalCandidates = new Map(), batchUndoPreviews = new WeakMap();
let canonicalTimetable = { value: [], version: 0 };
export const readStoredTimetable = () => clone(canonicalTimetable);
export function acceptStoredTimetable(value) {
  if (value.version >= canonicalTimetable.version) canonicalTimetable = clone(value);
}
const clone = (value) => structuredClone(value);
let accountEpoch = 0, editRevision = 0, retrying = null;
let staging = Promise.resolve(), journalLoaded = null, order = 0, taskGeneration = 0;
let taskWriteDelta = false, taskUpdates = false, refreshing = null;
// The focus round from the last workspace read, so the launcher can show a running timer.
let workspaceFocus = null, snapshotWrites = 0;
export const storedFocus = userId => userId != null && workspaceFocus?.owner === userId ? workspaceFocus.record : null;
export const supportsTaskUpdates = () => taskUpdates;
// Other tabs only get a revision hint. The receiving tab still validates the
// authenticated snapshot, generation and pending edits before updating its UI.
let taskChannel;
try {
  if (globalThis.window?.BroadcastChannel) {
    taskChannel = new window.BroadcastChannel("niuma.task-revisions.v1");
    taskChannel.onmessage = ({ data }) => {
      if (session.user && data?.owner === session.user.id &&
          (data.generation > taskGeneration || data.generation === taskGeneration && data.version > taskVersion))
        window.dispatchEvent(new CustomEvent("niuma:task-revision"));
    };
  }
} catch { /* Polling remains available if browser storage is restricted. */ }
function announceTaskRevision() {
  if (!session.user) return;
  window.dispatchEvent(new CustomEvent("niuma:task-commit"));
  if (!taskChannel) return;
  try { taskChannel.postMessage({ owner: session.user.id, generation: taskGeneration, version: taskVersion }); }
  catch { /* An unavailable peer channel must not turn a durable save into a failure. */ }
}
const requests = new Set();
export const accountVersion = () => accountEpoch;
// Public HTTP origins cannot use WebCrypto; keep their writes in memory until receipt.
// Secure origins must still fail closed when encrypted storage is unavailable.
export const taskWritesAreOnlineOnly = () => globalThis.isSecureContext === false;
async function forgetPersistedChanges(changes) {
  const durable = changes.filter(change => change.durable);
  if (durable.length) await removeOperations(durable[0].operation.owner, durable.map(change => change.operation.id));
}
function resetAccount() {
  accountEpoch++;
  editRevision++;
  for (const controller of requests) controller.abort();
  requests.clear();
  session.user = null;
  session.recoveredDrafts = [];
  canonicalTasks = [];
  canonicalCandidates = new Map();
  batchUndoPreviews = new WeakMap();
  canonicalTimetable = { value: [], version: 0 };
  taskVersion = 0;
  taskGeneration = 0;
  taskWriteDelta = false;
  taskUpdates = false;
  workspaceFocus = null;
  snapshotWrites = 0;
  refreshing = null;
  latest = null;
  failed = false;
  pendingChanges = [];
  journalLoaded = null;
  retrying = null;
  session.conflict = false;
  window.dispatchEvent(new CustomEvent("niuma:account-reset"));
}
// Checks who the shared login cookie belongs to now, without waiting for the save queue.
let revalidating = null;
export function revalidateSession() {
  if (revalidating) return revalidating;
  const epoch = accountEpoch, user = session.user?.id;
  revalidating = (async () => {
    try {
      const response = await fetch("/api/auth/me", { credentials: "same-origin" });
      if (epoch !== accountEpoch) return "changed";
      if (response.status === 401) {
        if (user) { resetAccount(); window.dispatchEvent(new CustomEvent("niuma:session-changed")); }
        return "signed_out";
      }
      if (!response.ok) return "unknown";
      const data = await response.json();
      if (epoch !== accountEpoch) return "changed";
      if (user && data.user?.id !== user) {
        resetAccount();
        window.dispatchEvent(new CustomEvent("niuma:session-changed"));
        return "changed";
      }
      return "same";
    } catch {
      return "unknown";
    } finally {
      revalidating = null;
    }
  })();
  return revalidating;
}
function report(sync, error = "") {
  session.sync = sync;
  session.error = typeof error === "string" ? error : error.message;
  session.failure = error || null;
  window.dispatchEvent(new CustomEvent("niuma:sync"));
}
export async function api(path, body, method = "POST", options = {}) {
  const { timeoutMs = 60000 } = options;
  const epoch = accountEpoch,
    controller = new AbortController(),
    timer = setTimeout(() => controller.abort(), timeoutMs);
  const abort = () => controller.abort();
  // The site flags are public. Guest initialization and sign-in may both reset
  // an account before this one cold-start response arrives.
  const siteVersion = path === "/api/version" && body === undefined;
  if (!siteVersion) requests.add(controller);
  if (options.signal?.aborted) controller.abort();
  options.signal?.addEventListener("abort", abort, { once: true });
  try {
    const response = await fetch(path, {
      method: body === undefined ? "GET" : method,
      credentials: "same-origin",
      headers: body === undefined || options.formData ? { ...options.headers } : { "Content-Type": "application/json", ...options.headers },
      body: body === undefined ? undefined : options.formData ? body : JSON.stringify(body),
      signal: controller.signal,
    });
    const data = await response.json();
    if (!siteVersion && epoch !== accountEpoch) throw new Error("账号已切换，请重新操作");
    // Another tab may have signed in as someone else: the shared cookie then answers for that account.
    const owner = response.ok && data && typeof data === "object"
      ? typeof data.owner === "string" ? data.owner : typeof data.taskWriteOwner === "string" ? data.taskWriteOwner : null
      : null;
    if (owner && session.user?.id && owner !== session.user.id) {
      void revalidateSession();
      throw Object.assign(new Error("账号已切换，正在重新读取。"), { status: 409, code: "account_changed" });
    }
    if (!response.ok) {
      const error = new Error(
        data.error && typeof data.error === "object"
          ? data.error.message
          : data.error || data.message || "请求失败",
      );
      error.status = response.status;
      error.code = typeof data.error === "object" ? data.error?.code : data.code;
      error.failure = typeof data.error === "object" ? data.error?.failure : data.failure;
      error.user_code = typeof data.error === "object" ? data.error?.user_code : data.user_code;
      error.collection_failure = typeof data.error === "object" ? data.error?.collection_failure : data.collection_failure;
      error.diagnostic_id = typeof data.error === "object" ? data.error?.diagnostic_id : data.diagnostic_id;
      if (Number.isFinite(data.retryAfter)) error.retryAfter = data.retryAfter;
      throw error;
    }
    return data;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("请求超时，请重试");
    if (error instanceof TypeError) throw new Error("无法连接服务，请检查网络后重试");
    throw error;
  } finally {
    clearTimeout(timer);
    requests.delete(controller);
    options.signal?.removeEventListener("abort", abort);
  }
}
export function readStore() {
  return empty();
}
// Cancelled tasks stay out of active lists but still explain import-history results.
export function readCancelledTasks() {
  const tasks = pendingChanges.length ? projectOperations(false).tasks : canonicalTasks;
  return clone(tasks.filter(task => task.status === "cancelled" && !task.recycleBin));
}
const status = {
  completed: "done",
  in_progress: "doing",
  not_started: "todo",
};
const canonicalStatus = {
  done: "completed",
  doing: "in_progress",
  todo: "not_started",
};
function toView(task) {
  const due = dueParts(task.due || task.eventAt);
  const pendingReview = pendingChanges.find(change => change.durable && !change.acknowledged && change.operation.intent.kind === 'review' &&
    change.operation.intent.action === 'create' && change.operation.intent.newTaskId === task.id);
  return {
    ...(pendingReview ? { pendingReviewCandidateId: pendingReview.operation.intent.candidateId } : {}),
    ...task,
    content_type: task.content_type || "task",
    source: task.source === "微信" && task.recognitionHistory?.some(
      entry => entry.action === "create" && entry.requestId?.startsWith("material:"),
    ) ? "图片与文件" : task.source,
    due: due.date,
    // An event time alone is not a deadline: planning needs a real due date.
    ...(task.eventAt && !task.due ? { eventOnly: true } : {}),
    dueTime: due.time,
    course: task.course || "",
    notes: task.description || "",
    status: status[task.status] || "todo",
  };
}
function toCanonical(task, previous = {}) {
  const next = {
    ...previous,
    ...(!previous.id ? {timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone} : {}),
    id: task.id,
    title: task.title,
    description: task.notes || "",
    course: task.course || null,
    content_type: task.content_type || previous.content_type || "task",
    planningExcluded: task.content_type === "notice" || (previous.content_type === "notice" && task.content_type === "task" ? false : Boolean(task.planningExcluded)),
    status: canonicalStatus[task.status] || "not_started",
    completedAt:
      task.status === "done"
        ? task.completedAt ||
          (previous.status === "completed" ? previous.completedAt || "" : beijingToday())
        : "",
    [Object.hasOwn(previous, "eventAt") && !previous.due ? "eventAt" : "due"]: (() => {
      // An unchanged deadline keeps its stored form, so editing something else never rewrites or drops it.
      const key = Object.hasOwn(previous, "eventAt") && !previous.due ? "eventAt" : "due";
      const before = dueParts(previous[key]);
      if (previous[key] && before.date === (task.due || "") && before.time === (task.dueTime || "")) return previous[key];
      return undefined;
    })() ?? (task.due
      ? {
          date: task.due,
          precision: task.dueTime ? "datetime" : "date",
          ...(task.dueTime ? { time: task.dueTime } : {}),
        }
      : null),
    source: previous.source || task.source || "手动添加",
    createdAt: previous.createdAt || new Date().toISOString(),
    // The task API requires these arrays; existing metadata passes through untouched.
    plans: previous.plans || [],
    subtasks: previous.subtasks || [],
  };
  delete next.estimatedMinutesInput;
  delete next.eventOnly;
  // A task-level estimate only applies while the task has no steps; steps own their own minutes.
  if (Object.hasOwn(task, "estimatedMinutesInput") && !(previous.subtasks || []).length) {
    const minutes = Number(task.estimatedMinutesInput);
    if (Number.isInteger(minutes) && minutes >= 1 && minutes <= 100000) next.estimatedMinutes = minutes;
    else delete next.estimatedMinutes;
  }
  return next;
}
function view() {
  return readProjectedStore();
}
function reviewChanged() {
  window.dispatchEvent(new CustomEvent('niuma:review-store'));
}
// Independent reads must not advance a candidate ahead of its paired task receipt.
// Only identity/state is cached here, never source text.
export function acceptStoredCandidates(items, { authoritative = false } = {}) {
  if (!Array.isArray(items)) throw new Error('导入记录暂时无法读取');
  for (const item of items) {
    if (!item || typeof item.id !== 'string' || !Number.isInteger(item.version) ||
        !['pending', 'applied', 'ignored', 'missing'].includes(item.state))
      throw new Error('导入记录暂时无法读取');
    const previous = canonicalCandidates.get(item.id);
    if (!authoritative && (previous?.state === 'missing' || pendingChanges.some(change =>
      change.epoch === accountEpoch && !change.acknowledged && change.operation.intent.kind === 'review' &&
      change.operation.intent.candidateId === item.id) || pendingChanges.some(change =>
      change.epoch === accountEpoch && !change.acknowledged && change.operation.intent.kind === 'bulk' &&
      change.operation.intent.candidates?.some(candidate => candidate.id === item.id)))) continue;
    if (!previous || item.state === 'missing' || item.version >= previous.version)
      canonicalCandidates.set(item.id, { id: item.id, state: item.state, version: item.version,
        ...(item.taskId ? { taskId: item.taskId } : {}) });
  }
}
export function readStoredCandidates(items) {
  const states = pendingChanges.length ? projectOperations(false).candidates : canonicalCandidates;
  return items.map(item => ({ ...item, ...(states.get(item.id) || {}) }));
}
export function readSavedTasks() {
  return viewOf(canonicalTasks).tasks;
}
export function readProjectedStore() {
  return viewOf(pendingChanges.length ? projectOperations(false).tasks : canonicalTasks);
}
export function isTaskPendingCreate(id) {
  return pendingChanges.some(change => change.durable && !change.acknowledged && change.operation.intent.kind === 'review' &&
    change.operation.intent.action === 'create' && change.operation.intent.newTaskId === id);
}
export function pendingStoredReviewIds() {
  return pendingChanges.filter(change => change.durable && !change.acknowledged && change.operation.intent.kind === 'review')
    .map(change => change.operation.intent.candidateId);
}
function targetSnapshot(task) {
  return {
    title: task.title || '', description: task.description || '', course: task.course || null,
    content_type: task.content_type || 'task', due: task.due || null,
    status: task.status || 'not_started', completedAt: task.completedAt || '',
  };
}
function stableValue(value) {
  if (Array.isArray(value)) return value.map(stableValue);
  return value && typeof value === 'object'
    ? Object.fromEntries(Object.keys(value).sort().map(key => [key, stableValue(value[key])])) : value;
}
function checkReviewCandidate(intent, candidates) {
  const current = candidates.get(intent.candidateId) || {
    id: intent.candidateId, state: intent.action === 'reopen' ? 'ignored' : 'pending',
    version: intent.expectedCandidateVersion,
  };
  if (current.state !== (intent.action === 'reopen' ? 'ignored' : 'pending') ||
      current.version !== intent.expectedCandidateVersion)
    throw new Error('导入记录已变化，请重新读取后核对；本地操作仍保留');
}
function nextCandidateState(intent) {
  return { id: intent.candidateId, version: intent.expectedCandidateVersion + 1,
    state: intent.action === 'ignore' ? 'ignored' : intent.action === 'reopen' ? 'pending' : 'applied',
    ...(intent.newTaskId || intent.targetId ? { taskId: intent.newTaskId || intent.targetId } : {}) };
}
function applyReviewIntent(tasks, intent) {
  const { action, draft = {}, targetId, newTaskId } = intent;
  if (['ignore', 'reopen'].includes(action)) return tasks;
  let target = tasks.find(task => task.id === targetId && !task.recycleBin && task.status !== 'cancelled');
  if (action === 'create') {
    if (tasks.some(task => task.id === newTaskId)) throw new Error('任务身份已存在，请重新读取后核对');
    target = { id: newTaskId, title: '', description: '', course: null, due: null,
      status: 'not_started', completedAt: '', source: intent.previewSource || '文本导入',
      createdAt: intent.createdAt, plans: [], subtasks: [] };
    tasks.push(target);
  } else if (!target || JSON.stringify(stableValue(targetSnapshot(target))) !== JSON.stringify(stableValue(intent.expectedTarget))) {
    throw new Error('目标任务已变化，请重新读取后核对；本地操作仍保留');
  }
  if (action === 'cancel') target.status = 'cancelled';
  else if (action === 'postpone') target.due = clone(draft.due);
  else {
    target.title = draft.title.trim(); target.description = draft.description;
    target.course = draft.course?.trim() || null; target.due = clone(draft.due || null);
    target.content_type = draft.content_type || 'task';
    if (action === 'create' && target.content_type === 'notice') target.planningExcluded = true;
  }
  if (intent.complete) { target.status = 'completed'; target.completedAt = intent.completedAt; }
  target.recognitionHistory = [...(target.recognitionHistory || []), { storageId: intent.candidateId, action }];
  return tasks;
}
function projectOperations(strict = true) {
  let tasks = clone(canonicalTasks);
  const candidates = new Map([...canonicalCandidates].map(([id, item]) => [id, clone(item)]));
  for (const change of pendingChanges) {
    if (change.acknowledged || change.epoch !== accountEpoch) continue;
    const { intent } = change.operation;
    // Failed checkmarks revert together. Keep every operation for reconcile.
    const immediate = intent.kind === 'status' || previewsBulk(intent) || change.undoPreview;
    if (failed && immediate || !change.durable && !(immediate && taskWritesAreOnlineOnly())) continue;
    try {
      if (intent.kind === 'review') {
        checkReviewCandidate(intent, candidates);
        tasks = applyReviewIntent(tasks, intent);
        candidates.set(intent.candidateId, nextCandidateState(intent));
      } else if (change.undoPreview) previewUndo(tasks, change.undoPreview);
      else tasks = transformIntent(intent, true)(tasks);
    } catch (error) {
      if (strict) throw error;
      break;
    }
  }
  return { tasks, candidates };
}
function viewOf(tasks) {
  return clone({
    tasks: tasks
      .filter((task) => task.status !== "cancelled" && !task.recycleBin)
      .map(toView),
    trash: tasks
      .filter((task) => task.recycleBin)
      .map((task) => toView({ ...task, status: task.recycleBin.status })),
  });
}
async function loadSession(discardPending = false) {
  let epoch = accountEpoch;
  try {
    while (true) {
      await drainWrites();
      if (epoch !== accountEpoch) throw new Error("账号已切换");
      if (!discardPending && failed) throw new Error(session.error || "还有未保存的数据");
      let revision = editRevision;
      // Both endpoints authenticate independently. On cold start, overlap the
      // reads and verify the workspace owner before installing either result.
      const [result, initial] = await Promise.all([
        api("/api/auth/me"), session.user ? null : api("/api/workspace"),
      ]);
      if (epoch !== accountEpoch) throw new Error("账号已切换");
      if (session.user && session.user.id !== result.user.id) {
        resetAccount();
        epoch = accountEpoch;
        revision = editRevision;
      }
      const next = initial ?? await api("/api/workspace");
      if (epoch !== accountEpoch) throw new Error("账号已切换");
      if (next.taskWriteOwner && next.taskWriteOwner !== result.user.id)
        throw new Error('账号已切换，请重新读取任务');
      if (revision !== editRevision || latest && !discardPending) {
        // A read started before a local edit must wait for that edit and read again.
        discardPending = false;
        continue;
      }
      session.user = result.user;
      window.dispatchEvent(new CustomEvent("niuma:workspace-preferences", {
        detail: { preferences: next.preferences, feedback: next.feedback }
      }));
      workspaceFocus = { owner: result.user.id, record: next.focus ?? { value: null, version: 0 } };
      taskWriteDelta = next.taskWriteDelta === true;
      taskUpdates = next.taskUpdates === true;
      acceptStoredTimetable(next.timetable || { value: [], version: 0 });
      const generation = next.taskWriteGeneration ?? taskGeneration;
      if (generation > taskGeneration ||
          generation === taskGeneration && (next.tasks?.version || 0) >= taskVersion) {
        canonicalTasks = clone(next.tasks?.value || []);
        taskVersion = next.tasks?.version || 0;
        taskGeneration = generation;
      }
      if (discardPending) {
        await forgetPersistedChanges(pendingChanges);
        if (epoch !== accountEpoch) throw new Error('账号已切换');
        latest = null;
        failed = false;
        pendingChanges = [];
        session.conflict = false;
      }
      if (journalLoaded !== session.user.id) {
        const [operations, drafts] = taskWritesAreOnlineOnly() ? [null, []] :
          await Promise.all([readOperations(session.user.id), readQuickDrafts(session.user.id)]);
        if (epoch !== accountEpoch) throw new Error('账号已切换');
        session.recoveredDrafts = drafts;
        if (operations) pendingChanges = operations.map(operation => ({ operation, epoch, retryOnFailure: true, reloadOnStale: true, durable: true }));
        // Online-only operations have no journal to reload during reconnect.
        else pendingChanges = pendingChanges.filter(change => change.epoch === epoch && change.operation.owner === session.user.id);
        journalLoaded = session.user.id;
        if (pendingChanges.length) {
          try { await reconcileChanges(epoch); }
          catch (error) {
            if (epoch !== accountEpoch) throw error;
            if (error.status !== 409) throw error;
            failed = true; session.conflict = true; report('error', error);
            window.dispatchEvent(new CustomEvent('niuma:session-ready'));
            return view();
          }
          let projected = clone(canonicalTasks);
          try {
            projected = projectOperations().tasks;
          } catch (error) {
            failed = true;
            session.conflict = true;
            report('error', error);
          }
          const restored = viewOf(projected);
          if (!failed) {
            report(pendingChanges.length ? 'saving' : 'saved');
            for (const change of pendingChanges) enqueueChange(change).catch(() => {});
          }
          window.dispatchEvent(new CustomEvent('niuma:session-ready'));
          return restored;
        }
      }
      report("saved");
      window.dispatchEvent(new CustomEvent("niuma:session-ready"));
      return view();
    }
  } catch (error) {
    if (epoch !== accountEpoch) throw error;
    if (error.status === 401) {
      resetAccount();
      report("saved");
      return empty();
    }
    report("error", error);
    throw error;
  }
}
export async function initSession() {
  return loadSession();
}
export async function reconnectStore() {
  const epoch = accountEpoch;
  await drainWrites();
  if (epoch !== accountEpoch) throw new Error('账号已切换');
  journalLoaded = null;
  failed = false;
  session.conflict = false;
  return loadSession();
}
// A background check must never drain, acknowledge or project an in-flight edit.
export async function readTaskUpdates(current = () => true) {
  const idle = () => !snapshotWrites && taskUpdates && session.user && !session.changing && !failed && !latest && !pendingChanges.length;
  if (!idle()) return null;
  const epoch = accountEpoch, revision = editRevision, version = taskVersion, generation = taskGeneration;
  const update = await api(`/api/workspace/task-updates?version=${version}&generation=${generation}`);
  if (!current() || !idle() || epoch !== accountEpoch || revision !== editRevision ||
      version !== taskVersion || generation !== taskGeneration) return null;
  if (update.owner !== session.user.id) throw new Error("账号已切换，请重新读取任务");
  if (!Number.isSafeInteger(update.version) || !Number.isSafeInteger(update.generation) ||
      update.generation < generation || update.generation === generation && update.version < version) return null;
  let state = null;
  if (update.version !== version || update.generation !== generation) {
    if (!Array.isArray(update.tasks)) throw new Error("任务列表未读取完整");
    canonicalTasks = update.tasks;
    taskVersion = update.version;
    taskGeneration = update.generation;
    state = viewOf(canonicalTasks);
    announceTaskRevision();
  }
  return { state, active: update.active, last_check: update.last_check };
}

// Capture the exact list that the panel's conditional read validates. Later writes
// replace canonicalTasks; an overlapping receipt must not change this snapshot.
export async function readFocusWorkspace() {
  const tasks = canonicalTasks;
  const workspace = await api(`/api/workspace?panel=focus&version=${taskVersion}&generation=${taskGeneration}`);
  if (workspace.tasksUnchanged) workspace.tasks = { value: tasks };
  return workspace;
}

export async function refreshStore() {
  const epoch = accountEpoch;
  await flushStore();
  if (epoch !== accountEpoch) throw new Error("账号已切换");
  const revision = editRevision;
  if (refreshing?.epoch === epoch && refreshing.revision === revision) return clone(await refreshing.promise);
  const request = { epoch, revision, promise: Promise.resolve().then(() => {
    // A refresh requested after the read is sent may need newer server data.
    if (refreshing === request) refreshing = null;
    if (epoch !== accountEpoch) throw new Error("账号已切换");
    return initSession();
  }) };
  refreshing = request;
  return clone(await request.promise);
}
export async function reloadStore() {
  if (session.changing) throw new Error("正在切换账号，请稍后重新读取");
  const epoch = accountEpoch;
  await drainWrites();
  if (epoch !== accountEpoch) throw new Error("账号已切换");
  // Explicitly replace a failed local draft only after fresh data has arrived.
  return loadSession(true);
}
function taskPayload(data) {
  if ([...(data.tasks || []), ...(data.trash || [])].some(isReviewProjection))
    throw new Error('旧版导入草稿不能整表保存，请使用单条任务操作');
  const previous = new Map(canonicalTasks.map((task) => [task.id, task]));
  const incoming = new Set(data.tasks.map((task) => task.id));
  return [
    // Deletion is explicit; absence from an older UI snapshot must not erase a task.
    ...canonicalTasks.filter((task) => task.status === "cancelled" || task.recycleBin || !incoming.has(task.id)),
    ...data.tasks
      .filter((task) => !previous.get(task.id)?.recycleBin)
      .map((task) => toCanonical(task, previous.get(task.id))),
  ];
}
function isReviewProjection(task) {
  return typeof task.id === 'string' && task.id.startsWith('review:') ||
    Object.hasOwn(task, 'reviewCandidateId') || Object.hasOwn(task, 'pendingReviewCandidateId');
}
function enqueue(snapshot) {
  const epoch = accountEpoch;
  queue = queue.then(async () => {
    if (failed || epoch !== accountEpoch) return;
    report("saving");
    try {
      const value = taskPayload(snapshot);
      if (JSON.stringify(value) !== JSON.stringify(canonicalTasks)) {
        const result = await api(
          "/api/data/tasks",
          { value, version: taskVersion },
          "PUT",
        );
        if (epoch !== accountEpoch) return;
        taskVersion = result.version;
        canonicalTasks = clone(value);
        announceTaskRevision();
      }
      if (latest === snapshot) latest = null;
      report(latest || pendingChanges.length ? "saving" : "saved");
    } catch (error) {
      if (epoch !== accountEpoch) return;
      failed = true;
      session.conflict = error.status === 409;
      report("error", error);
    }
  });
  return queue;
}
export function saveStore(data) {
  if (!session.user || session.changing) {
    report("error", "请先登录账号，或等待账号切换完成");
    return false;
  }
  if (pendingChanges.some(change => change.epoch === accountEpoch && ['review', 'bulk'].includes(change.operation.intent.kind)) ||
      [...(data.tasks || []), ...(data.trash || [])].some(isReviewProjection)) {
    report('error', new Error('单项操作正在保存，不能整表覆盖，请使用单条任务操作'));
    return false;
  }
  const previous = new Map((latest?.tasks || canonicalTasks).map(task => [task.id, task]));
  for (const task of data.tasks) {
    if (task.content_type === "notice") task.planningExcluded = true;
    else if (previous.get(task.id)?.content_type === "notice" && task.content_type === "task") task.planningExcluded = false;
  }
  editRevision++;
  latest = clone(data);
  if (!failed) enqueue(latest);
  return true;
}
function removeChange(change) {
  pendingChanges = pendingChanges.filter(item => item !== change);
}
function enqueueChange(change) {
  const { epoch, retryOnFailure, reloadOnStale, operation } = change;
  const update = queue.then(async () => {
    await (change.ready || change.staged);
    if (epoch !== accountEpoch) throw new Error("账号已切换");
    if (!pendingChanges.includes(change)) return;
    if (failed) {
      throw new Error(session.error || "还有未保存的数据");
    }
    let value;
    try {
      // Apply each intent to the last acknowledged tasks, never a stale UI list.
      if (operation.intent.kind === 'review') {
        checkReviewCandidate(operation.intent, canonicalCandidates);
        value = applyReviewIntent(clone(canonicalTasks), operation.intent);
      } else value = transformIntent(operation.intent)(clone(canonicalTasks));
    } catch (error) {
      if (reloadOnStale) {
        // An optimistic edit based on stale content needs a fresh workspace.
        failed = true;
        session.conflict = true;
        report("error", error);
      } else {
        await forgetPersistedChanges([change]);
        removeChange(change);
        report(latest || pendingChanges.length ? "saving" : "saved");
      }
      throw error;
    }
    report("saving");
    try {
      const review = operation.intent.kind === 'review', bulk = operation.intent.kind === 'bulk';
      const result = await (review
        ? api('/api/recognition/candidates/' + encodeURIComponent(operation.intent.candidateId) + '/resolve',
          reviewBody(operation), 'POST')
        : bulk ? api('/api/tasks/bulk', { version: taskVersion, operation: operationIdentity(operation) },
          'POST', { headers: { Prefer: 'return=minimal' } })
        : saveTaskOperation(value, operation, epoch));
      if (epoch !== accountEpoch) throw new Error("账号已切换");
      if (result.operationId !== operation.id) throw new Error('服务器未确认操作编号，请更新服务后重试；本地操作仍保留');
      if (review) {
        if (!Array.isArray(result.tasks?.value) || !Number.isInteger(result.tasks.version) || !Array.isArray(result.candidates))
          throw new Error('服务器未确认旧版导入操作结果；本地操作仍保留');
        canonicalTasks = clone(result.tasks.value); taskVersion = result.tasks.version;
        taskGeneration = result.generation || 0;
        acceptStoredCandidates(result.candidates, { authoritative: true });
      } else if (bulk) {
        if (!Array.isArray(result.value) || !Number.isInteger(result.version) || !Array.isArray(result.candidates))
          throw new Error('服务器未确认批量保存结果；本地操作仍保留');
        if (result.undo && !result.replayed && previewsBulk(operation.intent))
          rememberUndo(result.undo, operation.intent, result.value);
        taskVersion = result.version; canonicalTasks = clone(result.value);
        acceptStoredCandidates(result.candidates, { authoritative: true });
      } else {
        taskVersion = result.version;
        canonicalTasks = clone(result.value ?? value);
      }
      announceTaskRevision();
      // Receipted changes are already in canonicalTasks while journal removal commits.
      change.acknowledged = true;
      await forgetPersistedChanges([change]);
      if (epoch !== accountEpoch) throw new Error('账号已切换');
      removeChange(change);
      if (result.replayed && pendingChanges.length) await reconcileChanges(epoch);
      session.conflict = false;
      report(latest || pendingChanges.length ? "saving" : "saved");
      if (!bulk && (review || result.value || taskWritesAreOnlineOnly())) reviewChanged();
      if (review) return { ...view(), taskId: operation.intent.newTaskId || operation.intent.targetId };
      if (bulk) {
        const detail = { state: view(), operationId: operation.id, undo: result.undo, batches: result.batches,
          affectedIds: bulkAffectedIds(operation), historyChanged: result.candidates.length > 0 };
        window.dispatchEvent(new CustomEvent('niuma:bulk-saved', { detail }));
        return { ...detail.state, undo: result.undo };
      }
    } catch (error) {
      if (epoch === accountEpoch) {
        session.conflict = error.status === 409;
        const rejected = error.status >= 400 && error.status < 500;
        if (!retryOnFailure && rejected) {
          await forgetPersistedChanges([change]);
          removeChange(change);
        }
        // Preserve the failed intent and every following edit for explicit retry.
        if (retryOnFailure || session.conflict || !rejected) {
          failed = true;
          report("error", error);
        } else report(latest || pendingChanges.length ? "saving" : "saved");
      }
      throw error;
    }
  });
  queue = update.catch(() => {});
  return update;
}
async function saveTaskOperation(tasks, operation, epoch) {
  const body = { version: taskVersion, operation: operationIdentity(operation) };
  if (taskWriteDelta) {
    const { kind, draft, id, ids } = operation.intent;
    const affected = new Set(ids || [kind === 'save' ? draft.id : id]);
    const changes = tasks.filter(task => affected.has(task.id));
    try {
      return await api('/api/tasks/delta', { ...body, changes }, 'PUT');
    } catch (error) {
      // An older backend can reappear while this browser still has its last workspace capabilities.
      if (epoch !== accountEpoch || error.status !== 404) throw error;
      taskWriteDelta = false;
  taskUpdates = false;
    }
  }
  return api('/api/data/tasks', { ...body, value: tasks }, 'PUT');
}

function operationIdentity({ id, owner, intent }) { return { id, owner, intent }; }
function reviewBody(operation) {
  const intent = operation.intent;
  return { action: intent.action, version: intent.expectedCandidateVersion,
    ...(!['ignore', 'reopen'].includes(intent.action) ? { tasks_version: taskVersion, reviewed: true } : {}),
    ...(intent.draft ? { draft: clone(intent.draft) } : {}),
    ...(intent.targetId ? { target_id: intent.targetId } : {}),
    ...(Object.hasOwn(intent, 'complete') ? { complete: intent.complete } : {}),
    operation: operationIdentity(operation) };
}
export async function dismissRecoveredDraft(id) {
  const epoch = accountEpoch;
  await removeQuickDraft(session.user.id, id);
  if (epoch === accountEpoch) session.recoveredDrafts = session.recoveredDrafts.filter(draft => draft.id !== id);
}

// A later edit or atomic bulk action can refer to the uncreated task.
// Preserve the whole dependent intent for inspection instead of replaying part of it.
function legacyDraftOperations(unapplied) {
  const missingTargets = new Set();
  const archived = new Set();
  for (const {operation} of unapplied) {
    const {intent} = operation;
    const targets = [intent.id, intent.draft?.id, intent.targetId, ...(intent.ids || []),
      ...(intent.tasks || []).map(task => task.id)].filter(Boolean);
    const oldCreate = intent.kind === 'save' && intent.quickRecognition;
    if (!oldCreate && !archived.has(intent.undoOf) && !targets.some(id => missingTargets.has(id))) continue;
    archived.add(operation.id);
    for (const id of targets) missingTargets.add(id);
  }
  return archived;
}
async function reconcileChanges(epoch) {
  if (!pendingChanges.length) return;
  const checked = [...pendingChanges];
  const owner = session.user.id;
  const result = await api('/api/tasks/reconcile', {
    owner, operations: checked.map(change => operationIdentity(change.operation)),
  });
  if (epoch !== accountEpoch) throw new Error('账号已切换');
  if (!Array.isArray(result.applied) || !Array.isArray(result.tasks?.value) || !Number.isInteger(result.tasks.version))
    throw new Error('服务器未提供有效的保存回执，请更新服务后重试；本地操作仍保留');
  if (pendingChanges.some(change => ['review', 'bulk'].includes(change.operation.intent.kind)) && !Array.isArray(result.candidates))
    throw new Error('服务器未提供旧版导入操作回执，请更新服务后重试；本地操作仍保留');
  const appliedBulk = pendingChanges.filter(change => change.operation.intent.kind === 'bulk' && result.applied.includes(change.operation.id));
  if (appliedBulk.some(change => !result.bulkResults?.some(item => item.operationId === change.operation.id && Object.hasOwn(item, 'undo'))))
    throw new Error('服务器未提供批量保存恢复信息；本地操作仍保留');
  if (result.candidates) acceptStoredCandidates(result.candidates, { authoritative: true });
  await forgetPersistedChanges(pendingChanges.filter(change => result.applied.includes(change.operation.id)));
  if (epoch !== accountEpoch) throw new Error('账号已切换');
  pendingChanges = pendingChanges.filter(change => !result.applied.includes(change.operation.id));
  const remaining = checked.filter(change => !result.applied.includes(change.operation.id));
  const archived = legacyDraftOperations(remaining);
  if (archived.size) {
    await archiveQuickDrafts(owner, archived);
    const drafts = await readQuickDrafts(owner);
    if (epoch !== accountEpoch) throw new Error('账号已切换');
    session.recoveredDrafts = drafts;
    pendingChanges = pendingChanges.filter(({operation}) => !archived.has(operation.id));
  }
  canonicalTasks = clone(result.tasks.value);
  taskVersion = result.tasks.version;
  taskGeneration = result.generation || 0;
  if (result.applied.length) announceTaskRevision();
  reviewChanged();
  for (const { operation } of appliedBulk) {
    const recovered = result.bulkResults.find(item => item.operationId === operation.id);
    window.dispatchEvent(new CustomEvent('niuma:bulk-saved', { detail: {
      state: view(), operationId: operation.id, undo: recovered.undo, affectedIds: bulkAffectedIds(operation), recovered: true,
      historyChanged: operation.intent.action === 'undo' ? result.candidates.length > 0 : !!operation.intent.candidates?.length,
    } }));
  }
}
function bulkAffectedIds(operation) {
  return [...new Set([...(operation.affectedIds || []), ...(operation.intent.tasks || []).map(task => task.id),
    ...(operation.intent.candidates || []).flatMap(candidate => operation.intent.action === 'trash'
      ? ['review:' + candidate.id] : ['review:' + candidate.id, candidate.taskId])])];
}
function changeStoredTasks(intent, { retryOnFailure = true, reloadOnStale = false, affectedIds = [], undoPreview } = {}) {
  if (!session.user || session.changing) {
    const rejected = Promise.reject(new Error("请先登录账号，或等待账号切换完成"));
    rejected.staged = rejected; rejected.catch(() => {});
    return rejected;
  }
  editRevision++;
  const operation = { format: 1, id: [...crypto.getRandomValues(new Uint8Array(16))].map(n => n.toString(16).padStart(2, '0')).join(''), owner: session.user.id,
    order: order = Math.max(Date.now(), order + 1), intent: { ...clone(intent), workspaceGeneration: taskGeneration },
    ...(intent.kind === 'bulk' ? { affectedIds: [...affectedIds] } : {}) };
  const change = { operation, retryOnFailure, reloadOnStale, epoch: accountEpoch, undoPreview };
  pendingChanges.push(change);
  if (taskWritesAreOnlineOnly()) {
    change.ready = Promise.resolve();
    const update = enqueueChange(change);
    // Only reversible checkmarks and task-only batches preview in memory.
    // Forms and candidate decisions still need the receipt before leaving the editor.
    if (previewsBulk(intent) || undoPreview) reviewChanged();
    update.staged = intent.kind === 'status' ? Promise.resolve(readProjectedStore()) : update.then(() => readProjectedStore());
    update.catch(() => {}); update.staged.catch(() => {});
    return update;
  }
  change.staged = change.ready = staging.then(async () => {
    if (change.epoch !== accountEpoch) throw new Error('账号已切换');
    await appendOperation(operation);
    if (change.epoch !== accountEpoch) throw new Error('账号已切换');
    change.durable = true;
    if (intent.kind === 'review' || previewsBulk(intent) || undoPreview) reviewChanged();
    return readProjectedStore();
  }).catch(error => { removeChange(change); throw error; });
  staging = change.staged.catch(() => {});
  const update = enqueueChange(change);
  update.staged = change.staged;
  update.catch(() => {});
  return update;
}
export function resolveStoredCandidate(item, body) {
  try {
    if (!item || typeof item.id !== 'string' || !Number.isInteger(item.version))
      throw new Error('导入记录不存在，请重新读取');
    if (pendingBulkTaskIds().has('review:' + item.id) || body.target_id && pendingBulkTaskIds().has(body.target_id))
      throw new Error('此候选或目标任务正在批量保存，请稍后操作；当前内容保留');
    if (taskWritesAreOnlineOnly() && pendingChanges.some(change => change.epoch === accountEpoch &&
        !change.acknowledged && change.operation.intent.kind === 'review' && change.operation.intent.candidateId === item.id))
      throw new Error('正在保存这条导入记录，请等待保存结果或重试原操作');
    const { action } = body;
    if (!['create', 'update', 'postpone', 'cancel', 'ignore', 'reopen'].includes(action))
      throw new Error('请选择明确的核对操作');
    const projected = projectOperations();
    const intent = { kind: 'review', candidateId: item.id, expectedCandidateVersion: body.version ?? item.version, action };
    const candidate = projected.candidates.get(item.id) || item;
    checkReviewCandidate(intent, new Map([[item.id, candidate]]));
    if (body.draft) intent.draft = clone(body.draft);
    if (body.target_id) {
      intent.targetId = body.target_id;
      const target = projected.tasks.find(task => task.id === body.target_id && !task.recycleBin && task.status !== 'cancelled');
      if (!target) throw new Error('目标任务不存在，请重新读取');
      intent.expectedTarget = targetSnapshot(target);
    }
    if (action === 'create') {
      intent.newTaskId = [...crypto.getRandomValues(new Uint8Array(16))].map(n => n.toString(16).padStart(2, '0')).join('');
      intent.createdAt = new Date().toISOString();
      const source = item.candidate?.sources?.[0];
      intent.previewSource = ({ teaching_web: '教学网', wechat: '微信', manual: '文本导入', email: '邮箱' })[source?.platform]
        || source?.label || '文本导入';
    }
    if (Object.hasOwn(body, 'complete')) intent.complete = body.complete;
    if (intent.complete) intent.completedAt = beijingToday();
    // Validate the projection before anything becomes durable or visible.
    applyReviewIntent(clone(projected.tasks), intent);
    const update = changeStoredTasks(intent, { reloadOnStale: true });
    update.taskId = intent.newTaskId || intent.targetId;
    return update;
  } catch (error) {
    const update = Promise.reject(error); update.staged = update; update.catch(() => {});
    return update;
  }
}
export function saveStoredTask(task, expected) {
  const draft = Object.fromEntries(['id', 'title', 'notes', 'course', 'content_type', 'due', 'dueTime'].map(key => [key, task[key] ?? '']));
  draft.content_type ||= 'task';
  // Only the edit form sends this; older drafts leave the saved estimate alone.
  if (Object.hasOwn(task, 'estimatedMinutesInput')) draft.estimatedMinutesInput = String(task.estimatedMinutesInput ?? '');
  return changeStoredTasks({ kind: 'save', draft, expected: expected ?? null, createdAt: new Date().toISOString() }, { reloadOnStale: true });
}
export function setStoredTaskStatus(id, next, expected) {
  return changeStoredTasks({ kind: 'status', id, next, expected }, { reloadOnStale: true });
}
function previewsBulk(intent) {
  return intent.kind === 'bulk' && !intent.candidates?.length && ['complete', 'reopen', 'trash', 'restore', 'deadline'].includes(intent.action);
}

// Bind a short-lived preview to the server's actual undo receipt. Only
// reversible fields are retained in memory; no task contents enter the intent.
function rememberUndo(receipt, intent, saved) {
  const fields = intent.action === "deadline" ? ["due", "eventAt"]
    : ["trash", "restore"].includes(intent.action) ? ["status", "recycleBin"] : ["status", "completedAt"];
  const read = task => Object.fromEntries(fields.map(key => [key, task[key]]));
  const before = new Map(canonicalTasks.map(task => [task.id, task]));
  const after = new Map(saved.map(task => [task.id, task]));
  const entries = [];
  for (const { id } of intent.tasks) {
    if (!before.has(id) || !after.has(id)) return;
    const previous = read(before.get(id)), expected = read(after.get(id));
    if (JSON.stringify(previous) !== JSON.stringify(expected)) entries.push({ id, previous, expected });
  }
  if (entries.length) batchUndoPreviews.set(receipt, clone(entries));
}

function previewUndo(tasks, entries) {
  const byId = new Map(tasks.map(task => [task.id, task]));
  for (const { id, expected } of entries) {
    const task = byId.get(id);
    if (!task || Object.keys(expected).some(key => JSON.stringify(task[key]) !== JSON.stringify(expected[key]))) return;
  }
  for (const { id, previous } of entries) {
    const task = byId.get(id);
    for (const [key, value] of Object.entries(previous)) {
      if (value === undefined) delete task[key];
      else task[key] = clone(value);
    }
  }
}

function transformIntent(intent, optimistic = false) {
  const { kind, id, next, expected, draft, createdAt } = intent;
  if (kind === 'bulk') {
    if (!optimistic || !previewsBulk(intent)) return tasks => tasks;
    if (['trash', 'restore'].includes(intent.action))
      return transformIntent({ kind: intent.action, ids: intent.tasks.map(entry => entry.id), deletedAt: intent.deletedAt });
    return tasks => {
      const selected = new Set(intent.tasks.map(entry => entry.id));
      for (const task of tasks) {
        if (!selected.has(task.id) || task.recycleBin || task.status === 'cancelled') continue;
        if (intent.action === 'deadline') {
          const key = task.eventAt && !task.due ? 'eventAt' : 'due';
          const time = task[key]?.time;
          task[key] = intent.date ? { date: intent.date, precision: time ? 'datetime' : 'date', ...(time ? { time } : {}) } : null;
        } else if ((intent.action === 'complete') !== (task.status === 'completed')) {
          task.status = intent.action === 'complete' ? 'completed' : 'not_started';
          task.completedAt = intent.action === 'complete' ? intent.completedAt : '';
        }
      }
      return tasks;
    };
  }
  if (kind === 'save') return tasks => {
    const index = tasks.findIndex(item => item.id === draft.id);
    const current = tasks[index];
    if (expected !== null) {
      assertCurrentTaskEdit(current && !current.recycleBin && current.status !== "cancelled" ? toView(current) : null, expected);
    } else if (current) throw new Error("任务已存在，请重新读取后核对");
    const previous = current || { createdAt };
    const next = toCanonical({
      ...(current ? toView(current) : { id: draft.id, status: "todo" }),
      ...draft,
    }, previous);
    // Editing an imported mail item is the user's review of it.
    delete next.reviewPending;
    if (index < 0) tasks.push(next);
    else tasks[index] = next;
    return tasks;
  };
  if (kind === 'status') return tasks => {
    const task = tasks.find(item => item.id === id && !item.recycleBin && item.status !== "cancelled");
    if (!task || status[task.status] !== expected.status ||
        (task.completedAt || "") !== (expected.completedAt || ""))
      throw new Error("任务状态已变化，请重新读取后核对");
    task.status = canonicalStatus[next.status];
    task.completedAt = next.completedAt || "";
    delete task.reviewPending;
    return tasks;
  };
  if (kind === 'deadline') return tasks => {
    const task = tasks.find((item) => item.id === id && !item.recycleBin && item.status !== "cancelled");
    const field = task && Object.hasOwn(task, 'eventAt') && !task.due ? 'eventAt' : 'due';
    if (!task ||
        (task[field]?.date || "") !== expected.due ||
        (task[field]?.time || "") !== expected.dueTime)
      throw new Error("任务日期已变化，请重新核对");
    delete task.reviewPending;
    task[field] = next.due ? {
      date: next.due,
      precision: next.dueTime ? "datetime" : "date",
      ...(next.dueTime ? { time: next.dueTime } : {}),
    } : null;
    return tasks;
  };
  const selected = new Set(intent.ids);
  if (kind === 'trash') return tasks => {
    if (
      !selected.size ||
      [...selected].some(
        (id) => !tasks.some(
          (task) => task.id === id && task.status !== "cancelled" && !task.recycleBin,
        ),
      )
    ) throw new Error("要删除的任务不存在，请刷新后重试");
    const deletedAt = intent.deletedAt;
    return tasks.map((task) => selected.has(task.id)
      ? {
          ...task,
          recycleBin: { deletedAt, status: task.status },
          status: task.status === "completed" ? "completed" : "cancelled",
        }
      : task,
    );
  };
  if (kind === 'restore') return tasks => {
    if (
      !selected.size ||
      [...selected].some(
        (id) => !tasks.some((task) => task.id === id && task.recycleBin),
      )
    ) throw new Error("回收站任务不存在，请刷新后重试");
    return tasks.map((task) => {
      if (!selected.has(task.id)) return task;
      const { recycleBin, ...restored } = task;
      return { ...restored, status: recycleBin.status };
    });
  };
  throw new Error('待保存操作版本不受支持，请更新页面后恢复');
}
export async function setStoredTaskDeadline(id, next, expected) {
  if ((next.due && !shiftDay(next.due, 0)) || (next.dueTime &&
      (!next.due || !/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(next.dueTime))))
    throw new Error('截止日期或时刻无效');
  const epoch = accountEpoch;
  await changeStoredTasks({ kind: 'deadline', id, next, expected }, { retryOnFailure: false });
  if (epoch !== accountEpoch) throw new Error('账号已切换');
  return view();
}
export function trashStoredTasks(ids) {
  return changeStoredTasks({ kind: 'trash', ids: [...ids], deletedAt: new Date().toISOString() });
}
export function restoreStoredTasks(ids) {
  return changeStoredTasks({ kind: 'restore', ids: [...ids] });
}
export function pendingBulkTaskIds() {
  return new Set(pendingChanges.filter(change => change.operation.intent.kind === 'bulk').flatMap(({ operation }) => [
    ...(operation.affectedIds || []),
    ...(operation.intent.tasks || []).map(task => task.id),
    ...(operation.intent.candidates || []).map(candidate => 'review:' + candidate.id),
  ]));
}
export async function bulkStoredTasks(action, selectedTasks = [], options = {}) {
  if (failed) throw new Error('还有未保存的操作，请先重试保存或重新读取；原批量操作仍保留');
  let intent;
  if (action === 'undo') {
    if (options.undo?.kind !== 'bulk' || options.undo.action !== 'undo') throw new Error('撤销信息已失效');
    intent = clone(options.undo);
  } else {
    if (!['complete', 'reopen', 'deadline', 'trash', 'restore'].includes(action) || !selectedTasks.length)
      throw new Error('请先选择要处理的任务');
    if (selectedTasks.length > 500) throw new Error('一次最多处理500项，请缩小选择范围');
    const ids = new Set();
    const tasks = [];
    for (const task of selectedTasks) {
      if (!task.id || ids.has(task.id) || isReviewProjection(task)) throw new Error('所选内容已变化，请重新选择');
      ids.add(task.id);
      const expected = Object.fromEntries(['title', 'notes', 'course', 'content_type', 'due', 'dueTime', 'status', 'completedAt']
        .map(key => [key, task[key] ?? (key === 'content_type' ? 'task' : '')]));
      tasks.push({ id: task.id, expected });
    }
    const date = options.date || '';
    if (action === 'deadline' && date && !shiftDay(date, 0)) throw new Error('日期格式不正确');
    intent = { kind: 'bulk', action, tasks, candidates: [], date, completedAt: beijingToday(), deletedAt: new Date().toISOString() };
  }
  if (new TextEncoder().encode(JSON.stringify(intent)).length > 99000) throw new Error('所选内容过多，请缩小选择范围后重试');
  return changeStoredTasks(intent, { reloadOnStale: true, affectedIds: selectedTasks.map(task => task.id),
    undoPreview: action === "undo" ? batchUndoPreviews.get(options.undo) : undefined });
}
async function drainWrites() {
  let pending;
  do {
    pending = queue;
    await pending;
  } while (pending !== queue);
}
export async function flushStore() {
  await drainWrites();
  if (failed) throw new Error(session.error || "还有未保存的数据");
}
export function retrySave() {
  if (retrying) return retrying;
  const pending = retryPendingChanges();
  retrying = pending;
  pending.finally(() => { if (retrying === pending) retrying = null; }).catch(() => {});
  return pending;
}
async function retryPendingChanges() {
  const epoch = accountEpoch;
  await drainWrites();
  if (epoch !== accountEpoch) throw new Error("账号已切换");
  if (session.conflict) throw new Error("数据已被其他页面修改，请刷新后再编辑");
  await reconcileChanges(epoch);
  failed = false;
  await Promise.all([...pendingChanges].map(change => enqueueChange(change)));
  if (latest) await enqueue(latest);
  await flushStore();
  if (epoch !== accountEpoch) throw new Error('账号已切换');
  report(latest || pendingChanges.length ? 'saving' : 'saved');
}
function clearSystemNotifications() {
  globalThis.navigator?.serviceWorker?.getRegistration('/')?.then(registration =>
    registration?.active?.postMessage('clear-system-notifications')).catch(() => {});
}
export async function authenticate(mode, credentials) {
  if (session.changing) throw new Error("正在切换账号");
  session.changing = true;
  try {
    await flushStore();
    if (session.user && !taskWritesAreOnlineOnly()) await clearJournal(session.user.id);
    resetAccount();
    await api(
      "/api/auth/" + mode,
      mode === "register"
        ? {
            email: credentials.email,
            password: credentials.password,
            name: credentials.displayName,
            challengeId: credentials.challengeId,
            code: credentials.code,
          }
        : { email: credentials.email, password: credentials.password },
    );
    clearSystemNotifications();
    return await initSession();
  } finally {
    session.changing = false;
  }
}
export async function logout() {
  if (session.changing) throw new Error("正在切换账号");
  session.changing = true;
  try {
    await flushStore();
    const owner = session.user?.id;
    if (owner && !taskWritesAreOnlineOnly()) await clearJournal(owner);
    resetAccount();
    await api("/api/auth/logout", {});
    clearSystemNotifications();
    report("saved");
    return empty();
  } finally {
    session.changing = false;
  }
}
// Step changes, duplicate decisions, plans and locks return a full task snapshot. Serialize
// them with ordinary writes, including when the drawer has already closed.
function writeTaskSnapshot(path, payload, snapshot = result => result) {
  const epoch = accountEpoch, generation = taskGeneration;
  if (!session.user || session.changing || failed) return Promise.reject(new Error("请先处理未保存的任务"));
  snapshotWrites++;
  editRevision++;
  const update = queue.then(async () => {
    if (epoch !== accountEpoch || generation !== taskGeneration || failed) throw new Error("任务已变化，请重新读取");
    const result = snapshot(await api(path, payload()));
    if (epoch !== accountEpoch || generation !== taskGeneration) throw new Error("任务已变化，请重新读取");
    if (!Array.isArray(result?.value) || !Number.isSafeInteger(result.version) || result.version < taskVersion) return false;
    canonicalTasks = result.value;
    taskVersion = result.version;
    announceTaskRevision();
    reviewChanged();
    return true;
  }).finally(() => { if (epoch === accountEpoch) snapshotWrites--; });
  queue = update.catch(() => {});
  return update;
}
export async function saveStoredStep(taskId, stepId, status) {
  const accepted = await writeTaskSnapshot("/api/decomposition/steps/status", () => ({ taskId, stepId, status, ...taskWriteGuard() }));
  if (!accepted) throw new Error("未能确认步骤，请重新读取");
}
export function applyStoredSteps(body) {
  // Never upgrade the version of a preview when another edit finishes first.
  return writeTaskSnapshot("/api/decomposition/apply", () => body);
}
export function saveDuplicateDecision(path, body) {
  // Replays return the latest tasks, not necessarily the version at first commit.
  // A missing or unrelated receipt calls for a read, never a second submission.
  return writeTaskSnapshot(path, () => body, result => {
    if (result?.contract_version !== "same-event/0.1" || result.owner !== body.owner ||
        result.generation !== body.generation || result.operation_id !== body.operation_id ||
        !result.task_id || !path.startsWith(`/api/tasks/${encodeURIComponent(result.task_id)}/duplicates/`) ||
        !(result.tasks?.version > body.tasks_version)) return null;
    return result.tasks;
  });
}
export function applyStudyPlan(body) {
  return writeTaskSnapshot("/api/planning/apply", () => body);
}
export function setStudyLock(body) {
  return writeTaskSnapshot("/api/planning/blocks/lock", () => body);
}
// A preview is confirmed against the snapshot the person saw, even if a newer write finishes first.
export function taskWriteGuard() {
  return { owner: session.user?.id, version: taskVersion, generation: taskGeneration };
}
export function getTaskVersion() {
  return taskVersion;
}
window.addEventListener("beforeunload", (event) => {
  if (latest || failed || pendingChanges.length || snapshotWrites) {
    event.preventDefault();
    event.returnValue = "";
  }
});
