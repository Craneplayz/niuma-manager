// Weekly review: what was finished, what is still overdue, and how much time went in.
// Facts only — no scores or rankings. Typed actual minutes and focus-timer time stay apart.
import { beijingToday, dueParts } from "./task-model.js";
import { userErrorMarkup } from "./user-errors.js";

const DAY_MS = 86_400_000;
const WEEKDAYS = ["日", "一", "二", "三", "四", "五", "六"];

function parseDay(key) {
  const [y, m, d] = key.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d));
}
function dayKey(date) {
  return date.toISOString().slice(0, 10);
}
export function shiftWeek(weekStart, weeks) {
  return dayKey(new Date(parseDay(weekStart).getTime() + weeks * 7 * DAY_MS));
}
// Completion times may be a date or a full timestamp; both are shown as a Beijing day.
function beijingDay(value) {
  if (!value || value.length <= 10) return value;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value.slice(0, 10) : beijingToday(date);
}
function shortDay(key) {
  const date = parseDay(key);
  return `${date.getUTCMonth() + 1}月${date.getUTCDate()}日`;
}
export function weekLabel(weekStart, weekEnd) {
  const last = dayKey(new Date(parseDay(weekEnd).getTime() - DAY_MS));
  return `${shortDay(weekStart)} – ${shortDay(last)}`;
}
export function minutesText(minutes, compact = false) {
  if (minutes == null) return "";
  if (minutes < 60) return `${Math.round(minutes * 10) / 10} 分钟`;
  if (compact) {
    const whole = Math.round(minutes), h = Math.floor(whole / 60), m = whole % 60;
    return m ? `${h} 小时 ${m} 分` : `${h} 小时`;
  }
  const rounded = Math.round(minutes);
  const hours = Math.floor(rounded / 60), rest = rounded % 60;
  return rest ? `${hours} 小时 ${rest} 分钟` : `${hours} 小时`;
}
export function focusText(seconds, compact = false) {
  if (!seconds) return "0 分钟";
  if (seconds < 60) return "不到 1 分钟";
  return minutesText(Math.round(seconds / 60), compact);
}
// Due values arrive as a date or a Beijing-time ISO string.
function dueText(due) {
  if (!due) return "";
  // Server responses already carry a Beijing offset. Other valid offsets
  // must convert the date as well as the time when they cross midnight.
  const { date, time } = due.endsWith("+08:00")
    ? { date: due.slice(0, 10), time: due.slice(11, 16) } : dueParts(due);
  if (!date) return "";
  const day = parseDay(date);
  return `${day.getUTCMonth() + 1}月${day.getUTCDate()}日 周${WEEKDAYS[day.getUTCDay()]}${time ? " " + time : ""}`;
}
function historyStart(iso) {
  const date = new Date(iso);
  return date.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
}

function stat(value, label, extra = "") {
  return `<div class="review-stat"><strong>${value}</strong><span>${label}</span>${extra ? `<small>${extra}</small>` : ""}</div>`;
}

// Counts come from the server; anything that is not a plain number is shown as zero, never as markup.
const count = value => Number.isFinite(Number(value)) && Number(value) > 0 ? Math.floor(Number(value)) : 0;

