import { describeUserError, userErrorMarkup } from "./user-errors.js";
import { mountReprocessing } from "./reprocessing-ui.js";
import { mountSubmissions } from "./submissions-ui.js";
import {
  api,
  session,
  accountVersion,
  flushStore,
  acceptStoredCandidates,
  readStoredCandidates,
} from "./team-store.js";
import { renderPageHeading } from "./page-layout.js";
import { canRetryMaterial } from "./quick-import-data.js";
import { failureSources } from "./import-evidence.js";
import { createPublicSourcesUI } from "./public-sources-ui.js";
import { createIgnoredMail } from "./ignored-mail.js";
import { createMailUI } from "./mail-ui.js";
import { batchKind, buildSections, renderSections, focusKeys } from "./import-history-view.js";
import { createSourceSyncUI } from "./source-sync-ui.js";
import { createSyncScheduleUI } from "./source-schedule-ui.js";
import { importResultStatus, importStatusMarkup, importTypeMarkup, importCategorySummaries } from "./import-result-status.js";

export function buildRecognitionRequest(request) {
  if (!request || typeof request !== "object")
    throw new Error("导入记录暂时无法读取，请刷新结果后重试");
  if (["teaching-workspace/0.1", "teaching-run/0.1", "0.4"].includes(request.contract_version)) {
    if (typeof request.request_id !== "string" || !request.request_id.trim() || request.request_id.length > 256)
      throw new Error("教学网导入记录缺少识别编号，请重新采集");
    return {contract_version:"teaching-run/0.1",request_id:request.request_id};
  }
  if (request.contract_version === "0.2") return request;
  throw new Error("采集记录格式暂不受支持，请更新服务后重新采集");
}

export const describeImportError = describeUserError;

const incomplete = (batch) =>
  (batch.result?.errors || []).some(
    (error) => error.code === "incomplete_source",
  );

function batchErrorReport(batch, inputId) {
  const reports = (batch.result?.errors || []).filter(error => !inputId || error.input_id == null || error.input_id === inputId).map(describeImportError);
  return reports.find(report=>report.kind!=="unknown") || {
    kind:"recognition_failed",message:"部分通知识别失败，可重试识别。",details:"",
  };
}

