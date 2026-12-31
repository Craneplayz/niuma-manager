import { updateDOM } from "./dom-update.js";
import { createFocusTaskPicker } from "./focus-task-picker.js";
import { icon } from "./icons.js";
import { accountVersion, api, flushStore, readFocusWorkspace, session, storedFocus } from "./team-store.js";

const initialFocus = { duration: 1500, remaining: 1500, running: false, endsAt: 0, taskId: "" };
const durations = [1500, 3000];
const pendingWrites = new Map();
const remainingAt = (focus, now) => focus.running
  ? Math.max(0, Math.min(focus.duration, Math.ceil((focus.endsAt - now) / 1000)))
  : focus.remaining;
const padTime = part => String(Number(part)).padStart(2, "0");
const clock = seconds => `${padTime(Math.floor(seconds / 60))}:${padTime(seconds % 60)}`;
const setupFor = ({ duration, taskId }) => ({
  minutes: padTime(Math.floor(duration / 60)), seconds: padTime(duration % 60), taskId,
});
const setupDuration = ({ minutes, seconds }) => Number(seconds) < 60
  ? Number(minutes) * 60 + Number(seconds)
  : 0;
const formatDuration = seconds => [Math.floor(seconds / 60) ? `${Math.floor(seconds / 60)} 分钟` : "",
  seconds % 60 ? `${seconds % 60} 秒` : ""].filter(Boolean).join(" ") || "0 秒";
const wholeMinutes = minutes => Math.max(1, Math.round(minutes));
const validMinutes = minutes => Number.isFinite(minutes) && minutes > 0 && minutes <= 100000;
const canLink = task => task.content_type !== "notice" && !task.recycleBin && task.status !== "cancelled";
const roundKey = ({ taskId, endsAt, duration, elapsedSeconds }) => JSON.stringify([taskId, endsAt, duration, elapsedSeconds]);
const roundElapsed = value => value.elapsedSeconds ?? value.duration;
const settledFor = (value, taskId) => Object.hasOwn(value.settledSecondsByTask ?? {}, taskId)
  ? value.settledSecondsByTask[taskId]
  : 0;
const endRound = (value, remaining, now, taskId) => ({
  ...value, remaining: 0, running: false, endsAt: now, taskId,
  elapsedSeconds: value.duration - remaining,
});
const phaseLabels = { running: "专注中", paused: "已暂停", finished: "本轮专注结束" };

// The latest round this tab has seen, newer than the workspace read once the panel has opened.
let live = null;

// What the floating launcher shows: a running or paused round's remaining time, or nothing.
export function focusDock(userId, now = Date.now()) {
  const workspace = storedFocus(userId);
  const panel = live?.owner === userId && live.epoch === accountVersion() ? live.record : null;
  const value = (panel && panel.version >= (workspace?.version ?? 0) ? panel : workspace)?.value;
  if (!value?.duration) return null;
  const remaining = remainingAt(value, now);
  if (remaining <= 0) return null;
  const running = Boolean(value.running);
  if (!running && remaining >= value.duration && !(value.endsAt > 0)) return null;
  return { running, remaining, endsAt: value.endsAt, text: clock(remaining) };
}

