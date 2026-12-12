// "How long did it take?" — an optional prompt after finishing a single task.
// Off by default; the answer feeds the weekly review and nothing else.
import { userErrorMarkup } from "./user-errors.js";

export function completionCardMarkup({ title, draft = "", saving = false, error = null, esc }) {
  return `<form class="completion-card" data-completion-form aria-labelledby="completion-title"><p id="completion-title" class="completion-title">完成了！「${esc(title)}」大概用了多久？</p><div class="completion-row"><label><span class="sr-only">实际用时（分钟）</span><input name="minutes" type="number" min="0.1" max="100000" step="any" inputmode="decimal" placeholder="分钟" value="${esc(draft)}"${saving ? " disabled" : ""}></label><span class="completion-unit">分钟</span><button type="submit" class="btn primary small"${saving ? " disabled" : ""}>${saving ? "保存中…" : "记下"}</button><button type="button" class="btn quiet small" data-completion-skip${saving ? " disabled" : ""}>跳过</button></div>${error ? error.conflictShown ? `<p class="error" role="alert">${esc(error.message)}</p>` : userErrorMarkup(error, "tasks_save") : ""}<p class="completion-hint">用于周回顾，也会帮助估算你以后类似任务的用时；可在设置里关闭。</p></form>`;
}

export function createCompletionMinutes({ api, esc, owner }) {
  let prefs = null, prefsLoading = null, prefsBusy = false, prefsError = null;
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
  // Called once a single task's completion has been saved. Failures stay quiet: the task is already done.
  async function afterComplete(task) {
    const ask = Symbol(task.id), epoch = token;
    asking.set(task.id, ask);
    const live = () => asking.get(task.id) === ask && token >= epoch;
    try {
      const settings = await loadPrefs();
      if (!live() || !settings.value.askCompletionMinutes) return;
      const record = await api(`/api/completion-minutes?taskId=${encodeURIComponent(task.id)}`);
      if (!live() || record.taskId !== task.id || record.actualMinutes != null) return;
      showWhenFree(() => {
        // Never replace a card that is still saving, and never show a prompt that was undone meanwhile.
        if (!live() || current?.saving) return;
        asking.delete(task.id);
        token++;
        current = { taskId: task.id, title: task.title, record, draft: "", saving: false, error: null };
        paint(true);
      });
    } catch {
      // The prompt is optional; never block or alarm after a successful completion.
    }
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
      await api("/api/completion-minutes", { ...entry.record, actualMinutes: minutes }, "PUT");
      if (mine === token) dismiss();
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
    token++; current = null; prefs = null; prefsLoading = null; prefsBusy = false; prefsError = null; asking.clear();
    if (host) host.innerHTML = "";
  }
  // Leaving the task (reopening it, switching account) drops a pending prompt.
  function forget(taskId) {
    asking.delete(taskId);
    if (current?.taskId === taskId && !current.saving) dismiss();
  }
  return { afterComplete, loadPrefs, setAsk, settingsState, reset, forget, dismiss };
}
