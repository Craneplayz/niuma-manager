// "How long did it take?" — an optional prompt after finishing a single task.
// Off by default. Confirmed minutes inform the weekly review and similar estimates.
import { userErrorMarkup } from "./user-errors.js";

export function completionCardMarkup({ title, draft = "", saving = false, error = null, esc }) {
  return `<form class="completion-card" data-completion-form aria-labelledby="completion-title"><p id="completion-title" class="completion-title">完成了！「${esc(title)}」大概用了多久？</p><div class="completion-row"><label><span class="sr-only">实际用时（分钟）</span><input name="minutes" type="number" min="0.1" max="100000" step="any" inputmode="decimal" placeholder="分钟" value="${esc(draft)}"${saving ? " disabled" : ""}></label><span class="completion-unit">分钟</span><button type="submit" class="btn primary small"${saving ? " disabled" : ""}>${saving ? "保存中…" : "记下"}</button><button type="button" class="btn quiet small" data-completion-skip${saving ? " disabled" : ""}>跳过</button></div>${error ? error.conflictShown ? `<p class="error" role="alert">${esc(error.message)}</p>` : userErrorMarkup(error, "tasks_save") : ""}<p class="completion-hint">用于周回顾和类似任务的用时估算。可在设置里关闭提示。</p></form>`;
}

