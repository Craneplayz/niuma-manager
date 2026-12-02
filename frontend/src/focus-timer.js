import { accountVersion, api, flushStore, session } from "./team-store.js";

const initialFocus = { duration: 1500, remaining: 1500, running: false, endsAt: 0, taskId: "" };
const remainingAt = (focus, now) => focus.running
  ? Math.max(0, Math.min(focus.duration, Math.ceil((focus.endsAt - now) / 1000)))
  : focus.remaining;
const clock = seconds => [Math.floor(seconds / 60), seconds % 60]
  .map(part => String(part).padStart(2, "0")).join(":");

export async function mountFocusTimer(panel, escape) {
  const epoch = accountVersion(), owner = session.user.id;
  let focus, feedback, tasks, busy, error, message, tick, minutesDraft;
  const current = () => epoch === accountVersion() && panel.closest("dialog")?.open;

  async function read() {
    busy = true;
    error = "";
    render();
    try {
      await flushStore();
      if (!current()) return;
      const workspace = await api("/api/workspace");
      if (!current()) return;
      if (workspace.taskWriteOwner !== owner) throw new Error("账号已切换，请重新打开专注计时");
      focus = { value: workspace.focus?.value?.duration ? workspace.focus.value : initialFocus, version: workspace.focus?.version ?? 0 };
      feedback = workspace.feedback || { value: [], version: 0 };
      tasks = (workspace.tasks?.value || []).filter(task =>
        task.content_type !== "notice" && !task.recycleBin && task.status !== "cancelled");
    } catch (cause) {
      focus = null;
      error = cause.message;
    } finally {
      busy = false;
      if (current()) render();
    }
  }

  function render() {
    clearTimeout(tick);
    const status = error ? '<p role="alert" class="status-note">' + escape(error) + '</p>' : "";
    if (!focus) {
      panel.innerHTML = status + (busy ? '<p role="status">正在读取计时…</p>'
        : '<button type="button" class="btn secondary" data-focus-action="refresh">重新读取</button>');
      return;
    }
    const value = focus.value, remaining = remainingAt(value, Date.now());
    const running = value.running && remaining > 0;
    const active = remaining > 0 && (value.endsAt > 0 || remaining < value.duration);
    const linked = tasks.find(task => task.id === value.taskId);
    const savedMinutes = feedback.value.find(entry => entry.taskId === value.taskId)?.actualMinutes;
    const draft = minutesDraft?.focusVersion === focus.version ? minutesDraft : null;
    const disabled = busy ? "disabled" : "";
    panel.innerHTML = `
      <p class="focus-clock" aria-label="剩余时间">${clock(remaining)}</p>
      <p role="status" class="focus-status">${busy ? "正在保存…" : message || (remaining === 0 ? "本轮专注结束" : running ? "专注中" : active ? "已暂停" : "准备开始")}</p>
      ${status}
      <div class="focus-fields">
        <label>时长<select data-focus-duration ${active || busy ? "disabled" : ""}>
          <option value="1500">25 分钟</option><option value="3000" ${value.duration === 3000 ? "selected" : ""}>50 分钟</option>
        </select></label>
        <label>关联任务<select data-focus-task ${active || busy ? "disabled" : ""}>
          <option value="" ${!linked ? "selected" : ""}>不关联任务</option>
          ${tasks.filter(task => task.status !== "completed" || task.id === value.taskId)
            .map(task => `<option value="${escape(task.id)}" ${task.id === value.taskId ? "selected" : ""}>${escape(task.title)}</option>`).join("")}
        </select></label>
      </div>
      <div class="dialog-actions">
        <button type="button" class="btn quiet" data-focus-action="reset" ${disabled}>重置</button>
        <button type="button" class="btn primary" data-focus-action="${running ? "pause" : "start"}" ${disabled}>${running ? "暂停" : active ? "继续" : remaining === 0 ? "开始下一轮" : "开始"}</button>
      </div>
      ${remaining === 0 && linked?.status === "completed" ? `<form class="focus-feedback">
        <label>实际用时（分钟）<input name="minutes" type="number" required min="1" max="100000" value="${escape(draft?.value ?? savedMinutes ?? value.duration / 60)}" ${disabled}></label>
        ${draft && error ? `<p class="status-note">当前已保存：${savedMinutes == null ? "暂无" : escape(savedMinutes) + " 分钟"}</p>` : ""}
        <button type="submit" class="btn secondary" ${disabled}>保存实际用时</button>
      </form>` : remaining === 0 && linked ? `<p class="status-note">任务完成后可确认实际用时。</p><button type="button" class="btn quiet" data-focus-action="refresh" ${disabled}>刷新任务状态</button>` : ""}
    `;
    if (running && !busy) {
      const output = panel.querySelector(".focus-clock");
      const update = () => {
        if (!current()) return;
        const seconds = remainingAt(value, Date.now());
        if (seconds === 0) {
          void read();
          return;
        }
        output.textContent = clock(seconds);
        tick = setTimeout(update, 250);
      };
      tick = setTimeout(update, 250);
    }
  }

  async function save(name, value, version, success = "") {
    busy = true;
    error = message = "";
    render();
    try {
      const receipt = await api("/api/data/" + name, { value, version, owner }, "PUT");
      if (!current()) return;
      const record = { value, version: receipt.version };
      if (name === "focus") focus = record;
      else feedback = record;
      minutesDraft = null;
      message = success;
    } catch (cause) {
      if (!current()) return;
      await read();
      if (focus) error = cause.status === 409 ? "计时或用时已在其他窗口更新，请确认后重试。" : cause.message;
    } finally {
      busy = false;
      if (current()) render();
    }
  }

  panel.addEventListener("click", async event => {
    const action = event.target.closest("button")?.dataset.focusAction;
    if (!action || busy || !current()) return;
    if (action === "refresh") return read();
    const value = focus.value, now = Date.now(), remaining = remainingAt(value, now);
    const duration = Number(panel.querySelector("[data-focus-duration]").value);
    const taskId = panel.querySelector("[data-focus-task]").value;
    const next = { duration, remaining: duration, running: false, endsAt: 0, taskId };
    if (action === "pause") {
      next.remaining = remaining;
      next.endsAt = value.endsAt;
    }
    if (action === "start") {
      if (remaining > 0 && (value.endsAt > 0 || remaining < value.duration)) next.remaining = remaining;
      next.running = true;
      next.endsAt = now + next.remaining * 1000;
    }
    await save("focus", next, focus.version);
    if (current()) panel.querySelector(action === "reset" ? '[data-focus-action="reset"]' : ".dialog-actions .primary")?.focus();
  });

  panel.addEventListener("submit", async event => {
    event.preventDefault();
    if (busy || !current()) return;
    const taskId = focus.value.taskId, actualMinutes = Number(new FormData(event.target).get("minutes"));
    minutesDraft = { focusVersion: focus.version, value: actualMinutes };
    const entries = feedback.value.filter(entry => entry.taskId !== taskId);
    await save("feedback", [...entries, { taskId, actualMinutes, recordedAt: new Date().toISOString() }],
      feedback.version, "已保存实际用时");
  });

  await read();
}