export function createImportUI(host) {
  const esc = host.escapeHtml;
  const formIsOpen = (form) => form?.isConnected !== false && form?.closest?.("dialog")?.open !== false;
  let batches = [],
    credentials = null,
    loaded = false,
    loading = false,
    busy = false,
    stopping = false,
    error = "",
    notice = "",
    progress = "",
    controller = null,
    revision = 0,
    batchesRevision = 0;
  let batchesRead = null, historyError = '', historyJobs = [], publicImports = [], publicFailed = false;
  const historyOpen = new Map(), historyShown = new Map();
  let historyAccountsAsked = '', historyTarget = null;
  let credentialsLoading = false, credentialsLoaded = false, credentialsError = null, credentialsRead = null, credentialsRevision = 0;
  const candidatesById = new Map();
  const historyCategories = new Map(), historyProblems = new Map();
  const jobLabels = { queued: '等待识别', recognizing: '正在识别', success: '识别完成',
    partial_success: '部分完成', no_tasks: '未识别出任务', failed: '识别失败', stopped: '已停止', interrupted: '识别中断' };
  async function readHistory() {
    // Public activity imports are optional: a server without that list still shows the rest.
    const [next, text, pub] = await Promise.all([api('/api/recognition/batches'), api('/api/recognition/text-jobs'),
      api('/api/sources/public/imports').catch(cause => cause.status === 404 ? { imports: [] } : null)]);
    if (!Array.isArray(next) || !Array.isArray(text.jobs)) throw new Error('导入结果暂时无法读取');
    return { batches: next, jobs: text.jobs, publicFailed: !Array.isArray(pub?.imports), publicImports: Array.isArray(pub?.imports) ? pub.imports : [] };
  }
  function acceptHistory(next) {
    acceptBatches(next.batches);
    historyJobs = next.jobs;
    publicImports = next.publicImports || [];
    publicFailed = next.publicFailed;
    void recovery.load();
  }
  const current = () => ({ epoch: accountVersion(), revision });
  const valid = (stamp) =>
    stamp.epoch === accountVersion() && stamp.revision === revision;
  function acceptBatches(next) {
    if (!Array.isArray(next)) throw new Error("导入结果暂时无法读取");
    acceptStoredCandidates(next.flatMap(batch => batch.items || []));
    candidatesById.clear();
    for (const batch of next) for (const item of batch.items || []) {
      if (!candidatesById.has(item.id)) candidatesById.set(item.id, { ...item, batch });
    }
    batches = next;
    batchesRevision++;
    historyError = '';
  }
  const refresh = () => host.render();
  const demo = () => Boolean(host.isDemo?.());
  async function refreshResults(isCurrent = () => true) {
    const stamp = current(), previousBatchesRevision = batchesRevision;
    const superseded = () => busy || previousBatchesRevision !== batchesRevision;
    if (superseded()) return null;
    await flushStore();
    if (!valid(stamp) || !isCurrent()) return false;
    const [tasks, history] = await Promise.allSettled([
      host.refreshSyncTasks ? host.refreshSyncTasks(() => valid(stamp) && isCurrent()) : host.refresh(),
      readHistory(),
    ]);
    if (!valid(stamp) || !isCurrent()) return false;
    if (superseded()) return null;
    if (tasks.status === "rejected") throw tasks.reason;
    if (history.status === "rejected") throw history.reason;
    acceptHistory(history.value); loaded = true;
    refresh();
    void host.onRecognitionResults?.();
    return true;
  }
  const source = () => host.getImportSource?.() || "teaching";
  const publicSources = createPublicSourcesUI({
    ...host, isDemo: demo, isVisible: () => source() === "public" && (host.isImportVisible?.() ?? true),
  });
  const mail = createMailUI({
    ...host, isDemo: demo, isVisible: () => source() === "mail" && (host.isImportVisible?.() ?? true),
  });
  const sourceSync = createSourceSyncUI({
    ...host, api, flushStore, accountVersion, isDemo: demo,
    describeError: describeImportError,
    isAuthenticated: () => Boolean(session.user && !session.changing),
    isImportBusy: () => busy,
    render: refresh,
    onChanged: refreshResults,
    getCandidate: id => itemById(id),
    openHistoryItem(id) {
      const status = importResultStatus({ candidate_id: id }, "review", { ...host, getCandidate: itemById });
      if (status.taskId) host.openTask?.(status.taskId);
      else host.toast(status.message);
    },
  });
  let teachingStarts = 0;
  const syncBlocked = () => busy || credentialsLoading || stopping || sourceSync.blocksStart();
  const syncOwnsBatch = batch => batch?.sourceSyncManaged === true || sourceSync.ownsRequest(batch?.request?.request_id);
  const schedule = createSyncScheduleUI({
    ...host, isDemo: demo, isConnected: () => Boolean(credentials?.configured),
    isBusy: syncBlocked,
    isRunning: () => sourceSync.isRunning(),
    getProgressLabel: () => sourceSync.progressLabel(),
    canStop: () => sourceSync.canStop(),
    isStopping: () => stopping,
    onStarting: sourceSync.clearCompletionNotice,
    start: async () => {
      const started = await sourceSync.start();
      if (started) {
        teachingStarts++;
        host.onTeachingStarted?.();
      }
      return started;
    },
  });
  // Background teaching runs own their start/stop controls, not the whole import page.
  const historyBusy = () => loading || busy;
  const credentialsBlocked = () => busy || credentialsLoading || stopping || sourceSync.isBusy() || schedule.isBusy();
  const allowed = () => {
    if (demo()) {
      host.toast("示例预览暂不发送，请登录后导入");
      return false;
    }
    if (!session.user || session.changing) {
      host.toast("请先登录后导入");
      return false;
    }
    return true;
  };
  // A mail item left out of a trial or check can still be added later (R106), without new recognition.
  function addableStatus(group, status) {
    return group.kind === "mail" && status.label === "已忽略" ? { ...status, label: "已忽略 · 点击加入", addable: true } : status;
  }
  const recovery = createIgnoredMail({ api, esc, render: refresh, add: addIgnored, busy: historyBusy });
  async function addIgnored(candidate) {
    if (!candidate || candidate.state !== "ignored" || historyBusy() || !allowed()) return;
    const title = candidate.candidate?.title || "这一项";
    const stamp = current();
    if (!await host.confirm?.({ title: "加入任务？", message: `把「${title}」加入任务清单。会沿用当时识别的类型和时间，不会重新识别。`, confirmLabel: "加入" })) return;
    if (!valid(stamp) || historyBusy() || !allowed()) return;
    busy = true; error = ""; refresh();
    try {
      await flushStore();
      if (!valid(stamp)) return;
      const next = await api(`/api/recognition/candidates/${encodeURIComponent(candidate.id)}/resolve`, { action: "reopen", version: candidate.version });
      if (!valid(stamp)) return;
      acceptBatches(next.batches);
      void recovery.load();
      try {
        await host.refresh?.();
        if (valid(stamp)) host.toast("已加入任务");
      } catch {
        if (valid(stamp)) host.toast("已加入任务，清单暂时无法更新。请刷新页面查看。");
      }
    } catch (cause) {
      if (!valid(stamp)) return;
      if (cause.status === 409) {
        host.toast("这项记录已经变化，正在刷新");
        await refreshHistory().catch(() => {});
      } else host.toast("暂时无法加入任务，请刷新记录后重试");
    } finally {
      if (valid(stamp)) { busy = false; refresh(); }
    }
  }
  function itemById(id) {
    const item = candidatesById.get(id);
    return item && readStoredCandidates([item])[0];
  }
  function errorMarkup(value, action = "teaching_sync", context) {
    return userErrorMarkup(value, action, context);
  }
  function reset() {
    revision++;
    controller?.abort();
    controller = null;
    batches = [];
    historyJobs = [];
    publicImports = []; publicFailed = false;
    historyOpen.clear(); historyShown.clear(); historyAccountsAsked = "";
    recovery.reset();
    candidatesById.clear();
    historyError = '';
    batchesRead = null;
    credentials = null;
    credentialsLoading = credentialsLoaded = false;
    credentialsError = credentialsRead = null;
    credentialsRevision++;
    loaded = false;
    loading = false;
    busy = false;
    stopping = false;
    error = "";
    notice = "";
    progress = "";
    sourceSync.reset(); schedule.reset(); publicSources.reset(); mail.reset();
    historyCategories.clear(); historyProblems.clear();
    historyTarget = null; historyAccountsAsked = ""; historyOpen.clear(); historyShown.clear(); publicImports = [];
  }
  globalThis.window?.addEventListener("niuma:account-reset", reset);
  globalThis.window?.addEventListener("niuma:review-store", () => {
    if (!session.user || session.changing) return;
    if (host.onWorkspaceChange) host.onWorkspaceChange();
    else refresh();
  });
  globalThis.window?.addEventListener('niuma:bulk-saved', event => {
    if (Array.isArray(event.detail?.batches)) {
      acceptBatches(event.detail.batches);
      refresh();
    } else if (event.detail && event.detail.historyChanged !== false) {
      void refreshHistory().catch(() => {});
    }
  });
  async function refreshHistory() {
    if (!session.user || session.changing || demo()) return;
    const stamp = current(), expectedRevision = ++batchesRevision;
    historyError = '';
    try {
      const next = await readHistory();
      if (!valid(stamp)) throw new Error('账号已切换，请重新操作');
      if (expectedRevision === batchesRevision) acceptHistory(next);
    } catch (error) {
      if (valid(stamp) && expectedRevision === batchesRevision) historyError = error;
      throw error;
    } finally {
      if (valid(stamp)) refresh();
    }
  }
  function loadHistory() {
    if (batchesRead) return batchesRead;
    if (busy || !session.user || session.changing || demo()) return Promise.resolve();
    const stamp = current(), previousBatchesRevision = batchesRevision;
    loading = true;
    historyError = '';
    refresh();
    const pending = (async () => {
      try {
        const next = await readHistory();
        if (valid(stamp) && previousBatchesRevision === batchesRevision && !busy) acceptHistory(next);
      } catch (cause) {
        if (valid(stamp) && previousBatchesRevision === batchesRevision) historyError = cause;
      } finally {
        if (valid(stamp)) {
          loading = false; loaded = true;
          refresh();
        }
      }
    })();
    batchesRead = pending;
    pending.finally(() => { if (batchesRead === pending) batchesRead = null; });
    return pending;
  }
  function loadCredentials(force = false) {
    if (credentialsRead) return credentialsRead;
    if (!session.user || session.changing || demo()) return Promise.resolve(false);
    if (credentialsLoaded && !force) return Promise.resolve(true);
    const stamp = current(), version = credentialsRevision;
    credentialsLoading = true;
    credentialsError = null;
    refresh();
    const pending = (async () => {
      try {
        const next = await api('/api/sources/credentials');
        if (!valid(stamp) || version !== credentialsRevision) return false;
        credentials = next;
        credentialsLoaded = true;
        return true;
      } catch (cause) {
        if (valid(stamp) && version === credentialsRevision) credentialsError = cause;
        return false;
      } finally {
        if (valid(stamp) && version === credentialsRevision) { credentialsLoading = false; refresh(); }
      }
    })();
    credentialsRead = pending;
    pending.finally(() => { if (credentialsRead === pending) credentialsRead = null; });
    return pending;
  }
  async function load() {
    if (busy || !session.user || session.changing || demo()) return;
    if (source() === "public") return publicSources.load();
    if (source() === "mail") return mail.load();
    if (source() === "teaching") {
      void loadCredentials();
      return schedule.load();
    }
    await loadHistory();
  }
  function teachingPanel() {
    const connected = credentials?.configured;
    return `<section class="teaching-source"><div class="teaching-import"><div class="teaching-account"><h2>账号连接</h2><div class="teaching-connection"><span class="status-note">${credentialsLoading ? "正在读取连接…" : connected ? "已连接 " + esc(credentials.username) : "连接账号，获取课程作业与通知"}</span>${connected ? `<button class="btn quiet" type="button" data-import-action="credentials" ${credentialsBlocked() ? "disabled" : ""}>管理连接</button>` : ""}</div></div>${schedule.render()}</div>${credentialsError ? `<div class="teaching-connection-error">${errorMarkup(credentialsError, 'teaching_sync')}<button class="btn quiet" type="button" data-import-action="refresh-credentials">重试读取连接</button></div>` : ''}${sourceSync.renderProgress({ scheduleBusy: schedule.isBusy() })}${connected && !demo() ? '<button type="button" class="btn quiet" data-import-action="submissions">作业与提交状态</button>' : ""}</section>`;
  }
  function independentHistory() {
    const groups = new Map(), tasks = host.getState().tasks || [];
    for (const batch of batches) {
      // File imports (0.3.1) belong under 文本与文件 like pasted text.
      if (syncOwnsBatch(batch)) continue;
      const id = batch.importId || batch.request.request_id;
      if (!groups.has(id)) groups.set(id, { id, batches: [], time: batch.importedAt || batch.request.records?.[0]?.collected_at,
        kind: batchKind(batch), mail: batch.importMail || null });
      groups.get(id).batches.push(batch);
    }
    for (const job of historyJobs) {
      if (!groups.has(job.request_id)) groups.set(job.request_id, { id: job.request_id, batches: [], time: job.created_at, kind: "text" });
      groups.get(job.request_id).job = job;
    }
    // Build the joins once, keeping task order and the first matching receipt.
    const byStorage = new Map(), byRequest = new Map();
    for (const group of groups.values()) {
      group.known = new Set(group.batches.flatMap(batch => (batch.items || []).map(item => item.id)));
      group.extra = [];
      for (const batch of group.batches) byRequest.set(batch.request.request_id, group);
    }
    for (const task of tasks) {
      const matches = new Map();
      for (const event of task.recognitionHistory || []) {
        if (!byStorage.has(event.storageId)) byStorage.set(event.storageId, { task, event });
        const group = byRequest.get(event.requestId);
        if (group && !group.known.has(event.storageId))
          matches.set(group, matches.get(group) || event.action === "create");
      }
      for (const [group, created] of matches) group.extra.push({ task, created });
    }
    return [...groups.values()].map(group => {
      const receipts = group.batches.flatMap(batch => batch.items || []);
      const added = [], updated = [];
      for (const item of receipts.filter(item => item.state === "applied")) {
        const { task, event } = byStorage.get(item.id) || {};
        const category = event && event.action !== "create" ? updated : added;
        category.push({ label: item.candidate.title, candidate_id: item.id, task_id: task?.id });
      }
      for (const { task, created } of group.extra) {
        (created ? added : updated).push({ label: task.title, task_id: task.id });
      }
      const review = group.batches.flatMap(batch => (batch.items || []).filter(item => item.state === "ignored")
        .map(item => ({ label: item.candidate.title, candidate_id: item.id })));
      const problems = group.batches.filter(batch => ["failed", "partial_success"].includes(batch.result?.status)).flatMap(batch => {
        const sources = failureSources(batch);
        return (sources.length ? sources : [{ label: "本次识别", input_id: "batch" }]).map(item => ({ ...item, batch }));
      });
      if (['failed', 'partial_success'].includes(group.job?.state) && group.job.error) {
        problems.splice(0, problems.length, { label: '文本导入', input_id: group.job.error.input_id || 'job',
          batch: { request: { request_id: group.id }, result: { errors: [group.job.error] } } });
      }
      return { ...group, added, review, updated, problems };
    }).filter(group => group.job || group.kind === "mail" || group.id === historyTarget?.id || group.added.length || group.review.length || group.updated.length || group.problems.length);
  }
  function retryBatches(group) {
    // Mail and text jobs own their retries. Material retries require a separate job ID.
    if (group.job || group.kind === "mail") return [];
    return group.batches.filter(batch => batch.request.contract_version !== "0.3.1" &&
      ["failed", "partial_success"].includes(batch.result?.status) && !incomplete(batch));
  }
  function independentBatchMarkup(group) {
    const collections = { added: group.added, review: group.review, updated: group.updated, error: group.problems };
    // History links all applied sources, including ones folded into an existing task.
    const addedLabel = group.kind === "mail" && mail.findReceipt(group.mail?.accountId, group.id)?.added !== group.added.length
      ? "新增与合并" : "新增";
    const labels = { added: addedLabel, review: "历史记录", updated: "修改", error: "错误" };
    const selected = historyCategories.get(group.id), category = collections[selected]?.length ? selected : null;
    const token = encodeURIComponent(group.id), region = `import-batch-${token}`;
    const summary = importCategorySummaries(collections).map(({ key, count, unit, tone, description }) =>
      `<button id="${esc(region)}-${key}" class="sync-category sync-category-${tone}" type="button" data-import-history-category="${key}" data-import-history-batch="${esc(group.id)}" aria-expanded="${category === key}" aria-controls="${esc(region)}" title="${esc(description)}" aria-description="${esc(description)}">${labels[key]} ${count} ${unit}</button>`).join("");
    const items = collections[category] || [];
    const names = items.map((item, index) => {
      const status = addableStatus(group, importResultStatus(item, category, { ...host, getCandidate: itemById }));
      return `<li><button id="${esc(region)}-${category}-${index}" class="sync-result-name" type="button" data-import-history-item="${index}" data-import-history-batch="${esc(group.id)}" title="${esc([item.label,item.course,status.label].filter(Boolean).join(" · "))}" ${category === "error" ? `aria-expanded="${historyProblems.get(group.id) === index}"` : ""}>${importTypeMarkup(status)}<span class="sync-result-title">${esc(item.label)}</span>${importStatusMarkup(status)}</button></li>`;
    }).join("");
    const problem = category === "error" ? items[historyProblems.get(group.id)] : null;
    const detail = problem ? `<div class="sync-problem" role="region" aria-label="${esc(problem.label)}的处理情况"><strong>${esc(problem.label)}</strong>${errorMarkup(batchErrorReport(problem.batch, problem.input_id), "teaching_sync", JSON.stringify(["recognition",problem.batch.request.request_id,problem.input_id]))}${problem.links ? `<p class="status-note">${problem.links}</p>` : ""}</div>` : "";
    const retry = retryBatches(group);
    const quickFile = group.problems.some(({ batch }) => batch.request.contract_version === "0.3.1" &&
      batch.request.request_id.startsWith("quick-add:") && canRetryMaterial(batch.result) &&
      host.canRetryQuickFile?.(batch.request.request_id) !== false);
    const fileHint = quickFile
      ? '<p class="status-note">如果这次文件导入的失败提示还在，可到<button type="button" class="mail-link" data-nav="all">全部任务</button>点「重试」。</p>'
      : "";
    const results = group.added.length || group.review.length || group.updated.length;
    const statusLabel = group.job ? jobLabels[group.job.state] : group.batches.every(batch => batch.result?.status === 'no_tasks') ? '未识别出任务' : null;
    const archive = !group.job || !["queued", "recognizing"].includes(group.job.state)
      ? `<button class="btn quiet" type="button" data-import-history-archive="${esc(group.id)}" ${historyBusy() ? "disabled" : ""}>归档本次导入</button>` : "";
    return `<article class="sync-run" data-import-history-batch-entry="${esc(group.id)}"><div class="sync-run-heading"><div class="sync-run-status"><strong role="status">${esc(statusLabel || (group.problems.length ? results ? "部分完成" : "导入未完成" : "导入完成"))}</strong><div class="sync-categories" role="group" aria-label="查看本轮导入结果">${summary}</div></div>${archive || retry.length ? `<div class="candidate-actions">${archive}${retry.length ? `<button class="btn quiet" type="button" data-import-history-retry="${esc(group.id)}" ${historyBusy() ? "disabled" : ""}>处理未完成</button>` : ""}</div>` : ""}</div><div id="${esc(region)}" class="sync-results" role="region" aria-label="${labels[category] || "导入"}内容" ${category ? "" : "hidden"}>${names ? `<ul class="sync-result-list">${names}</ul>` : ""}${detail}</div>${fileHint}</article>`;
  }
  function renderTeaching() {
    if (session.user && !session.changing && !demo() && !credentialsLoaded && !credentialsLoading && !credentialsError)
      queueMicrotask(() => loadCredentials());
    return `<section class="import-input">${teachingPanel()}
        ${busy && progress ? `<div class="import-progress" role="status"><span class="status-note">${esc(progress)}</span><button class="btn quiet" type="button" data-import-action="stop">停止导入</button></div>` : ""}
        ${errorMarkup(error)}${notice && !busy ? `<p class="status-note" role="status">${esc(notice)}</p>` : ""}
      </section>`;
  }
  function publicImportMarkup(record, tasks) {
    const items = (record.added || []).map((item, index) => {
      const live = tasks.has(item.task_id);
      return `<li><button class="sync-result-name" type="button" data-import-history-public="${esc(item.task_id || "")}" ${live ? "" : 'aria-disabled="true"'}><span class="sync-result-title">${esc(item.title)}</span>${live ? "" : '<small class="sync-item-changes">已删除</small>'}</button></li>`;
    }).join("");
    return `<article class="sync-run"><div class="sync-run-heading"><div class="sync-run-status"><strong role="status">加入 ${(record.added || []).length} 项活动</strong></div></div>${items ? `<ul class="sync-result-list">${items}</ul>` : ""}</article>`;
  }
  // Opens the history page at one source, or one mailbox ("mail:<accountId>").
  function clearHistoryTarget() {
    if (!historyTarget) return;
    if (historyTarget.focus === "teaching") sourceSync.releaseResult(historyTarget.id);
    historyTarget = null;
    host.clearImportResultHighlight?.();
  }
  async function locateHistory(focus, id) {
    if (!id || !session.user || session.changing || demo() || source() !== "history") return false;
    clearHistoryTarget();
    const stamp = current(), account = focus.startsWith("mail:") ? focus.slice(5) : null;
    const target = { id, focus, account, receipt: account ? mail.findReceipt(account, id) : null };
    historyTarget = target;
    const live = () => historyTarget === target && valid(stamp) && source() === "history" && (host.isImportVisible?.() ?? true);
    const missing = () => {
      if (live()) {
        clearHistoryTarget();
        refresh();
        host.toast("这次导入记录已无法查看，已保存的任务不受影响");
      }
      return false;
    };
    try {
      const sharedRead = Boolean(batchesRead);
      const [teaching] = await Promise.all([focus === "teaching" ? sourceSync.locateResult(id) : true, loadHistory()]);
      if (!live()) return false;
      if (historyError) { clearHistoryTarget(); return false; }
      if (!teaching) return missing();
      if (focus !== "teaching" && target.receipt?.listed !== false) {
        const findGroup = () => independentHistory().find(group =>
          (account ? group.kind === "mail" && group.mail?.accountId === account : group.kind === "text") &&
          (group.id === id || !account && group.batches.some(batch => batch.request.request_id === id)));
        let group = findGroup();
        // An already pending read may have started before the import committed.
        // Only re-read on a miss, once, and never fall back to a different run.
        if (!group && sharedRead) {
          await loadHistory();
          if (!live()) return false;
          if (historyError) { clearHistoryTarget(); return false; }
          group = findGroup();
        }
        if (!group) return missing();
        target.id = group.id;
        const category = group.problems.length ? "error" : ["added", "updated", "review"].find(key => group[key].length);
        historyCategories.set(group.id, category);
        if (category === "error") historyProblems.set(group.id, 0);
      }
      for (const key of focusKeys(focus)) historyOpen.set(key, true);
      target.ready = true;
      refresh();
      const reveal = () => { if (live()) host.revealImportResult?.("history-target"); };
      if (globalThis.requestAnimationFrame) requestAnimationFrame(reveal);
      else reveal();
      return true;
    } catch (cause) {
      if (cause?.status === 404) return missing();
      if (live()) {
        clearHistoryTarget();
        host.toast("暂时无法读取这次导入记录，请稍后重试");
      }
      return false;
    }
  }
  function focusHistory(focus) {
    clearHistoryTarget();
    for (const key of focusKeys(focus)) historyOpen.set(key, true);
    if (focus) globalThis.requestAnimationFrame?.(() => globalThis.document?.querySelector(`[data-history-group="${CSS.escape(focusKeys(focus).at(-1) || "")}"]`)?.scrollIntoView({ block: "start" }));
  }
  // Every import is listed here, grouped by source: teaching site, mailboxes, text and files, public activities.
  function renderHistoryPage() {
    if (session.user && !demo() && !loaded && !loading && !busy) queueMicrotask(load);
    let publicTaskIds;
    const entries = demo() ? [] : [
      ...independentHistory().map(group => ({ id: group.id, time: group.time, kind: group.kind, mail: group.mail,
        error: group.problems.length > 0, render: () => independentBatchMarkup(group) })),
      ...sourceSync.historyEntries().map(entry => ({ ...entry, kind: "teaching" })),
      ...publicImports.map(record => ({ id: record.import_id, time: record.imported_at, kind: "public", label: record.source_label,
        render: () => publicImportMarkup(record, publicTaskIds ??= new Set((host.getState().tasks || []).map(task => task.id))) })),
    ];
    const target = historyTarget?.ready ? historyTarget : null;
    if (target) {
      const receipt = target.receipt;
      if (receipt?.listed === false) {
        entries.push({ id: target.id, time: receipt.imported_at, kind: "mail", error: Boolean(receipt.error_code),
          mail: { accountId: target.account, address: receipt.address, run: receipt.run },
          render: () => `<article class="sync-run"><strong>${receipt.error_code ? "检查未完成" : "检查完成"}</strong><p class="status-note">${esc(receipt.summary)}</p></article>` });
      }
      const row = entries.find(entry => entry.id === target.id && (target.account
        ? entry.kind === "mail" && entry.mail?.accountId === target.account : entry.kind === target.focus));
      if (row) {
        row.pinned = row.selected = true;
        if (receipt?.listed && receipt.error_code) {
          const render = row.render;
          row.render = () => `<p class="status-note">${esc(receipt.summary)}</p>${render()}`;
        }
      }
    }
    const mailAccounts = demo() ? [] : mail.boundAccounts();
    // Ask once per account: a failed read leaves the section as it is rather than retrying on every render.
    if (mailAccounts === null && session.user && !session.changing && historyAccountsAsked !== session.user.id) {
      historyAccountsAsked = session.user.id;
      queueMicrotask(() => mail.ensureAccounts());
    }
    if (session.user && !session.changing && !credentialsLoaded && !credentialsLoading && !credentialsError) queueMicrotask(() => loadCredentials());
    const bound = { teaching: Boolean(credentials?.configured), mail: mailAccounts || [] };
    // Empty sections only once the history was read, so a failed read never looks like "no records".
    const list = session.user && !demo() && (loaded || entries.length) && !historyError ? `<div class="import-history-sources">${renderSections(buildSections(entries, bound), { esc, open: historyOpen, shown: historyShown, recovery: recovery.markup, publicFailed })}</div>` : "";
    const empty = !list && !historyError && !loading
      ? '<div class="empty-panel" role="status"><p class="empty-title">还没有导入记录</p><p class="empty-copy">同步教学网、绑定邮箱、粘贴文本或上传文件、导入公开活动后，每次的结果都会按来源记录在这里。</p></div>' : "";
    return `<section class="import-input">${sourceSync.renderProgress({ history: true })}${list}${empty}</section>
      ${historyError ? errorMarkup(historyError) + '<button type="button" class="btn quiet" data-import-action="retry-history">重试读取导入历史</button>' : ""}`;
  }
  const TITLES = { teaching: "教学网", public: "公开活动", mail: "邮箱", history: "导入记录" };
  const INTROS = {
    teaching: "连接教学网账号后，课程作业与通知会自动整理进任务清单。",
    public: "获取学校公开讲座与活动，识别后的活动会加入任务清单。",
    mail: "绑定邮箱后，每小时自动从新邮件中提取任务与通知，无关邮件会被过滤。",
    history: "每次导入的结果，按来源分开：教学网、邮箱、文本与文件、公开活动。",
  };
  function render() {
    const view = TITLES[source()] ? source() : "teaching";
    const actions = !session.user || demo() ? ""
      : view === "history" ? '<button type="button" class="btn quiet" data-import-action="refresh">刷新</button><button type="button" class="btn quiet" data-import-action="reprocessing">重新识别已保存来源</button>'
      : `<button type="button" class="btn quiet" data-nav="history:${view}">查看导入记录</button>`;
    // Import sources are settings: the page always offers the way back.
    const navigation = `<button type="button" class="btn quiet page-back" data-nav="settings">${host.icon("chevron", "flip")}设置</button>`;
    return `${(host.renderPageHeading || renderPageHeading)({ title: TITLES[view], actions, navigation, escapeHtml: esc })}<div class="page-reading">
      <p class="page-intro">${INTROS[view]}</p>
      ${view === "public" ? publicSources.render() : view === "mail" ? mail.render() : view === "history" ? renderHistoryPage() : renderTeaching()}
    </div>`;
  }
  function dialogHeader(title) {
    return `<header class="dialog-header"><h2>${esc(title)}</h2><button class="icon-button" type="button" data-import-action="close" aria-label="关闭">${host.icon("close")}</button></header>`;
  }
  function openCredentials() {
    host.openDialog(
      `<form data-import-form="credentials">${dialogHeader("连接教学网")}<label class="field">教学网账号<input name="username" required maxlength="200" autocomplete="username" value="${esc(credentials?.username || "")}"></label><label class="field">教学网密码<input name="password" type="password" required maxlength="200" autocomplete="current-password"></label><div class="error" data-import-error hidden></div><div class="dialog-actions"><button class="btn primary" type="submit">保存连接</button>${credentials?.configured ? '<button class="btn quiet" type="button" data-import-action="remove-credentials">移除连接</button>' : ""}</div></form>`,
    );
  }
  function formError(form, message) {
    const report = message ? describeUserError(message) : null;
    const node = form.querySelector("[data-import-error]");
    if (node) {
      node.textContent = report?.message || "";
      node.innerHTML = userErrorMarkup(report, "teaching_sync");
      node.hidden = !report;
    }
  }
  function lockForm(form, lock) {
    form.querySelectorAll("input,textarea,select,button").forEach((field) => {
      if (field.dataset.errorFeedback) return;
      if (lock) {
        field.dataset.wasDisabled = String(field.disabled);
        field.disabled = true;
      } else {
        field.disabled = field.dataset.wasDisabled === "true";
        delete field.dataset.wasDisabled;
      }
    });
  }
  async function sync() {
    if (stopping || !allowed()) return;
    if (sourceSync.canStop()) {
      const stamp = current();
      stopping = true;
      refresh();
      try {
        await schedule.stop();
        if (valid(stamp)) await sourceSync.stop();
      } finally {
        if (valid(stamp)) { stopping = false; refresh(); }
      }
      return;
    }
    if (syncBlocked()) return;
    if (!credentials?.configured) { openCredentials(); return; }
    await schedule.start();
  }
  async function retryBatch(batch) {
    if (historyBusy() || !allowed() || !batch || syncOwnsBatch(batch) || !["failed", "partial_success"].includes(batch.result?.status) || incomplete(batch)) return;
    const stamp = current();
    busy = true;
    error = "";
    notice = "";
    progress = "正在重试识别…";
    controller = new AbortController();
    refresh();
    try {
      const next = await api("/api/recognition/retry", buildRecognitionRequest(batch.request), "POST",
        { signal: controller.signal, timeoutMs: 280000 });
      if (!valid(stamp)) return;
      acceptBatches(next);
      await host.refresh();
      if (!valid(stamp)) return;
      const retried = next.find(item => item.request?.request_id === batch.request.request_id);
      const failed = ["failed", "partial_success"].includes(retried?.result?.status);
      notice = controller.signal.aborted ? "已停止导入，后台已开始的识别可能继续，可刷新查看结果。" :
        failed ? "仍有内容识别失败，请查看具体原因；成功结果已保留。" :
        "识别结果已更新";
    } catch (e) {
      if (valid(stamp))
        error = controller?.signal.aborted
          ? "已停止导入，后台已开始的识别可能继续，可刷新查看结果。"
          : describeImportError(e);
    } finally {
      if (valid(stamp)) {
        busy = false;
        controller = null;
        progress = "";
        refresh();
      }
    }
  }
  async function click(button) {
    const d = button.dataset;
    if (d.importAction === "reprocessing") {
      if (!allowed()) return true;
      host.openDialog(`${dialogHeader("重新识别已保存来源")}<div id="reprocessing-panel">
        <p class="status-note">使用已保存的内容重新识别。已确认的任务和人工决定会保留。</p>
        <div data-reprocess-sources></div><p class="status-note" data-reprocess-status role="status"></p>
        <section data-reprocess-history></section></div>`);
      await mountReprocessing(document.getElementById("reprocessing-panel"), { escapeHtml: esc, refreshResults });
      return true;
    }
    if (d.importAction === "submissions") {
      if (!allowed()) return true;
      host.openDialog(`${dialogHeader("作业与提交状态")}<div id="teaching-submissions"></div>`);
      await mountSubmissions(document.getElementById("teaching-submissions"), { escapeHtml: esc, refreshResults });
      return true;
    }
    if (d.publicAction) { if (allowed()) await publicSources.click(button); return true; }
    if (d.mailAction) { if (allowed() || d.mailAction === "close") await mail.click(button); return true; }
    if (d.sourceSyncAction) {
      if (allowed()) await sourceSync.click(button);
      return true;
    }
    if (d.syncScheduleAction) return schedule.click(button);
    if (d.mailRecovery) { if (allowed()) await recovery.click(d); return true; }
    if (d.historyMore) {
      historyShown.set(d.historyMore, (historyShown.get(d.historyMore) || 10) + 20);
      refresh(); return true;
    }
    if (d.importHistoryPublic !== undefined) {
      const task = (host.getState().tasks || []).find(item => item.id === d.importHistoryPublic);
      if (task) host.openTask?.(task.id); else host.toast("这项活动已经删除");
      return true;
    }
    if (d.importHistoryArchive) {
      if (historyBusy() || !allowed()) return true;
      const stamp = current();
      const group = independentHistory().find(item => item.id === d.importHistoryArchive);
      if (!group || ["queued", "recognizing"].includes(group.job?.state)) return true;
      const ids = group.batches.map(batch => batch.request.request_id);
      if (group.job && !ids.includes(group.job.request_id)) ids.push(group.job.request_id);
      if (!ids.length || !await host.confirm?.({ title: "归档本次导入？", message: "待核对的结果将标记为已忽略，已保存的任务仍然保留。", confirmLabel: "归档" })) return true;
      if (!valid(stamp) || historyBusy() || !allowed()) return true;
      busy = true;
      error = "";
      refresh();
      try {
        await flushStore();
        if (!valid(stamp)) return true;
        const next = await api("/api/recognition/imports/archive", { request_ids: ids });
        if (!valid(stamp)) return true;
        if (historyTarget?.id === group.id) clearHistoryTarget();
        acceptBatches(next);
        historyJobs = historyJobs.filter(job => !ids.includes(job.request_id));
        if (group.kind === "mail") void recovery.load();
        host.toast("本次导入已归档");
      } catch (cause) {
        if (valid(stamp)) error = describeImportError(cause);
      } finally {
        if (valid(stamp)) { busy = false; refresh(); }
      }
      return true;
    }
    if (d.importHistoryCategory || d.importHistoryItem !== undefined || d.importHistoryRetry) {
      if (!allowed()) return true;
      const group = independentHistory().find(item => item.id === (d.importHistoryBatch || d.importHistoryRetry));
      if (!group) return true;
      if (d.importHistoryRetry) {
        const stamp = current();
        for (const batch of retryBatches(group)) {
          if (!valid(stamp)) break;
          await retryBatch(batch);
        }
      } else if (d.importHistoryCategory) {
        if (!["added", "review", "updated", "error"].includes(d.importHistoryCategory)) return true;
        sourceSync.dismissRecoveryHighlight();
        historyCategories.set(group.id, historyCategories.get(group.id) === d.importHistoryCategory ? null : d.importHistoryCategory);
        historyProblems.delete(group.id); refresh();
      } else {
        const category = historyCategories.get(group.id), index = Number(d.importHistoryItem);
        if (!Number.isInteger(index) || index < 0) return true;
        const item = (category === "error" ? group.problems : group[category])?.[index];
        if (!item) return true;
        if (category === "error") {
          historyProblems.set(group.id, historyProblems.get(group.id) === index ? null : index); refresh();
        } else {
          const status = addableStatus(group, importResultStatus(item, category, { ...host, getCandidate: itemById }));
          if (status.taskId) host.openTask?.(status.taskId);
          else if (status.addable) await addIgnored(itemById(item.candidate_id));
          else if (status.message) host.toast(status.message);
        }
      }
      return true;
    }
    const action = d.importAction;
    if (!action) return false;
    if (action === 'retry-history') { await loadHistory(); return true; }
    if (action === 'refresh-credentials') {
      if (allowed() && !busy) { await loadCredentials(true); void schedule.load(); }
      return true;
    }
    if (action === "close") {
      if (!busy) {
        host.closeDialog();
      }
      return true;
    }
    if (action === "stop") {
      controller?.abort();
      return true;
    }
    if (action === "refresh") {
      if (allowed()) { await host.refresh(); await load(); await sourceSync.load(); }
      return true;
    }
    if (action === "credentials") {
      if (credentialsBlocked() && !credentialsLoading || !allowed()) return true;
      if (credentials) {
        openCredentials();
        return true;
      }
      // The account dialog can reach this form before the import page is loaded.
      const stamp = current(), label = button.textContent;
      button.disabled = true;
      button.textContent = "正在读取…";
      try {
        const ready = await loadCredentials();
        if (valid(stamp) && formIsOpen(button)) {
          if (!ready) throw credentialsError || new Error('教学网连接暂时无法读取');
          openCredentials();
        }
      } catch (e) {
        if (valid(stamp) && formIsOpen(button)) throw e;
      } finally {
        if (valid(stamp)) {
          button.disabled = false;
          button.textContent = label;
          refresh();
        }
      }
      return true;
    }
    if (action === "sync") {
      await sync();
      return true;
    }
    if (action === "remove-credentials") {
      if (credentialsBlocked() || !allowed()) return true;
      const stamp = current(),
        form = button.closest?.("form");
      busy = true;
      error = "";
      if (form) lockForm(form, true);
      refresh();
      try {
        const result = await api("/api/sources/credentials/remove", {});
        if (valid(stamp)) {
          credentials = result;
          credentialsLoaded = true;
          credentialsError = null;
          credentialsRevision++;
          if (formIsOpen(form)) host.closeDialog();
          host.toast("教学网连接已移除");
          void schedule.load();
        }
      } catch (e) {
        if (valid(stamp)) {
          if (form) formError(form, describeImportError(e));
          else error = describeImportError(e);
        }
      } finally {
        if (valid(stamp)) {
          busy = false;
          if (form) lockForm(form, false);
          refresh();
        }
      }
      return true;
    }
    return false;
  }
  async function submit(form) {
    if (form.dataset.mailForm) return allowed() ? mail.submit(form) : true;
    if (form.dataset.importForm !== "credentials") return false;
    if (credentialsBlocked() || !allowed()) return true;
    const values = Object.fromEntries(new FormData(form));
    const stamp = current();
    busy = true;
    formError(form, "");
    lockForm(form, true);
    refresh();
    try {
      const result = await api("/api/sources/credentials", {
        username: String(values.username || "").trim(),
        password: values.password,
      });
      if (valid(stamp)) {
        credentials = result;
        credentialsLoaded = true;
        credentialsError = null;
        credentialsRevision++;
        if (formIsOpen(form)) host.closeDialog();
        host.toast("教学网已连接");
        void schedule.load();
      }
    } catch (e) {
      if (valid(stamp)) formError(form, describeImportError(e));
    } finally {
      if (valid(stamp)) {
        busy = false;
        lockForm(form, false);
        refresh();
      }
    }
    return true;
  }
  function setVisible(visible) {
    if (!visible || source() !== "history") clearHistoryTarget();
    sourceSync.setVisible(visible && !["public", "mail"].includes(source()));
    publicSources.schedule();
    mail.schedule();
  }
  const input = event => recovery.input(event.target) || publicSources.input(event.target) || mail.input(event.target) || schedule.input(event);
  // Onboarding asks whether the teaching account is connected and can open the connect form directly.
  const teachingConnected = () => credentialsLoaded ? Boolean(credentials?.configured) : null;
  async function connectTeaching() {
    await loadCredentials();
    // The page may still be reading its history; the connect form does not depend on it.
    if (!credentials?.configured && !credentialsLoading && !stopping && allowed()) openCredentials();
  }
  return { render, click, submit, input, reset, load, credentialsBusy: () => credentialsLoading,
    teachingConnected, teachingStarts: () => teachingStarts, ensureCredentials: () => loadCredentials(), connectTeaching,
    mailGuideDone: () => mail.guideDone(), mailPauseAlert: dismissed => mail.pauseAlert(dismissed), mailAccounts: () => mail.boundAccounts(),
    mailTypeChoice: id => mail.typeChoice(id), disableMailType: id => mail.disableType(id), ensureMail: () => mail.ensureAccounts(), connectMail: () => mail.connect(),
    setVisible, cancelRecoveryNavigation: () => sourceSync.cancelRecoveryNavigation(), dismissRecoveryHighlight: () => sourceSync.dismissRecoveryHighlight(), loadSourceSync: () => sourceSync.load(), focusHistory, locateHistory,
    toggle(event) {
      const group = event.target?.dataset?.historyGroup;
      if (group) {
        if (historyOpen.get(group) !== event.target.open && event.target.isConnected !== false) {
          historyOpen.set(group, event.target.open);
          if (group === "mail" && !event.target.open) recovery.reset();
          refresh();
        }
        return true;
      }
      return sourceSync.toggle(event);
    } };
}