export function createCompletionMinutes({ api, esc, owner, onRecorded }) {
  let prefs = null, prefsLoading = null, prefsBusy = false, prefsError = null;
  const recorded = new Set();
  let feedbackVersion = 0;
  function remember(taskId, version) {
    recorded.add(taskId);
    feedbackVersion = Math.max(feedbackVersion, version ?? 0);
  }
  function acceptFeedback(feedback) {
    if ((feedback?.version ?? 0) < feedbackVersion) return;
    feedbackVersion = feedback?.version ?? 0;
    recorded.clear();
    for (const entry of feedback?.value || []) if (entry?.actualMinutes != null) recorded.add(entry.taskId);
  }
  function seed({ preferences, feedback } = {}) {
    const version = preferences?.version ?? 0;
    if (!prefs || version >= prefs.version) {
      prefs = { version, value: preferences?.value ?? {}, owner: owner() };
      prefsError = null;
    }
    acceptFeedback(feedback);
  }
  let current = null; // { taskId, title, record, draft, saving, error }
  let host = null, token = 0;
  const asking = new Map(); // taskId → ask id, so undoing a completion cancels its pending prompt

  function mount() {
    if (host?.isConnected) return host;
    host = document.createElement("div");
    host.className = "completion-host";
    host.setAttribute("role", "region");
    host.setAttribute("aria-label", "记录用时");
    document.body.append(host);
    host.addEventListener("submit", event => { event.preventDefault(); event.stopPropagation(); void save(); });
    host.addEventListener("click", event => { if (event.target.closest("[data-completion-skip]")) dismiss(); });
    host.addEventListener("input", event => { if (current && event.target.name === "minutes") current.draft = event.target.value; });
    host.addEventListener("keydown", event => { if (event.key === "Escape" && current && !current.saving) dismiss(); });
    return host;
  }
  function paint(focus = false) {
    const target = mount();
    target.innerHTML = current ? completionCardMarkup({ title: current.title, draft: current.draft, saving: current.saving, error: current.error, esc }) : "";
    if (focus) target.querySelector("input")?.focus();
  }
  function dismiss() {
    token++; current = null; paint();
  }
  // A modal (such as the task drawer) makes the rest of the page inert, so wait until it closes.
  function showWhenFree(show) {
    const modal = [...document.querySelectorAll("dialog[open]")].find(dialog => dialog.matches(":modal"));
    if (!modal) { show(); return; }
    modal.addEventListener("close", () => showWhenFree(show), { once: true });
  }
  async function loadPrefs(force = false) {
    if (prefs && !force) return prefs;
    prefsLoading ||= api("/api/workspace?panel=preferences").then(result => {
      prefs = { version: result.preferences?.version ?? 0, value: result.preferences?.value ?? {}, owner: result.taskWriteOwner };
      prefsError = null;
      return prefs;
    }).catch(error => { prefsError = error; throw error; }).finally(() => { prefsLoading = null; });
    return prefsLoading;
  }
  async function setAsk(enabled, rerender) {
    if (prefsBusy) return;
    prefsBusy = true; prefsError = null; rerender();
    try {
      const base = await loadPrefs(true);
      const value = { ...base.value, askCompletionMinutes: enabled };
      const result = await api("/api/data/preferences", { owner: owner(), version: base.version, value }, "PUT");
      prefs = { ...base, value, version: result.version };
    } catch (error) {
      prefsError = error;
      prefs = null;
    } finally {
      prefsBusy = false; rerender();
    }
  }
  // The workspace already carries preferences and existing answers. Check the
  // server version only if the user actually submits minutes, after the receipt.
  async function afterComplete(task, saving) {
    if (recorded.has(task.id) || prefs && !prefs.value.askCompletionMinutes) return;
    const ask = Symbol(task.id);
    asking.set(task.id, ask);
    const release = () => asking.get(task.id) === ask && asking.delete(task.id);
    try {
      const settings = await loadPrefs();
      if (!settings.value.askCompletionMinutes) { release(); return; }
      showWhenFree(() => {
        if (!release() || current?.saving || current?.draft) return;
        token++;
        current = { taskId: task.id, title: task.title, receipt: saving, draft: "", saving: false, error: null };
        paint(true);
      });
    } catch { release(); /* The optional prompt must not interrupt a task save. */ }
  }
  async function save() {
    if (!current || current.saving) return;
    const minutes = Number(current.draft);
    if (!current.draft || !Number.isFinite(minutes) || minutes <= 0 || minutes > 100000) {
      current.error = Object.assign(new Error("请填写大于 0 的分钟数"), { status: 400 });
      current.error.message = "请填写大于 0 的分钟数";
      paint(true); return;
    }
    const mine = token, entry = current;
    entry.saving = true; entry.error = null; paint();
    try {
      await entry.receipt;
      if (mine !== token) return;
      if (!entry.record) {
        const fresh = await api(`/api/completion-minutes?taskId=${encodeURIComponent(entry.taskId)}`);
        if (mine !== token || fresh.taskId !== entry.taskId) return;
        entry.record = fresh;
        if (fresh.actualMinutes != null) throw Object.assign(new Error(), { status: 409 });
      }
      const receipt = await api("/api/completion-minutes", { ...entry.record, actualMinutes: minutes }, "PUT");
      if (mine === token) { remember(entry.taskId, receipt.feedbackVersion); dismiss(); onRecorded?.(); }
    } catch (error) {
      if (mine !== token) return;
      entry.saving = false; entry.error = error;
      if (error.status === 409) {
        try {
          const fresh = await api(`/api/completion-minutes?taskId=${encodeURIComponent(entry.taskId)}`);
          if (mine !== token || fresh.taskId !== entry.taskId) return;
          entry.record = fresh;
          const latest = fresh.actualMinutes == null ? "还没有记录" : `已记录为 ${Number(fresh.actualMinutes) || 0} 分钟`;
          entry.error = new Error(`这项任务刚在别处${fresh.actualMinutes == null ? "改过" : "填写过"}，${latest}。你的输入已保留，确认后再记下会覆盖它。`);
          entry.error.conflictShown = true;
        } catch { /* keep the error shown */ }
      }
      paint(true);
    }
  }
  function settingsState() {
    return { enabled: prefs?.value?.askCompletionMinutes === true, loaded: prefs !== null, busy: prefsBusy, error: prefsError };
  }
  function reset() {
    token++; current = null; recorded.clear(); feedbackVersion = 0; prefs = null; prefsLoading = null; prefsBusy = false; prefsError = null; asking.clear();
    if (host) host.innerHTML = "";
  }
  // Leaving the task (reopening it, switching account) drops a pending prompt.
  function forget(taskId) {
    asking.delete(taskId);
    if (current?.taskId === taskId) dismiss();
  }
  function offer(task, saving) {
    if (!prefs?.value.askCompletionMinutes || recorded.has(task.id) || current?.saving || current?.draft) return;
    return { label: "记录用时", run: () => afterComplete(task, saving) };
  }
  return { seed, remember, acceptFeedback, offer, loadPrefs, setAsk, settingsState, reset, forget, dismiss };
}