export function reviewMarkup(data, { esc, editing = "", draft = "", saving = false, editError = "", loading = false }) {
  const raw = data.totals || {};
  const t = { ...raw, completed: count(raw.completed), lateCompleted: count(raw.lateCompleted), stillOverdue: count(raw.stillOverdue), actualCount: count(raw.actualCount) };
  const coverage = data.focusCoverage === "none"
    ? "暂无计时记录"
    : data.focusCoverage === "partial" ? `从 ${historyStart(data.focusHistoryStart)} 开始记录` : "";
  const stats = `<div class="review-stats">${[
    stat(t.completed, "完成的任务", t.lateCompleted ? `其中 ${t.lateCompleted} 项晚于截止` : ""),
    stat(t.stillOverdue, "仍逾期"),
    stat(t.actualCount ? minutesText(t.actualMinutes, true) : "—", "填写的实际用时", t.actualCount ? `${t.actualCount} 项已填写` : "还没有填写"),
    stat(data.focusCoverage === "none" ? "—" : focusText(t.focusSeconds, true), "专注计时", coverage),
  ].join("")}</div><p class="review-note">实际用时是完成后自己填写的，专注计时来自计时器，两者分开统计，不相加。</p>`;

  const courseRows = data.courses.map(row => `<tr><th scope="row">${esc(row.course ?? "未填写课程")}</th><td>${count(row.completed)}${count(row.lateCompleted) ? `<small>迟 ${count(row.lateCompleted)}</small>` : ""}</td><td>${count(row.stillOverdue) || "—"}</td><td>${row.actualCount ? esc(minutesText(row.actualMinutes)) : "—"}</td><td>${row.focusSeconds ? esc(focusText(row.focusSeconds)) : "—"}</td></tr>`).join("");
  const unlinked = data.unlinkedFocusSeconds ? `<tr class="is-unlinked"><th scope="row">未关联任务的专注</th><td>—</td><td>—</td><td>—</td><td>${esc(focusText(data.unlinkedFocusSeconds))}</td></tr>` : "";
  const courses = courseRows || unlinked ? `<section class="review-section"><h2>按课程</h2><div class="review-table-wrap"><table class="review-table"><thead><tr><th scope="col">课程</th><th scope="col">完成</th><th scope="col">仍逾期</th><th scope="col">实际用时</th><th scope="col">专注</th></tr></thead><tbody>${courseRows}${unlinked}</tbody></table></div></section>` : "";

  const minutesCell = item => {
    if (editing === item.taskId) {
      return `<form class="review-minutes-form" data-review-minutes-form="${esc(item.taskId)}"><label><span class="sr-only">实际用时（分钟）</span><input name="minutes" type="number" min="0.1" max="100000" step="any" inputmode="decimal" value="${esc(draft)}" placeholder="分钟" required${saving ? " disabled" : ""}></label><button type="submit" class="btn primary small"${saving ? " disabled" : ""}>${saving ? "保存中…" : "保存"}</button><button type="button" class="btn small" data-review-minutes-cancel${saving ? " disabled" : ""}>取消</button>${editError ? `<p class="review-minutes-error" role="alert">${esc(editError)}</p>` : ""}</form>`;
    }
    return `<button type="button" class="review-minutes${item.actualMinutes == null ? " is-empty" : ""}" data-review-minutes="${esc(item.taskId)}"${loading ? " disabled" : ""} aria-label="${item.actualMinutes == null ? "填写实际用时" : "修改实际用时"}：${esc(item.title)}">${item.actualMinutes == null ? "填写用时" : esc(minutesText(item.actualMinutes))}</button>`;
  };
  const lateTag = item => item.late === true ? '<span class="review-tag is-late">晚于截止</span>' : "";
  const completed = data.completed.length
    ? `<ul class="review-list">${data.completed.map(item => `<li><button type="button" class="review-item" data-task-open="${esc(item.taskId)}"><span class="review-item-title">${esc(item.title)}</span><span class="review-item-meta">${[item.course, `${shortDay(beijingDay(item.completedAt))}完成`, item.due ? `截止 ${dueText(item.due)}` : ""].filter(Boolean).map(esc).join(" · ")}</span></button>${lateTag(item)}${minutesCell(item)}</li>`).join("")}</ul>`
    : '<p class="review-empty">这一周没有完成的任务。</p>';
  const overdue = data.stillOverdue.length
    ? `<section class="review-section"><h2>本周到期、仍未完成 <span>${data.stillOverdue.length}</span></h2><ul class="review-list">${data.stillOverdue.map(item => `<li><button type="button" class="review-item" data-task-open="${esc(item.taskId)}"><span class="review-item-title">${esc(item.title)}</span><span class="review-item-meta">${[item.course, `截止 ${dueText(item.due)}`].filter(Boolean).map(esc).join(" · ")}</span></button></li>`).join("")}</ul></section>`
    : "";
  const undated = count(data.undatedCompleted) ? `<p class="review-note">另有 ${count(data.undatedCompleted)} 项已完成的任务没有完成日期，无法归到某一周。</p>` : "";
  return `${stats}${overdue}<section class="review-section"><h2>完成的任务 <span>${data.completed.length}</span></h2>${completed}${undated}</section>${courses}`;
}

