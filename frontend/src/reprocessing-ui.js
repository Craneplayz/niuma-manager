import { accountVersion, api, flushStore, session } from "./team-store.js";
import { newId } from "./id.js";
import { updateDOM } from "./dom-update.js";

const root = "/api/recognition/reprocessing/";
const contract = "reprocessing/0.1";
const active = run => ["queued", "running", "stopping"].includes(run?.state);
const states = {
  queued: "等待处理", running: "正在识别", stopping: "正在停止", succeeded: "识别完成",
  failed: "失败", partial_success: "部分完成", cancelled: "已取消", stopped: "已停止",
  interrupted: "已中断", superseded: "已被新运行替代",
};
const outcomes = { success: "已识别", no_tasks: "无任务", failed: "失败", unknown: "尚无结果" };

export async function mountReprocessing(panel, { escapeHtml: esc, refreshResults }) {
  const epoch = accountVersion();
  const storageKey = "niuma.reprocessing.pending:" + session.user.id;
  const current = () => epoch === accountVersion() && panel.isConnected && panel.closest("dialog")?.open;
  const sources = panel.querySelector("[data-reprocess-sources]");
  const history = panel.querySelector("[data-reprocess-history]");
  const status = panel.querySelector("[data-reprocess-status]");
  const accounts = new Map(), runs = new Map(), selected = new Set();
  let accountId, runId, sourceCursor, runCursor, ready = false, busy = false, timeout, pending;
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey));
    if (saved?.contract_version === contract && Array.isArray(saved.input_ids)) pending = saved;
  } catch {
    // Storage availability is checked before sending a new submission.
  }
  if (pending) {
    accountId = pending.source_account_id;
    for (const id of pending.input_ids) selected.add(id);
  }

  function clearSubmission() {
    sessionStorage.removeItem(storageKey);
    pending = null;
  }

  function acceptSubmission(run) {
    runs.set(run.run_id, run);
    runId = run.run_id;
    clearSubmission();
    selected.clear();
    if (!accounts.has(accountId)) accountId = accounts.keys().next().value;
  }

  function announce(message = "") {
    status.textContent = message;
  }

  function renderSources() {
    const account = accounts.get(accountId);
    const disabled = busy || pending ? "disabled" : "";
    updateDOM(sources, `${account ? `<label class="field">来源<select data-reprocess-account ${disabled}>
      ${[...accounts.values()].map(({ source_account_id: id, label }) =>
        `<option value="${esc(id)}" ${id === accountId ? "selected" : ""}>${esc(label)}</option>`).join("")}</select></label>
      <fieldset class="reprocess-choices" ${disabled}><legend>选取记录</legend>${[...account.records.values()].map((record, index) =>
        `<label for="reprocess-choice-${index}"><input id="reprocess-choice-${index}" type="checkbox" value="${index}"
          ${selected.has(record.input_id) ? "checked" : ""}>${esc(record.label)} <span class="status-note">${esc([record.course_or_project, outcomes[record.result_status]].filter(Boolean).join(" · "))}</span></label>`).join("")}</fieldset>
      <p class="status-note">已选 ${selected.size} 条，最多 100 条</p>` : ready ? "<p>暂无可重新识别的记录。</p>" : ""}
      ${pending ? '<p class="status-note">上次提交未收到回执，可继续确认同一次运行。</p>' : ""}
      <div class="dialog-actions">
        ${sourceCursor ? `<button type="button" class="btn quiet" data-reprocess="sources" ${disabled}>加载更多记录</button>` : ""}
        ${account || pending ? `<button type="button" class="btn primary" data-reprocess="start" ${busy || !selected.size ? "disabled" : ""}>${pending ? "重试提交" : "重新识别所选记录"}</button>` : ""}
      </div>`);
  }

  function renderHistory() {
    const run = runs.get(runId), records = accounts.get(run?.source_account_id)?.records;
    updateDOM(history, `<h3>运行记录</h3>${run ? `<label class="field">查看运行<select data-reprocess-run ${busy ? "disabled" : ""}>
      ${[...runs.values()].map(item => `<option value="${esc(item.run_id)}" ${item.run_id === runId ? "selected" : ""}>${esc(new Date(item.created_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" }))} · ${esc(states[item.state])}</option>`).join("")}</select></label>
      <p role="status">${esc(states[run.state])} · ${run.counts.total - run.counts.queued - run.counts.running}/${run.counts.total} 条已处理</p>
      <ul class="reprocess-records">${run.records.map((record, index) => {
        const decisions = record.decision_summary;
        const summary = [states[record.state], record.outcome === "no_tasks" && "无任务",
          record.old_result_retained && "保留旧结果",
          decisions.preserved > 0 && `保留 ${decisions.preserved} 项原决定`,
          decisions.new_pending > 0 && `新增 ${decisions.new_pending} 项待核对`,
          decisions.unresolved > 0 && `${decisions.unresolved} 项待确认差异`,
          record.error?.message].filter(Boolean).join(" · ");
        return `<li><strong>${esc(records?.get(record.input_id)?.label || `第 ${index + 1} 条`)}</strong><p class="status-note">${esc(summary)}</p></li>`;
      }).join("")}</ul>` : ready ? "<p>暂无运行记录。</p>" : ""}
      <div class="dialog-actions">
        ${runCursor ? `<button type="button" class="btn quiet" data-reprocess="history" ${busy ? "disabled" : ""}>加载更早运行</button>` : ""}
        ${run ? `<button type="button" class="btn quiet" data-reprocess="refresh" ${busy ? "disabled" : ""}>刷新运行</button>` : ""}
        ${run && !active(run) ? `<button type="button" class="btn quiet" data-reprocess="tasks" ${busy ? "disabled" : ""}>刷新任务与待核对</button>` : ""}
        ${active(run) && run.state !== "stopping" ? `<button type="button" class="btn" data-reprocess="stop" ${busy ? "disabled" : ""}>停止本次运行</button>` : ""}
        ${!ready ? `<button type="button" class="btn quiet" data-reprocess="load" ${busy ? "disabled" : ""}>重新读取</button>` : ""}
      </div>`);
  }

  async function loadSources(cursor) {
    const page = await api(root + "sources" + (cursor ? "?cursor=" + encodeURIComponent(cursor) : ""));
    if (!current()) return;
    for (const account of page.accounts) {
      const previous = accounts.get(account.source_account_id);
      const records = new Map(previous?.records);
      for (const row of account.records) records.set(row.input_id, row);
      accounts.set(account.source_account_id, { ...account, records });
    }
    accountId ??= accounts.keys().next().value;
    sourceCursor = page.next_cursor;
  }

  async function loadRuns(cursor) {
    const page = await api(root + "runs" + (cursor ? "?cursor=" + encodeURIComponent(cursor) : ""));
    if (!current()) return;
    for (const run of page.runs) runs.set(run.run_id, run);
    runId ??= runs.keys().next().value;
    runCursor = page.next_cursor;
  }

  async function refreshRun() {
    const previous = runs.get(runId);
    const run = await api(root + "runs/" + encodeURIComponent(runId));
    if (!current()) return;
    runs.set(run.run_id, run);
    if (active(previous) && !active(run)) await refreshTasks();
  }

  async function refreshTasks() {
    if (await refreshResults(current) === null && current())
      announce("导入正在更新，稍后可刷新任务与待核对。");
  }

  function schedule() {
    clearTimeout(timeout);
    if (current() && active(runs.get(runId))) timeout = setTimeout(() => {
      if (current()) void operate(refreshRun);
    }, 2300);
  }

  async function operate(action) {
    if (busy || !current()) return;
    clearTimeout(timeout);
    busy = true;
    announce();
    renderSources();
    renderHistory();
    try {
      await action();
    } catch (error) {
      if (current()) announce(error.message);
    } finally {
      busy = false;
      if (current()) {
        renderSources();
        renderHistory();
        schedule();
      }
    }
  }

  async function load() {
    announce("正在读取…");
    await Promise.all([loadSources(), loadRuns()]);
    if (current()) {
      const accepted = pending && [...runs.values()].find(run => run.operation_id === pending.operation_id);
      if (accepted) acceptSubmission(accepted);
      ready = true;
      announce();
    }
  }

  async function start() {
    await flushStore();
    if (!current()) return;
    if (!pending) {
      const submission = { contract_version: contract, operation_id: newId(), source_account_id: accountId, input_ids: [...selected] };
      try {
        sessionStorage.setItem(storageKey, JSON.stringify(submission));
      } catch {
        throw new Error("无法保存提交凭证，请检查浏览器存储设置后重试。");
      }
      pending = submission;
    }
    try {
      const run = await api(root + "runs", pending);
      if (!current()) return;
      acceptSubmission(run);
    } catch (error) {
      if (current() && [400, 404, 409, 503].includes(error.status)) {
        clearSubmission();
        if (!accounts.has(accountId)) {
          accountId = accounts.keys().next().value;
          selected.clear();
        }
      }
      throw error;
    }
  }

  async function stop() {
    const run = await api(root + "runs/" + encodeURIComponent(runId) + "/stop", { contract_version: contract });
    if (!current()) return;
    runs.set(run.run_id, run);
    if (!active(run)) await refreshTasks();
  }

  panel.addEventListener("change", event => {
    if (busy || !current()) return;
    const target = event.target;
    if (target.matches("[data-reprocess-account]")) {
      accountId = target.value;
      selected.clear();
      renderSources();
      renderHistory();
    } else if (target.matches("[data-reprocess-run]")) {
      runId = target.value;
      void operate(refreshRun);
    } else if (target.closest(".reprocess-choices") && target.type === "checkbox") {
      const id = [...accounts.get(accountId).records.keys()][Number(target.value)];
      if (!target.checked) selected.delete(id);
      else if (selected.size < 100) selected.add(id);
      else target.checked = false;
      renderSources();
    }
  });
  panel.addEventListener("click", event => {
    const action = event.target.closest("[data-reprocess]")?.dataset.reprocess;
    const handlers = {
      load, sources: () => loadSources(sourceCursor), history: () => loadRuns(runCursor),
      start, stop, refresh: refreshRun, tasks: refreshTasks,
    };
    if (handlers[action]) void operate(handlers[action]);
  });
  await operate(load);
}
