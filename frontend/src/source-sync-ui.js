import { newId } from "./id.js";
import { describeUserError, userErrorMarkup } from "./user-errors.js";
import { importResultStatus, importStatusMarkup, importTypeMarkup, importCategorySummaries } from "./import-result-status.js";

const API = "/api/sources/sync-runs";
const VERSION = "source-sync/0.1";
const ACTIVE = new Set(["queued", "crawling", "recognizing"]);
const STATES = ["queued", "running", "succeeded", "failed", "incomplete", "cancelled", "interrupted"];
const LABELS = {
  queued: "等待导入", crawling: "正在采集", recognizing: "正在识别",
  succeeded: "导入完成", partial_success: "部分完成", failed: "导入未完成",
  stopped: "已停止导入", interrupted: "导入已中断",
};
const RECORD_LABELS = {
  queued: "等待识别", running: "正在识别", succeeded: "已识别", failed: "识别失败",
  incomplete: "已处理", cancelled: "未处理", interrupted: "已中断",
};
const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
const needsCollection = (record) => ["source_changed", "source_missing", "collection_failed"].includes(record.error?.code);
const retryable = (record) => !record.recovered && !needsCollection(record) && (["cancelled", "interrupted"].includes(record.state) || record.state === "failed" && record.error?.retryable === true);
const recoverable = record => !record.recovered && (retryable(record) || needsCollection(record));
const unresolved = record => !record.recovered && ["failed", "cancelled", "interrupted"].includes(record.state);
const usefulRecord = record => record.added > 0 || record.review > 0 || record.recovered || unresolved(record);
const runError = run => run.error && !run.records.some(record => record.recovered && record.error?.code === run.error.code && record.error?.message === run.error.message) ? run.error : null;
const usefulRun = run => Boolean(runError(run) || !run.records.length && ["failed", "interrupted"].includes(run.state) || run.updated_tasks?.length || run.records.some(usefulRecord));
const validItems = (items, count, added = false) => items === undefined || Array.isArray(items) && items.length === count &&
  new Set(items.map(item => item?.candidate_id)).size === count && items.every(item => item &&
    typeof item.candidate_id === "string" && item.candidate_id && typeof item.label === "string" &&
    (item.course == null || typeof item.course === "string") && (!added || item.task_id === null || typeof item.task_id === "string"));
const UPDATE_FIELDS = { title: "名称", description: "说明", course: "课程", due: "日期", status: "状态", completedAt: "完成时间", recycleBin: "回收状态", content_type: "内容类型" };

function checkRun(run) {
  if (run?.contract_version !== VERSION || !/^[A-Za-z0-9_.:-]{1,160}$/.test(run.run_id || "") ||
      !Object.hasOwn(LABELS, run.state) || !Number.isInteger(run.revision) || run.revision < 0 ||
      run.recovered_by !== undefined && (!/^[A-Za-z0-9_.:-]{1,160}$/.test(run.recovered_by?.run_id || "") ||
        run.recovered_by.run_id === run.run_id || run.error?.code !== "collection_failed" || run.records?.length !== 0 || ACTIVE.has(run.state)) ||
      !Array.isArray(run.records) || !run.counts || run.records.some((record) =>
        typeof record.request_id !== "string" || !record.request_id || !STATES.includes(record.state) ||
        record.review !== undefined && (!Number.isInteger(record.review) || record.review < 0) ||
        record.recovered !== undefined && typeof record.recovered !== "boolean" ||
        record.recovered_by !== undefined && (record.recovered !== true ||
          !/^[A-Za-z0-9_.:-]{1,160}$/.test(record.recovered_by?.run_id || "") ||
          typeof record.recovered_by?.request_id !== "string" || !record.recovered_by.request_id || record.recovered_by.request_id.length > 256) ||
        !validItems(record.added_items, record.added, true) || !validItems(record.review_items, record.review || 0)) ||
      run.updated_tasks !== undefined && (!Array.isArray(run.updated_tasks) || run.updated_tasks.some(task =>
        typeof task.task_id !== "string" || typeof task.label !== "string" || task.course != null && typeof task.course !== "string" ||
        task.changed_fields !== undefined && (!Array.isArray(task.changed_fields) || task.changed_fields.some(field => !Object.hasOwn(UPDATE_FIELDS, field)))))) {
    throw new Error("导入服务版本不匹配，请刷新或更新服务。");
  }
  const expected = Object.fromEntries(STATES.map((state) => [state, run.records.filter((record) => record.state === state).length]));
  expected.total = run.records.length;
  expected.skipped = run.skipped;
  expected.added = run.records.reduce((total, record) => total + record.added, 0);
  if (run.counts.review !== undefined) expected.review = run.records.reduce((total, record) => total + (record.review || 0), 0);
  if (run.counts.updated !== undefined) expected.updated = run.updated_tasks?.length || 0;
  if (new Set(run.records.map((record) => record.request_id)).size !== run.records.length ||
      Object.entries(expected).some(([key, count]) => !Number.isInteger(count) || count < 0 || run.counts[key] !== count)) {
    throw new Error("导入进度暂时无法读取，请刷新重试。");
  }
  return run;
}