export function createWeeklyReview({ api, esc, today, heading, rerender, isVisible, onRecorded }) {
  let week = "", retryWeek = "", data = null, error = null, loading = false, token = 0, stale = false;
  let editing = "", draft = "", saving = false, editError = "", record = null, pendingMinutes = null, editToken = 0;
  const currentWeek = () => week || today();
  let revision = 0;
  async function load(next = currentWeek()) {
    // Only a successful read changes the displayed week. Background refreshes
    // and minutes saves must not navigate to a previously failed request.
    const mine = ++token, startedAt = revision;
    loading = true; error = null; retryWeek = "";
    rerender();
    try {
      const result = await api(`/api/review/weekly?week=${encodeURIComponent(next)}`);
      if (mine !== token) return;
      data = result;
      const day = today();
      week = result.weekStart <= day && day < result.weekEnd ? "" : result.weekStart;
      // Tasks changed while this was being read: show it, but read the week again.
      stale = revision !== startedAt;
    } catch (cause) {
      if (mine !== token) return;
      error = cause;
      retryWeek = next;
    } finally {
      if (mine === token) {
        loading = false;
        if (isVisible()) rerender();
        if (stale && !error && isVisible() && !editing) void load();
      }
    }
  }
  function reset() {
    token++; week = retryWeek = ""; data = null; error = null; loading = false; stale = false; cancelEdit();
  }
  // Tasks changed elsewhere: reload the week the next time it is shown, unless a form is open.
  function invalidate() {
    revision++;
    stale = true;
    if (isVisible() && !editing && !loading) void load(week || today());
  }
  function cancelEdit() {
    editToken++;
    editing = ""; draft = ""; saving = false; editError = ""; record = null; pendingMinutes = null;
  }
  async function readMinutes(taskId) {
    const result = await api(`/api/completion-minutes?taskId=${encodeURIComponent(taskId)}`);
    if (result.taskId !== taskId || result.owner !== data?.owner || result.generation !== data?.generation)
      throw new Error("账号或任务已变化，请重新打开周回顾。");
    return result;
  }
  async function startEdit(taskId) {
    const item = data?.completed.find(entry => entry.taskId === taskId);
    if (!item || saving) return;
    const mine = ++editToken;
    editing = taskId; draft = item.actualMinutes ?? ""; editError = ""; record = null;
    rerender();
    focusInput();
    const read = pendingMinutes = readMinutes(taskId);
    try {
      const fresh = await read;
      if (mine !== editToken) return;
      record = fresh;
      if (record.actualMinutes !== item.actualMinutes) {
        // Someone changed it elsewhere: take the new value if nothing was typed, otherwise say so before any save.
        if (String(draft) === String(item.actualMinutes ?? "")) draft = record.actualMinutes ?? "";
        else editError = `这项任务刚在别处改过，当前用时为${record.actualMinutes == null ? "尚未填写" : minutesText(record.actualMinutes)}。已保留你的输入，请核对后再保存。`;
        rerender(); focusInput();
      }
    } catch (cause) {
      if (mine !== editToken) return;
      editError = cause.message || "读取失败，请重试";
      rerender();
    } finally {
      if (pendingMinutes === read) pendingMinutes = null;
    }
  }
  function focusInput() {
    requestAnimationFrame(() => document.querySelector("[data-review-minutes-form] input")?.focus());
  }
  async function saveEdit(form) {
    const taskId = form.dataset.reviewMinutesForm;
    if (taskId !== editing || saving) return;
    draft = form.elements.minutes.value.trim();
    const minutes = Number(draft);
    if (!draft || !Number.isFinite(minutes) || minutes <= 0 || minutes > 100000) {
      editError = "请填写大于 0 的分钟数"; rerender(); focusInput(); return;
    }
    const mine = ++editToken;
    saving = true; editError = ""; rerender();
    try {
      const seen = record;
      const current = seen ?? await (pendingMinutes ?? readMinutes(taskId));
      if (mine !== editToken) return;
      // A value changed elsewhere that the person has not seen yet is shown first, never silently overwritten.
      const shown = data?.completed.find(entry => entry.taskId === taskId)?.actualMinutes;
      if (!seen && current.actualMinutes !== shown) {
        record = current; saving = false;
        editError = `这项任务刚在别处改过，当前用时为${current.actualMinutes == null ? "尚未填写" : minutesText(current.actualMinutes)}。已保留你的输入，请核对后再保存。`;
        rerender(); focusInput(); return;
      }
      const receipt = await api("/api/completion-minutes", { ...current, actualMinutes: minutes }, "PUT");
      if (mine !== editToken) return;
      onRecorded?.(taskId, receipt.feedbackVersion);
      cancelEdit();
      await load();
    } catch (cause) {
      if (mine !== editToken) return;
      if (cause.status === 409) {
        record = null;
        try {
          const fresh = await readMinutes(taskId);
          if (mine !== editToken) return;
          record = fresh;
          const latest = fresh.actualMinutes == null ? "尚未填写" : minutesText(fresh.actualMinutes);
          editError = `这项任务刚在别处改过，当前用时为${latest}。已保留输入，请核对后再保存。`;
        } catch (readError) {
          if (mine !== editToken) return;
          editError = readError.message || "无法重新读取，请重试。";
        }
      } else editError = cause.message || "保存失败，请重试";
      saving = false;
      rerender(); focusInput();
    }
  }
  function render() {
    const day = today();
    const metadata = `<time class="review-date" datetime="${esc(day)}">北京时间 · ${shortDay(day)}</time>`;
    const nav = `<div class="review-week-nav" role="group" aria-label="切换周"><button type="button" class="icon-button" data-review-week="prev" aria-label="上一周"${loading || !data || saving ? " disabled" : ""}>‹</button><span class="review-week-label">${data ? esc(weekLabel(data.weekStart, data.weekEnd)) : "本周"}</span><button type="button" class="icon-button" data-review-week="next" aria-label="下一周"${loading || !data || saving || data.weekEnd > day ? " disabled" : ""}>›</button>${data && data.weekEnd <= day ? `<button type="button" class="btn small" data-review-week="this"${loading || saving ? " disabled" : ""}>回到本周</button>` : ""}</div>`;
    const failure = error ? `${userErrorMarkup(error, "weekly_review")}${data ? '<p class="review-note">下方仍是上次读取的统计。</p>' : ""}
      <button type="button" class="btn" data-review-week="retry"${saving ? " disabled" : ""}>重试</button>` : "";
    const body = data ? reviewMarkup(data, { esc, editing, draft, saving, editError, loading })
      : loading ? '<p class="review-loading">正在统计…</p>' : "";
    return `<section class="review-page${loading && data ? " is-loading" : ""}">${heading({ title: "周回顾", metadata })}${nav}${failure}${body}</section>`;
  }
  function click(button) {
    const { reviewWeek, reviewMinutes } = button.dataset;
    if (reviewWeek || reviewMinutes) {
      if (saving || loading) return true;
      if (editing) {
        const previous = record ?? data?.completed.find(item => item.taskId === editing);
        if (String(draft) !== String(previous?.actualMinutes ?? "")) {
          if (!editError) editError = "请先保存或取消这次填写。";
          rerender(); focusInput();
          return true;
        }
        cancelEdit();
      }
      if (reviewMinutes) void startEdit(reviewMinutes);
      else if (reviewWeek === "retry") void load(retryWeek || currentWeek());
      else if (reviewWeek === "this") void load(today());
      else if (data) void load(shiftWeek(data.weekStart, reviewWeek === "next" ? 1 : -1));
      return true;
    }
    if ("reviewMinutesCancel" in button.dataset) { cancelEdit(); rerender(); return true; }
    return false;
  }
  // Keep what is typed so a re-render never drops it.
  function input(target) {
    if (target.closest?.("[data-review-minutes-form]") && target.name === "minutes") draft = target.value;
  }
  return { load, reset, render, click, input, invalidate, submit: saveEdit,
    loaded: () => (data !== null && !(stale && !editing)) || loading || error !== null };
}