export async function mountFocusTimer(panel, escape, completeTask, onRound = () => {}, onSaved = () => {}) {
  const epoch = accountVersion(), owner = session.user.id;
  const dialog = panel.closest("dialog");
  const current = () => panel.isConnected && dialog.open && epoch === accountVersion();
  let focus, feedback, setup, minutesDraft, tick, reconciledExpiry;
  let feedbackConflict = false;
  let tasks = [], pending = "", error = "", durationError = "", receipt = "", nextRound = false;
  const picker = createFocusTaskPicker(panel, escape, taskId => { setup.taskId = taskId; });
  const selectableTask = task => canLink(task) && task.status !== "completed";

  function restoreFocus(selector) {
    const active = document.activeElement;
    if (current() && (active === dialog || !dialog.contains(active))) panel.querySelector(selector)?.focus();
  }

  async function showFinished() {
    if (!current()) return;
    const wasInPanel = panel.contains(document.activeElement);
    const expiry = roundKey(focus.value);
    if (!pending && focus.value.running && focus.value.taskId && reconciledExpiry !== expiry) {
      reconciledExpiry = expiry;
      await read({ keepFocusOnError: true });
    } else {
      render();
    }
    if (wasInPanel) restoreFocus("#focus-record-summary, #focus-round-finished");
  }

  async function read({ resetSetup = false, keepFocusOnError = false } = {}) {
    pending = "正在读取计时…";
    error = "";
    feedbackConflict = false;
    render();
    try {
      await flushStore();
      await pendingWrites.get(owner)?.catch(() => {});
      if (!current()) return;
      const requestedAt = Date.now();
      const workspace = await readFocusWorkspace();
      if (!current()) return;
      if (workspace.taskWriteOwner !== owner) throw new Error("账号已切换，请重新打开专注计时");
      focus = { value: workspace.focus?.value?.duration ? workspace.focus.value : initialFocus, version: workspace.focus?.version ?? 0 };
      if (focus.value.running && remainingAt(focus.value, requestedAt) === 0) reconciledExpiry = roundKey(focus.value);
      feedback = workspace.feedback || { value: [], version: 0 };
      tasks = workspace.tasks?.value || [];
      if (!setup || resetSetup) setup = setupFor(focus.value);
    } catch (cause) {
      if (!keepFocusOnError) focus = null;
      error = cause.message;
    } finally {
      pending = "";
      if (current()) render();
    }
  }

  function phase(remaining) {
    const value = focus.value;
    if (nextRound) return "ready";
    if (remaining === 0) return "finished";
    if (value.running) return "running";
    return value.endsAt > 0 || remaining < value.duration ? "paused" : "ready";
  }

  function durationOptions() {
    const duration = setupDuration(setup);
    return `
      <fieldset class="focus-duration" id="focus-durations">
        <legend class="sr-only">常用时长</legend>
        ${durations.map(preset => `
          <label><input type="radio" name="focus-duration" value="${preset}"
            ${duration === preset ? "checked" : ""} ${pending ? "disabled" : ""}>
            <span>${preset / 60} 分钟</span></label>`).join("")}
      </fieldset>`;
  }

  function editableClock() {
    const invalid = durationError ? 'aria-invalid="true" aria-describedby="focus-time-error"' : "";
    const field = (part, label) => `<input type="text" inputmode="numeric" maxlength="2" autocomplete="off"
      data-focus-time="${part}" aria-label="${label}" value="${setup[part]}" ${invalid} ${pending ? "disabled" : ""}>`;
    return `
      <div class="focus-clock focus-clock-editable" role="group" aria-label="设置专注时长">
        ${field("minutes", "分钟")}<span aria-hidden="true">:</span>${field("seconds", "秒钟")}
      </div>`;
  }

  function savedMinutes(entry = feedback.value.find(item => item.taskId === focus.value.taskId)) {
    const { endsAt } = focus.value;
    if (entry?.actualMinutes == null || (entry.recordedAt && Date.parse(entry.recordedAt) < endsAt)) return;
    return wholeMinutes(entry.actualMinutes);
  }

  function nextButton(locked, primary = true) {
    return `<button type="button" id="focus-next" class="btn ${primary ? "primary" : ""}"
      data-focus-action="next" ${locked}>下一轮专注</button>`;
  }

  function controlButton(id, action, label, symbol, locked, primary = false) {
    return `<button type="button" id="${id}" class="btn focus-control${primary ? " primary" : ""}"
      data-focus-action="${action}" aria-label="${label}" title="${label}" ${locked}>${icon(symbol)}</button>`;
  }

  function recordingView(task, locked, total) {
    const value = focus.value;
    const entry = feedback.value.find(item => item.taskId === value.taskId);
    const saved = savedMinutes(entry);
    const draft = minutesDraft?.roundKey === roundKey(value) ? minutesDraft.value : null;
    const needsMinutes = saved == null || (draft !== null && Number(draft) !== saved);
    const suggestedMinutes = total ? wholeMinutes(total / 60) : "";
    const savedText = feedbackConflict && draft !== null
      ? `当前已保存：${entry?.actualMinutes == null ? "暂无" : `${wholeMinutes(entry.actualMinutes)} 分钟`}`
      : saved == null ? "" : `已记录 ${saved} 分钟`;
    return `
      <form class="focus-feedback" id="focus-feedback" novalidate>
        <dl class="focus-round focus-record-summary" id="focus-record-summary" tabindex="-1">
          <div><dt>已完成任务</dt><dd>${escape(task.title)}</dd></div>
          <div><dt>累计专注用时</dt><dd data-focus-total>${formatDuration(total)}</dd></div>
        </dl>
        <div class="focus-feedback-row">
          <label for="focus-minutes">实际用时（分钟）</label>
          <input id="focus-minutes" name="minutes" type="number" min="1" max="100000" step="1"
            required inputmode="numeric" value="${escape(draft ?? saved ?? suggestedMinutes)}" ${pending ? "readonly" : ""}>
          <button type="submit" class="btn ${needsMinutes ? "primary" : ""}" ${locked}>${pending || "保存实际用时"}</button>
        </div>
        ${savedText ? `<p class="focus-saved">${savedText}</p>` : ""}
      </form>
      <div class="focus-actions" id="focus-actions" ${needsMinutes ? "hidden" : ""}>
        ${nextButton(locked)}
      </div>`;
  }

  function completeButton(locked) {
    return `<button type="button" id="focus-complete" class="btn primary" data-focus-action="complete" ${locked}>完成${icon("check")}</button>`;
  }

  function render() {
    clearTimeout(tick);
    const notices = (announcePending = true) => `<div id="focus-notices">
      <p role="status" class="focus-notice${focus ? " sr-only" : ""}">${escape((announcePending ? pending : "") || receipt)}</p>
      <p role="alert" class="focus-error" id="focus-time-error">${escape(error || durationError)}</p>
    </div>`;
    if (!focus) {
      updateDOM(panel, notices() + (pending ? "" : '<button type="button" class="btn" data-focus-action="refresh">重新读取</button>'));
      return;
    }
    const value = focus.value, remaining = remainingAt(value, Date.now());
    if (live?.owner !== owner || live.epoch !== epoch || live.record !== focus) {
      live = { owner, epoch, record: focus };
      onRound();
    }
    const state = phase(remaining);
    const duration = value.duration;
    const elapsed = roundElapsed(value);
    const prior = settledFor(value, value.taskId);
    const total = prior + elapsed;
    const linked = tasks.find(task => task.id === value.taskId);
    const taskName = !value.taskId ? "未关联任务" : linked ? linked.title : "关联任务已移除";
    const locked = pending ? 'aria-disabled="true"' : "";
    const stateLabel = state === "finished" && value.elapsedSeconds != null ? "已提前结束" : phaseLabels[state];
    if (state === "finished" && value.running && value.taskId && !pending && reconciledExpiry !== roundKey(value)) {
      tick = setTimeout(showFinished, 0);
    }
    if (state !== "ready") picker.reset();
    if (state === "finished" && linked?.status === "completed" && canLink(linked)) {
      updateDOM(panel, notices() + recordingView(linked, locked, total));
      return;
    }
    const canComplete = Boolean(linked && selectableTask(linked));
    updateDOM(panel, `
      <div class="focus-stage" id="focus-stage" data-state="${state}">
        ${state === "ready" ? editableClock() : state === "finished" ? `
          <div class="focus-total-clock">
            <p class="focus-clock" data-focus-total>${clock(total)}</p>
            <p class="focus-total-label">累计专注用时</p>
          </div>` : `<p class="focus-clock" role="timer" aria-label="剩余时间">${clock(remaining)}</p>`}
        ${state === "ready" ? durationOptions() : `<p class="focus-status" role="status"${state === "finished" ? ' id="focus-round-finished" tabindex="-1"' : ""}>${pending || stateLabel}</p>`}
      </div>
      ${notices(state === "ready")}
      ${state === "ready" ? picker.render(tasks.filter(selectableTask), setup.taskId, Boolean(pending)) : `<dl class="focus-round" id="focus-round">
        <div><dt>本轮任务</dt><dd>${escape(taskName)}</dd></div>
        ${state === "finished" ? "" : `<div><dt>设定时长</dt><dd>${formatDuration(duration)}</dd></div>`}
      </dl>`}
      ${state === "finished" ? `<div class="focus-actions" id="focus-actions">
        ${nextButton(locked, !canComplete)}
        ${canComplete ? completeButton(locked) : ""}
      </div>` : `
        <div class="focus-actions focus-controls" id="focus-actions">
          ${state !== "ready" ? controlButton("focus-end", "end", "提前结束", "stop", locked) : ""}
          ${state === "running"
            ? controlButton("focus-main-action", "pause", "暂停", "pause", locked, true)
            : controlButton("focus-main-action", "start", state === "paused" ? "继续" : "开始", "play", locked, true)}
          ${nextRound ? `<button type="button" id="focus-back" class="btn quiet" data-focus-action="back" ${locked}>返回上轮</button>`
            : ""}
        </div>
      `}
    `);
    if (state === "running") {
      const output = panel.querySelector(".focus-clock");
      const update = () => {
        if (!current()) return;
        const seconds = remainingAt(value, Date.now());
        if (seconds === 0) return void showFinished();
        const text = clock(seconds);
        if (output.textContent !== text) output.textContent = text;
        tick = setTimeout(update, 250);
      };
      tick = setTimeout(update, 250);
    }
  }

  async function save(name, value, version, completeId = "") {
    pending = "正在保存…";
    error = receipt = "";
    feedbackConflict = false;
    render();
    const request = (async () => {
      if (value) {
        const result = await api("/api/data/" + name, { value, version, owner }, "PUT");
        const record = { value, version: result.version };
        if (name === "focus") {
          focus = record;
          nextRound = false;
        } else {
          feedback = record;
          minutesDraft = null;
          receipt = "已保存实际用时";
        }
        if (epoch === accountVersion()) onSaved(name, record);
      }
      if (completeId) {
        if (epoch !== accountVersion()) throw new Error("账号已切换，请重新打开专注计时");
        await completeTask(completeId);
        tasks = tasks.map(task => task.id === completeId ? { ...task, status: "completed" } : task);
      }
    })();
    pendingWrites.set(owner, request);
    try {
      await request;
    } catch (cause) {
      if (!current()) return;
      if (cause.status === 409 || cause.status === 400) {
        nextRound = false;
        await read({ resetSetup: name === "focus" });
        feedbackConflict = name === "feedback" && cause.status === 409;
        if (focus) error = cause.status === 409 ? "计时或用时已在其他窗口更新，请核对后重试。" : cause.message;
      } else error = cause.message || "暂未确认保存，请重试。";
    } finally {
      if (pendingWrites.get(owner) === request) pendingWrites.delete(owner);
      pending = "";
      if (current()) render();
    }
  }

  panel.addEventListener("change", event => {
    if (event.target.name === "focus-duration") {
      setup = setupFor({ duration: Number(event.target.value), taskId: setup.taskId });
      durationError = "";
      render();
    }
  });

  panel.addEventListener("focusin", event => {
    if (event.target.matches("[data-focus-time]")) event.target.select();
  });

  panel.addEventListener("focusout", event => {
    if (event.target.name === "minutes") {
      const value = Number(event.target.value);
      if (validMinutes(value) && !Number.isInteger(value)) {
        event.target.value = String(wholeMinutes(value));
        updateMinutesDraft(event.target);
      }
      return;
    }
    const part = event.target.dataset.focusTime;
    if (!part || !setup) return;
    setup[part] = padTime(setup[part]);
    event.target.value = setup[part];
  });

  panel.addEventListener("input", event => {
    const part = event.target.dataset.focusTime;
    if (part && setup) {
      const text = event.target.value.normalize("NFKC").replace(/[^0-9]/g, "").slice(0, 2);
      setup[part] = event.target.value = text;
      durationError = "";
      render();
      return;
    }
    if (event.target.name === "minutes") updateMinutesDraft(event.target);
  });

  function updateMinutesDraft(input) {
    if (!focus) return;
    minutesDraft = { roundKey: roundKey(focus.value), value: input.value };
    receipt = "";
    const value = Number(input.value), saved = savedMinutes();
    const edited = saved == null || !validMinutes(value) || value !== saved;
    panel.querySelector(".focus-feedback button").classList.toggle("primary", edited);
    panel.querySelector("#focus-actions").hidden = edited;
    panel.querySelector(".focus-notice").textContent = "";
  }

  panel.addEventListener("click", async event => {
    if (event.target.matches("[data-focus-time]")) event.target.select();
    const button = event.target.closest("button"), action = button?.dataset.focusAction;
    if (!action || pending || !current()) return;
    if (action === "refresh") {
      await read();
      restoreFocus('[data-focus-time=minutes], #focus-main-action, [data-focus-action=next], [data-focus-action=refresh]');
      return;
    }
    if (action === "next") {
      nextRound = true;
      setup = setupFor(focus.value);
      picker.reset();
      receipt = error = durationError = "";
      feedbackConflict = false;
      render();
      panel.querySelector('[data-focus-time=minutes]')?.focus();
      return;
    }
    if (action === "back") {
      nextRound = false;
      durationError = "";
      render();
      panel.querySelector("#focus-record-summary, #focus-round-finished")?.focus();
      return;
    }
    const value = focus.value, now = Date.now(), remaining = remainingAt(value, now), state = phase(remaining);
    if (action === "complete") {
      if (state !== "finished" || !tasks.some(task => task.id === value.taskId && selectableTask(task))) return;
      await save("focus", null, focus.version, value.taskId);
      restoreFocus("#focus-record-summary, #focus-round-finished, #focus-complete");
      return;
    }
    if (state === "finished") return showFinished();
    const taskId = state === "ready" ? tasks.find(task => task.id === setup.taskId && selectableTask(task))?.id ?? ""
      : tasks.some(task => task.id === value.taskId) ? value.taskId : "";
    const duration = state === "ready" ? setupDuration(setup) : value.duration;
    if (!duration) {
      durationError = Number(setup.seconds) > 59 ? "秒数请输入 00 到 59。" : "专注时长至少为 1 秒。";
      render();
      panel.querySelector(Number(setup.seconds) > 59 ? '[data-focus-time=seconds]' : '[data-focus-time=minutes]')?.focus();
      return;
    }
    if (action === "end") {
      await save("focus", endRound(value, remaining, now, taskId), focus.version);
      restoreFocus("#focus-record-summary, #focus-round-finished");
      return;
    }
    const next = { duration, remaining: duration, running: false, endsAt: 0, taskId,
      settledSecondsByTask: value.settledSecondsByTask ?? {} };
    if (action === "pause") {
      next.remaining = remaining;
      next.endsAt = value.endsAt;
    } else if (action === "start") {
      if (state === "paused") next.remaining = remaining;
      next.running = true;
      next.endsAt = now + next.remaining * 1000;
      if (nextRound && remaining === 0 && value.taskId && roundElapsed(value)
        && tasks.some(task => task.id === value.taskId)) {
        next.settledSecondsByTask = { ...next.settledSecondsByTask, [value.taskId]:
          Math.min(Number.MAX_SAFE_INTEGER, settledFor(value, value.taskId) + roundElapsed(value)) };
      }
    }
    await save("focus", next, focus.version);
    restoreFocus("#focus-main-action, #focus-record-summary, [data-focus-action=next]");
  });

  panel.addEventListener("submit", async event => {
    event.preventDefault();
    if (pending || !current() || !focus || event.target.id !== "focus-feedback") return;
    const value = Number(new FormData(event.target).get("minutes"));
    if (!validMinutes(value)) {
      error = "请输入大于 0 且不超过 100000 的分钟数。";
      render();
      panel.querySelector("#focus-minutes")?.focus();
      return;
    }
    const taskId = focus.value.taskId, actualMinutes = wholeMinutes(value);
    minutesDraft = { roundKey: roundKey(focus.value), value: String(actualMinutes) };
    const entries = feedback.value.filter(entry => entry.taskId !== taskId);
    await save("feedback", [...entries, { taskId, actualMinutes, recordedAt: new Date().toISOString() }],
      feedback.version);
  });

  await read();
}