function checkLast(value) {
  if (value == null) return null;
  if (!/^[A-Za-z0-9_.:-]{1,160}$/.test(value.run_id || "") || !Object.hasOwn(LABELS, value.state) || ACTIVE.has(value.state) ||
      !Number.isFinite(Date.parse(value.updated_at)) || typeof value.changed !== "boolean")
    throw new Error("导入进度暂时无法读取，请刷新重试。");
  return value;
}

/** Durable teaching import; the server performs recognition and task creation. */
export function createSourceSyncUI(host) {
  const esc = host.escapeHtml || escape;
  const setTimer = host.setTimer || globalThis.setTimeout;
  const clearTimer = host.clearTimer || globalThis.clearTimeout;
  let runs = [], loaded = false, loading = false, writing = false, refreshing = false, visible = false;
  let error = null, timer = null, generation = 0, readSequence = 0, refreshSequence = 0;
  let account = host.accountVersion(), readController = null, writeController = null;
  let renderedWhileLoading = false;
  let pendingOperation = null, consumed = null, showHistory = true, focusedRun = null, actionInFlight = null;
  let locatedRun = null, linkedRuns = new Map(), locateController = null;
  let recoveryHighlight = null;
  const categories = new Map(), selectedProblems = new Map();
  let lastCheck = null, pendingManualRun = null, dismissQuietToast = null;
  const active = () => runs.some((run) => ACTIVE.has(run.state));
  const stamp = () => ({ generation, account: host.accountVersion() });
  const current = (value) => value.generation === generation && value.account === host.accountVersion() && host.isAuthenticated() && !host.isDemo();
  const redraw = () => host.render();

  function clearRecoveryHighlight() {
    if (!recoveryHighlight) return;
    recoveryHighlight = null;
    host.clearImportResultHighlight?.();
  }
  function cancelRecoveryNavigation() {
    locateController?.abort(); locateController = null;
  }
  function dismissRecoveryHighlight() {
    clearRecoveryHighlight();
    cancelRecoveryNavigation();
  }

  function clearPoll() {
    if (timer !== null) clearTimer(timer);
    timer = null;
  }
  function cancelRead() {
    readSequence++;
    if (loading) { refreshSequence++; refreshing = false; }
    readController?.abort();
    readController = null; loading = false;
    clearPoll();
  }
  function reset() {
    dismissRecoveryHighlight();
    generation++; refreshSequence++;
    cancelRead(); writeController?.abort(); writeController = null;
    account = host.accountVersion();
    runs = []; loaded = writing = refreshing = false;
    error = null; pendingOperation = consumed = focusedRun = actionInFlight = null;
    locatedRun = null; linkedRuns.clear();
    // History has its own page now, so it starts expanded there.
    showHistory = true; categories.clear(); selectedProblems.clear();
    lastCheck = null; clearCompletionNotice();
  }
  function syncAccount() { if (account !== host.accountVersion()) reset(); }
  function isBusy() { syncAccount(); if (loading) renderedWhileLoading = true; return loading || writing || refreshing || active(); }
  // Only the first progress read is needed to discover an already running import.
  function blocksStart() { syncAccount(); return writing || active() || (!loaded && loading); }
  function isRunning() { syncAccount(); return writing || active(); }
  function progressLabel() {
    syncAccount();
    const run = runs.find(run => ACTIVE.has(run.state));
    if (!run) return writing ? actionInFlight === "stop" ? "正在停止导入…" : "正在启动识别…" : "";
    const counts = run.counts, done = counts.total - counts.queued - counts.running;
    return LABELS[run.state] + (counts.total ? `，已处理 ${done} / ${counts.total} 条通知` : "") +
      (counts.skipped ? `，另跳过 ${counts.skipped} 条` : "");
  }
  function canStop() { syncAccount(); return active() && !writing; }
  function ownsRequest(id) { syncAccount(); return runs.some((run) => run.records.some((record) => record.request_id === id)); }
  function allowed() {
    syncAccount();
    if (host.isDemo()) error = { message: "示例预览不发送导入请求，请登录后操作。" };
    else if (!host.isAuthenticated()) error = { message: "请先登录后导入。" };
    else return true;
    redraw(); return false;
  }
  function report(cause, fallback) {
    const formatted = host.describeError?.(cause) || describeUserError(cause, "teaching_sync");
    if (formatted?.message && formatted.kind !== "unknown") return formatted;
    if (/^(导入服务版本不匹配|导入进度暂时无法读取)/.test(cause?.message || "")) return { message: cause.message, details: "" };
    return formatted?.diagnostic_id ? formatted : { message: fallback, details: "" };
  }
  function errorMarkup(value, context) {
    return userErrorMarkup(value, "teaching_sync", context);
  }
  function poll() {
    clearPoll();
    if (!visible || loading || writing || refreshing || !current(stamp())) return;
    timer = setTimer(() => {
      timer = null;
      if (host.isImportBusy()) { poll(); return; }
      return load();
    }, active() || !loaded ? 2000 : 30000);
    timer?.unref?.();
  }
  function latestAttempts() {
    const latest = new Map();
    // The server orders attempts newest first; timestamps may tie.
    for (const run of runs) for (const record of run.records) {
      if (!latest.has(record.request_id)) latest.set(record.request_id, { run, record });
    }
    return latest;
  }
  function acceptList(incoming) {
    const previous = new Map(runs.map((run) => [run.run_id, run]));
    runs = incoming.map((run) => {
      const saved = previous.get(run.run_id);
      return saved && saved.revision > run.revision ? saved : run;
    });
    loaded = true;
  }
  function acceptRun(run) {
    const index = runs.findIndex((item) => item.run_id === run.run_id);
    if (index < 0) runs = [run, ...runs].slice(0, 20);
    else if (runs[index].revision <= run.revision) runs = runs.map((item, at) => at === index ? run : item);
    loaded = true;
  }
  function clearCompletionNotice() {
    pendingManualRun = null;
    dismissQuietToast?.();
    dismissQuietToast = null;
  }
  function notifyQuiet() {
    if (!pendingManualRun || active()) return;
    const run = runs.find(item => item.run_id === pendingManualRun);
    // Quiet runs drop out of history. Only their own final receipt confirms completion.
    const receipt = run || (lastCheck?.run_id === pendingManualRun ? lastCheck : null);
    if (!receipt) return;
    const id = pendingManualRun;
    pendingManualRun = null;
    if (receipt.state !== "succeeded" || (run ? usefulRun(run) : receipt.changed)) return;
    if (focusedRun === id) focusedRun = null;
    dismissQuietToast = host.toast?.("已检查，没有新内容");
  }
  async function changed(valid) {
    // Queue/worker progress updates the controls, but only persisted outcomes
    // can change the workspace or the candidate history consumed by onChanged.
    const fingerprint = JSON.stringify(runs.map(run => ACTIVE.has(run.state)
      ? [run.run_id, run.updated_tasks, run.records.filter(record =>
        record.state !== "queued" && record.state !== "running" || usefulRecord(record))]
      : run));
    if (!valid() || fingerprint === consumed) return true;
    if (!runs.length && consumed === null) { consumed = fingerprint; return true; }
    const sequence = ++refreshSequence;
    refreshing = true;
    try {
      const refreshed = await host.onChanged(valid);
      if (!valid()) return false;
      if (refreshed === null) return false;
      if (refreshed === false) throw new Error("refresh incomplete");
      consumed = fingerprint;
      return true;
    } catch {
      if (valid()) error = { message: "导入结果已保存，刷新失败，请刷新进度重试。" };
      return false;
    } finally { if (sequence === refreshSequence) refreshing = false; }
  }
  async function load() {
    if (!allowed() || writing || loading) return false;
    if (host.isImportBusy()) { poll(); return false; }
    clearPoll();
    const value = stamp(), sequence = ++readSequence, controller = new AbortController();
    const valid = () => current(value) && sequence === readSequence;
    const previous = JSON.stringify([runs, lastCheck]), wasLoaded = loaded, hadError = Boolean(error);
    readController = controller; loading = true; renderedWhileLoading = false; error = null;
    try {
      const response = await host.api(API, undefined, "GET", { signal: controller.signal });
      if (!valid()) return false;
      if (response?.contract_version !== VERSION || !Array.isArray(response.runs) || response.runs.length > 20) throw new Error("导入服务版本不匹配，请刷新或更新服务。");
      lastCheck = checkLast(response.last_check);
      const wasActive = active();
      acceptList(response.runs.map(checkRun));
      if (pendingOperation) {
        const confirmed = runs.find(run => run.operation_id === pendingOperation.id);
        if (confirmed) {
          pendingManualRun = confirmed.run_id;
          pendingOperation = null;
        }
      }
      const running = runs.find(run => ACTIVE.has(run.state));
      if (running && running.run_id !== pendingManualRun) clearCompletionNotice();
      focusedRun = running?.run_id || focusedRun;
      const focused = runs.find(run => run.run_id === focusedRun);
      // A quiet scheduled run may finish entirely between polls and only update last_check.
      if (focused && !ACTIVE.has(focused.state) && lastCheck && lastCheck.run_id !== focused.run_id &&
          Date.parse(lastCheck.updated_at) > Date.parse(focused.updated_at)) focusedRun = null;
      if (!wasLoaded || wasActive !== active()) redraw();
      const refreshed = await changed(valid);
      if (valid() && refreshed) notifyQuiet();
      return refreshed;
    } catch (cause) {
      if (valid()) error = report(cause, "暂时无法读取导入进度，后台可能仍在运行，请刷新重试。");
      return false;
    } finally {
      if (valid()) {
        loading = false; readController = null;
        if (renderedWhileLoading || error || hadError || !wasLoaded || previous !== JSON.stringify([runs, lastCheck])) redraw();
        poll();
      }
    }
  }
  async function act(action, id = null, selection = null) {
    if (!allowed() || writing) return false;
    const blocked = action === "start" ? blocksStart() : isBusy();
    if (action !== "stop" && (blocked || host.isImportBusy())) {
      error = { message: "请先等待当前导入完成，再继续操作。" }; redraw(); return false;
    }
    let selected = selection;
    if (action !== "start") {
      const run = runs.find((item) => item.run_id === id);
      if (!run) return false;
      if (action === "stop" && !ACTIVE.has(run.state)) return false;
      if (["retry", "recover"].includes(action)) {
        const latest = latestAttempts();
        const eligible = run.records.filter((record) => latest.get(record.request_id)?.run === run && (action === "recover" ? recoverable(record) : retryable(record)));
        selected = selection ? eligible.filter((record) => selection.includes(record.request_id)).map((record) => record.request_id) : eligible.map((record) => record.request_id);
        if (!selected.length || selection && selected.length !== selection.length) return false;
      }
    }
    cancelRead();
    const value = stamp(), controller = new AbortController();
    const signature = JSON.stringify([action, id, selected ? [...selected].sort() : null]);
    if (action !== "stop" && pendingOperation?.signature !== signature) pendingOperation = { signature, id: newId() };
    const body = action === "stop" ? { contract_version: VERSION } : {
      contract_version: VERSION, operation_id: pendingOperation.id, consent: true,
      ...(action === "start" ? { sources: ["teaching_web"] } : { request_ids: selected }),
    };
    writeController = controller; writing = true; error = null; actionInFlight = action;
    if (action !== "stop") {
      clearCompletionNotice();
      focusedRun = null;
    }
    redraw();
    let requested = false;
    try {
      if (action !== "stop") {
        await host.flushStore();
        if (!current(value)) return false;
      }
      requested = true;
      const run = await host.api(action === "start" ? API : API + "/" + encodeURIComponent(id) + "/" + action, body, "POST", { signal: controller.signal });
      if (!current(value)) return false;
      acceptRun(checkRun(run));
      focusedRun = run.run_id;
      if (action !== "stop") {
        pendingManualRun = run.run_id;
        pendingOperation = null;
      }
      const refreshed = await changed(() => current(value));
      if (current(value) && refreshed) notifyQuiet();
      return current(value);
    } catch (cause) {
      if (current(value)) error = !requested && action !== "stop"
        ? { message: "任务修改尚未保存，请先处理保存问题再导入。" }
        : report(cause, action === "stop" ? "停止导入未完成，请刷新进度后重试。" : "导入请求暂时未能确认，请刷新进度或重试。");
      return false;
    } finally {
      if (current(value)) { writing = false; actionInFlight = null; writeController = null; redraw(); poll(); }
    }
  }
  const start = () => act("start");
  function stop() {
    syncAccount();
    const run = runs.find(run => ACTIVE.has(run.state));
    return run ? act("stop", run.run_id) : Promise.resolve(true);
  }
  function recoveryPlan(run, latest = latestAttempts()) {
    const records = run.records.filter(record => latest.get(record.request_id)?.run === run && recoverable(record));
    return { records, whole: !run.recovered_by && !run.records.length && Boolean(run.error || ["stopped", "interrupted"].includes(run.state)) };
  }
  function recover(id, request = null) {
    syncAccount();
    const run = runs.find(item => item.run_id === id);
    if (!run || ACTIVE.has(run.state)) return Promise.resolve(false);
    const plan = recoveryPlan(run), selected = request ? plan.records.filter(record => record.request_id === request) : plan.records;
    if (selected.length) return act(selected.some(needsCollection) ? "recover" : "retry", id, selected.map(record => record.request_id));
    return !request && plan.whole ? start() : Promise.resolve(false);
  }
  function guidance(record) {
    if (needsCollection(record)) return "处理时会重新获取这条教学网页面。";
    if (record.error?.code === "model_configuration" || record.error?.code === "agent_unavailable" && !record.error.retryable) return "请修复模型配置后重新获取来源。";
    if (["cancelled", "interrupted"].includes(record.state)) return "已保存内容保留，可继续处理。";
    if (record.error?.code === "agent_timeout") return "识别超时，可稍后重试。";
    return retryable(record) ? "识别暂时失败，可重试。" : "请检查服务后重新获取来源。";
  }
  function problemsFor(run) {
    const problems = run.records.filter(record => unresolved(record) || record.recovered), failure = runError(run);
    if (failure && !problems.some(record => record.error?.code === failure.code && record.error?.message === failure.message))
      problems.push({ label: "本轮导入", error: failure, state: "failed", recovered: Boolean(run.recovered_by), recovered_by: run.recovered_by });
    return problems;
  }
  async function locateRecovery(run, index) {
    const record = problemsFor(run)[index], link = record?.recovered_by;
    if (!record?.recovered || !link || locateController) return;
    const value = stamp(), controller = new AbortController();
    const valid = () => current(value) && !controller.signal.aborted && locateController === controller;
    locateController = controller;
    try {
      const state = host.getState?.() || {};
      const tasks = [...(state.tasks || []), ...(state.trash || []), ...(host.getCancelledTasks?.() || [])];
      const targets = new Map(), highlights = new Map(), visited = new Set();
      let missingRelated = false;
      async function visit(reference, optional = false) {
        if (!valid()) return;
        const identity = JSON.stringify([reference.run_id, reference.request_id || null]);
        if (visited.has(identity)) return;
        visited.add(identity);
        let target = targets.get(reference.run_id) || runs.find(item => item.run_id === reference.run_id) || linkedRuns.get(reference.run_id);
        // Whole-run navigation needs the original receipt: the compact history
        // projection can hide errors that recovered in several later batches.
        if (!target || !reference.request_id && !targets.has(reference.run_id)) {
          const listed = target;
          try {
            target = checkRun(await host.api(`${API}/${encodeURIComponent(reference.run_id)}`, undefined, "GET", { signal: controller.signal }));
          } catch (cause) {
            // Quiet no-task recovery receipts expire independently of saved
            // results. Keep the other related batches navigable in that case.
            if (optional && cause?.status === 404) { missingRelated = true; return; }
            throw cause;
          }
          // Legacy recovery links may exist only in the read-only history
          // projection. Keep them while using the full receipt's hidden records.
          if (listed && listed.revision >= target.revision) target = { ...target,
            records: target.records.map(record => {
              const projected = listed.records.find(item => item.request_id === record.request_id);
              return projected?.recovered_by && !record.recovered_by
                ? { ...record, recovered: true, recovered_by: projected.recovered_by } : record;
            }) };
        }
        if (!valid()) return;
        if (target.run_id !== reference.run_id || ACTIVE.has(target.state)) throw new Error("recovery unavailable");
        targets.set(target.run_id, target);
        const source = reference.request_id ? target.records.find(item => item.request_id === reference.request_id) : null;
        if (source && source.state !== "succeeded" && !source.recovered_by) throw new Error("recovery unavailable");
        const related = reference.request_id ? {
          added: source?.added_items || [], review: source?.review_items || [],
          updated: (target.updated_tasks || []).filter(item => tasks.some(task => task.id === item.task_id &&
            task.recognitionHistory?.some(event => event.requestId === reference.request_id))),
        } : Object.fromEntries(["added", "review", "updated"].map(key => [key, resultItems(target, key).items]));
        const highlight = highlights.get(target.run_id) || { categories: new Map(), emptySource: false };
        for (const category of ["added", "review", "updated"]) {
          const key = category === "updated" ? "task_id" : "candidate_id";
          const keys = highlight.categories.get(category) || new Set();
          related[category].forEach(item => keys.add(item[key]));
          if (keys.size) highlight.categories.set(category, keys);
        }
        highlight.emptySource ||= Boolean(reference.request_id && !source);
        highlights.set(target.run_id, highlight);
        if (reference.request_id) {
          if (source?.recovered_by) await visit(source.recovered_by, true);
        } else {
          if (target.recovered_by) await visit(target.recovered_by, true);
          for (const record of target.records) if (record.recovered_by) await visit(record.recovered_by, true);
        }
      }
      await visit(link);
      if (!valid()) return;
      clearRecoveryHighlight();
      recoveryHighlight = highlights;
      linkedRuns = targets; showHistory = true;
      for (const [id, highlight] of highlights) {
        const first = highlight.categories.keys().next().value;
        if (first) categories.set(id, first);
        else categories.delete(id);
      }
      const ordered = [...runs, ...[...targets.values()].filter(target => !runs.some(run => run.run_id === target.run_id))]
        .filter(target => targets.has(target.run_id))
        .sort((a, b) => (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0));
      // Reveal the first related batch, keeping its title and categories above
      // the highlighted results visible even on Safari and narrow screens.
      const currentTarget = currentRun();
      const first = currentTarget && highlights.get(currentTarget.run_id)?.categories.size ? currentTarget
        : ordered.find(target => highlights.get(target.run_id).categories.size) || ordered[0];
      locatedRun = first.run_id;
      redraw();
      host.revealImportResult?.(`sync-run-${locatedRun}`);
      if (missingRelated) host.toast?.("部分恢复记录已无法查看，已保存的任务不受影响");
    } catch (cause) {
      if (valid()) host.toast?.(cause?.status === 404 ? "对应的恢复记录已无法查看，已保存的任务不受影响" : "暂时无法找到对应的恢复记录，请稍后重试");
    } finally { if (locateController === controller) locateController = null; }
  }
  function resultItems(run, category) {
    if (category === "updated") return { items: run.updated_tasks || [], missing: 0 };
    if (category === "error") return { items: problemsFor(run), missing: 0 };
    const field = category === "added" ? "added_items" : "review_items";
    let missing = 0;
    const items = run.records.flatMap(record => {
      if (!record[field]) missing += record[category] || 0;
      return record[field] || [];
    });
    return { items, missing };
  }
  function problemMarkup(record, run, latest) {
    const newest = record.request_id && latest.get(record.request_id);
    const superseded = newest && newest.run !== run;
    const recovered = record.recovered || superseded && newest.record.state === "succeeded";
    const blocked = isBusy() || host.isImportBusy();
    const formatted = report(record.error, guidance(record));
    const status = recovered ? "后续已恢复。" : superseded ? `后续${RECORD_LABELS[newest.record.state]}。` : null;
    return `<div class="sync-problem" role="region" aria-label="${esc(record.label)}的处理情况"><strong>${esc(record.label)}</strong>${status ? `<p class="status-note">${esc(status)}</p>` : errorMarkup(formatted, JSON.stringify(["source-sync", run.run_id, record.request_id]))}${!status && !ACTIVE.has(run.state) && recoverable(record) && record.request_id ? `<button class="btn quiet" type="button" data-source-sync-action="recover" data-source-sync-run="${esc(run.run_id)}" data-source-sync-request="${esc(record.request_id)}" ${blocked ? "disabled" : ""}>处理本条</button>` : ""}</div>`;
  }
  function resultMarkup(run, category, latest) {
    const { items, missing } = resultItems(run, category);
    const list = items.map((item, index) => {
      const action = category === "error" ? "problem" : category === "review" ? "open-history-item" : "open-task";
      const identity = category === "error" ? String(index) : category === "review" ? item.candidate_id : item.task_id || item.candidate_id;
      const changes = category === "updated" ? [...new Set((item.changed_fields || []).map(field => UPDATE_FIELDS[field]))].join("、") : "";
      const note = changes ? `${changes}已更新` : "";
      const status = importResultStatus(item, category, host);
      const title = [item.label, item.course, status.label, note].filter(Boolean).join(" · ");
      const link = category === "error" && item.recovered && item.recovered_by;
      const recoveryLabel = link?.request_id ? "查看成功批次" : "查看后续采集批次";
      const highlighted = recoveryHighlight?.get(run.run_id)?.categories.get(category)?.has(
        category === "updated" ? item.task_id : item.candidate_id);
      return `<li ${link ? 'class="sync-result-entry"' : ""}><button id="sync-item-${esc(run.run_id)}-${category}-${index}" class="sync-result-name" ${highlighted ? 'data-source-sync-highlight aria-description="对应的恢复结果"' : ""} type="button" data-source-sync-action="${action}" data-source-sync-run="${esc(run.run_id)}" data-source-sync-item="${esc(identity || "")}" title="${esc(title)}" ${category === "error" ? `aria-expanded="${selectedProblems.get(run.run_id) === (item.request_id || "run")}" aria-controls="sync-problem-${esc(run.run_id)}"` : ""}>${importTypeMarkup(status)}<span class="sync-result-title">${esc(item.label)}</span>${link ? "" : importStatusMarkup(status)}${note ? `<small class="sync-item-changes">${esc(note)}</small>` : ""}</button>${link ? `<button type="button" class="sync-recovery-link" data-source-sync-action="locate-recovery" data-source-sync-run="${esc(run.run_id)}" data-source-sync-item="${index}" aria-label="${esc(item.label)}：已恢复，${recoveryLabel}" title="${recoveryLabel}">已恢复</button>` : ""}</li>`;
    }).join("");
    const selected = items.find(item => (item.request_id || "run") === selectedProblems.get(run.run_id));
    return `<div id="sync-results-${esc(run.run_id)}-${category}" class="sync-results" role="region" aria-label="${{added:"新增",review:"历史记录",updated:"修改",error:"错误"}[category]}内容">${list ? `<ul class="sync-result-list">${list}</ul>` : ""}${missing ? `<p class="status-note">${missing} 项旧记录未保存具体名称。</p>` : ""}${category === "error" ? `<div id="sync-problem-${esc(run.run_id)}">${selected ? problemMarkup(selected, run, latest) : ""}</div>` : ""}</div>`;
  }
  function runMarkup(run, latest, compact = false) {
    const counts = run.counts;
    const plan = recoveryPlan(run, latest);
    const blocked = isBusy() || host.isImportBusy();
    const collections = Object.fromEntries(["added", "review", "updated", "error"].map(key => [key, resultItems(run, key).items]));
    const groups = importCategorySummaries(collections, counts);
    const selected = categories.get(run.run_id);
    const category = groups.some(group => group.key === selected) ? selected : null;
    const highlight = recoveryHighlight?.get(run.run_id);
    const expanded = key => category === key || Boolean(highlight?.categories.has(key));
    const summary = groups.map(({ key, label, count, unit, tone, description }) => `<button id="sync-category-${esc(run.run_id)}-${key}" class="sync-category sync-category-${tone}" type="button" data-source-sync-action="category" data-source-sync-run="${esc(run.run_id)}" data-source-sync-category="${key}" aria-expanded="${expanded(key)}" aria-controls="sync-results-${esc(run.run_id)}-${key}" title="${esc(description)}" aria-description="${esc(description)}">${label} ${count} ${unit}</button>`).join("");
    const running = ACTIVE.has(run.state);
    if (compact && running && !groups.length) return "";
    const actions = !ACTIVE.has(run.state) && (plan.records.length || plan.whole) ? `<button class="btn quiet" type="button" data-source-sync-action="recover" data-source-sync-run="${esc(run.run_id)}" ${blocked ? "disabled" : ""}>处理未完成${plan.records.length ? ` · ${plan.records.length}` : ""}</button>` : "";
    const recoveryNote = highlight?.emptySource && !highlight.categories.size
      ? "这条来源已处理完成，没有新增任务或通知。"
      : locatedRun === run.run_id && !groups.length ? (run.state === "succeeded" ? "这次处理已完成，没有新增任务或通知。" : LABELS[run.state]) : "";
    return `<article id="sync-run-${esc(run.run_id)}" tabindex="-1" aria-label="${esc(LABELS[run.state])}批次" class="sync-run ${compact ? "sync-run-current" : ""}"><div class="sync-run-heading" ${highlight && !highlight.categories.size ? 'data-source-sync-highlight' : ""}><div class="sync-run-status">${!running ? `<strong role="status">${esc(LABELS[run.state])}</strong>` : ""}${summary ? `<div class="sync-categories" role="group" aria-label="查看本轮导入结果">${summary}</div>` : ""}</div>${actions ? `<div class="candidate-actions">${actions}</div>` : ""}</div>${recoveryNote ? `<p class="status-note">${recoveryNote}</p>` : ""}${groups.map(({ key }) => expanded(key) ? resultMarkup(run, key, latest) : `<div id="sync-results-${esc(run.run_id)}-${key}" hidden></div>`).join("")}</article>`;
  }
  function currentRun() {
    return runs.find(run => ACTIVE.has(run.state)) || runs.find(run => run.run_id === focusedRun && usefulRun(run));
  }
  function resultSummary(run, check) {
    const parts = [];
    if (run) {
      if (run.counts.added) parts.push(`新增 ${run.counts.added} 项`);
      if (run.counts.updated) parts.push(`修改 ${run.counts.updated} 项`);
      const failed = problemsFor(run).filter(item => !item.recovered);
      if (failed.length) {
        const item = failed[0];
        const message = item.error ? describeUserError(item.error, "teaching_sync").message : RECORD_LABELS[item.state];
        const label = item.request_id ? `${failed.length} 条${failed.every(row => row.state === "failed") ? "失败" : "未完成"}` : "未完成";
        parts.push(`${label}，${message}`);
      } else if (run.recovered_by) parts.push("后续已恢复");
    }
    const skipped = run?.skipped ?? check?.skipped;
    if (skipped) parts.push(`跳过 ${skipped} 条`);
    return parts.join(" · ") || (check?.state !== "succeeded" ? "查看本次处理情况" : check?.changed ? "有新结果" : "没有新增任务或通知");
  }
  function statusLink(check, latest) {
    const run = runs.find(item => item.run_id === check.run_id);
    const time = new Date(check.updated_at).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
    const label = check.state === "succeeded" && !check.changed && latest ? "无新内容" : LABELS[check.state];
    return `<button type="button" class="import-status-link" data-history-focus="teaching" data-history-target="${esc(check.run_id)}" ${latest ? "data-source-sync-last-check" : ""}><span>上次检查 <time datetime="${esc(check.updated_at)}">${esc(time)}</time> · ${esc(label)}</span><small>${esc(resultSummary(run, check))}</small></button>`;
  }
  async function locateResult(id) {
    syncAccount();
    if (!/^[A-Za-z0-9_.:-]{1,160}$/.test(id) || !allowed()) return false;
    dismissRecoveryHighlight();
    const value = stamp(), controller = new AbortController();
    locateController = controller;
    try {
      const run = runs.find(item => item.run_id === id) ||
        checkRun(await host.api(`${API}/${encodeURIComponent(id)}`, undefined, "GET", { signal: controller.signal }));
      if (!current(value) || locateController !== controller || run.run_id !== id || ACTIVE.has(run.state)) return false;
      linkedRuns.set(id, run);
      focusedRun = null;
      locatedRun = id;
      const issues = problemsFor(run), first = issues.find(item => !item.recovered) || issues[0];
      const category = first ? "error" : ["added", "updated", "review"].find(key => run.counts[key]);
      categories.set(id, category);
      if (first) selectedProblems.set(id, first.request_id || "run");
      return true;
    } finally {
      if (locateController === controller) locateController = null;
    }
  }
  function releaseResult(id) {
    if (locatedRun !== id || recoveryHighlight) return;
    locatedRun = null;
    linkedRuns.delete(id);
  }
  function renderProgress({ history = false, scheduleBusy = false } = {}) {
    syncAccount();
    if (host.isDemo() || !host.isAuthenticated()) return "";
    const run = currentRun(), starting = scheduleBusy || ["start", "retry", "recover"].includes(actionInFlight);
    if (!run && !error && !starting && !lastCheck) return "";
    const completed = run && !ACTIVE.has(run.state) ? run : !run && !starting ? lastCheck : null;
    const checked = !history && completed ? statusLink(completed, !run) : "";
    const content = `${errorMarkup(error)}${error ? `<button class="btn quiet" type="button" data-source-sync-action="refresh" ${loading || writing || refreshing ? "disabled" : ""}>刷新进度</button>` : ""}${checked}${run ? runMarkup(run, latestAttempts(), true) : ""}`;
    return content ? `<div class="teaching-progress" data-source-sync-progress aria-label="教学网导入结果">${content}</div>` : "";
  }
  // Teaching runs for the import history page, newest first; that page groups them by source.
  function historyEntries() {
    syncAccount();
    if (host.isDemo() || !host.isAuthenticated()) return [];
    const current = currentRun(), latest = latestAttempts();
    const available = [...runs, ...[...linkedRuns.values()].filter(linked => !runs.some(run => run.run_id === linked.run_id))];
    return available.filter(run => run !== current && (usefulRun(run) || run.run_id === locatedRun || recoveryHighlight?.has(run.run_id)))
      .map(run => ({
        id: run.run_id, time: run.created_at, render: () => runMarkup(run, latest),
        error: problemsFor(run).some(record => !record.recovered),
        pinned: recoveryHighlight?.has(run.run_id) || run.run_id === locatedRun,
      }));
  }
  function renderHistory(entries = []) {
    syncAccount();
    if (host.isDemo() || !host.isAuthenticated()) return "";
    const current = currentRun(), latest = latestAttempts();
    const available = [...runs, ...[...linkedRuns.values()].filter(linked => !runs.some(run => run.run_id === linked.run_id))];
    const historyRuns = available.filter(run => run !== current && (usefulRun(run) || run.run_id === locatedRun || recoveryHighlight?.has(run.run_id)));
    const all = entries.concat(historyRuns.map(run => ({
      id: run.run_id, time: run.created_at, render: () => runMarkup(run, latest),
    }))).sort((a, b) => (Date.parse(b.time) || 0) - (Date.parse(a.time) || 0));
    const required = all.filter(entry => recoveryHighlight?.has(entry.id) || entry.id === locatedRun);
    const ordinary = all.filter(entry => !required.includes(entry)).slice(0, Math.max(0, 20 - required.length));
    const history = all.filter(entry => required.includes(entry) || ordinary.includes(entry));
    if (!history.length) return "";
    return `<details class="import-history" data-sync-disclosure-open="${showHistory}" data-source-sync-history ${showHistory ? "open" : ""}><summary>历史导入 · ${history.length}</summary><button type="button" class="btn quiet" data-import-action="refresh">刷新</button>${history.map(entry => entry.render()).join("")}</details>`;
  }
  async function click(button) {
    const data = button?.dataset, action = data?.sourceSyncAction;
    if (!action) return false;
    cancelRecoveryNavigation();
    if (["category", "problem", "locate-recovery", "recover", "retry"].includes(action)) clearRecoveryHighlight();
    if (["category", "problem", "open-task", "open-history-item", "locate-recovery"].includes(action)) {
      syncAccount();
      const run = runs.find(item => item.run_id === data.sourceSyncRun) || linkedRuns.get(data.sourceSyncRun);
      if (!run) return true;
      if (action === "locate-recovery") {
        const index = Number(data.sourceSyncItem);
        if (Number.isInteger(index) && index >= 0) await locateRecovery(run, index);
      } else if (action === "category") {
        const category = data.sourceSyncCategory;
        if (!["added", "review", "updated", "error"].includes(category) || !resultItems(run, category).items.length && !resultItems(run, category).missing) return true;
        categories.set(run.run_id, categories.get(run.run_id) === category ? null : category);
        selectedProblems.delete(run.run_id);
        redraw();
      } else if (action === "problem") {
        const index = Number(data.sourceSyncItem);
        const record = problemsFor(run)[index];
        if (!record) return true;
        const identity = record.request_id || "run";
        selectedProblems.set(run.run_id, selectedProblems.get(run.run_id) === identity ? null : identity);
        redraw();
      } else if (action === "open-task") {
        const item = [...resultItems(run, "added").items, ...(run.updated_tasks || [])].find(item =>
          (item.task_id || item.candidate_id) === data.sourceSyncItem);
        const status = item && importResultStatus(item, "added", host);
        if (status?.taskId) host.openTask?.(status.taskId);
        else host.toast?.(status?.message || "这条任务或通知已无法查看");
      } else {
        const item = resultItems(run, "review").items.find(item => item.candidate_id === data.sourceSyncItem);
        if (item) await host.openHistoryItem?.(item.candidate_id);
      }
      return true;
    }
    if (action === "refresh") await load();
    else if (action === "recover") await recover(data.sourceSyncRun, data.sourceSyncRequest);
    else if (action === "retry") await act(action, data.sourceSyncRun, data.sourceSyncRequest ? [data.sourceSyncRequest] : null);
    return true;
  }
  function toggle(event) {
    const target = event.target;
    if (target?.isConnected === false) return false;
    if (target?.dataset?.sourceSyncHistory !== undefined) {
      showHistory = target.open;
      if (!showHistory) dismissRecoveryHighlight();
      return true;
    }
    return false;
  }
  function setVisible(value) {
    syncAccount();
    const next = Boolean(value), entering = next && !visible;
    visible = next;
    if (!visible) { dismissRecoveryHighlight(); cancelRead(); return; }
    if (entering) { focusedRun = null; return load(); }
    if (!loaded && !loading && !writing && !error) return load();
    poll();
  }
  return { renderProgress, renderHistory, historyEntries, locateResult, releaseResult, click, toggle, reset, load, start, stop, canStop, isBusy, blocksStart, clearCompletionNotice, isRunning, progressLabel, ownsRequest, setVisible, cancelRecoveryNavigation, dismissRecoveryHighlight };
}
