import { api } from "./team-store.js";

// The task list stays quiet while teaching sync works. Only a failed, interrupted
// or partial latest run earns one prominent alert, which the user can dismiss.
const ACTIVE = new Set(["queued", "crawling", "recognizing"]);
const MESSAGES = {
  failed: "教学网上次同步未完成，部分作业或通知可能没有导入。",
  interrupted: "教学网同步被中断，部分作业或通知可能没有导入。",
  partial_success: "教学网上次同步只完成了一部分，有内容没有导入。",
};
const KEY = "niuma.sync-alert-dismissed";

export function latestSyncFailure(response) {
  const runs = Array.isArray(response?.runs) ? response.runs : [];
  const finished = runs.filter(run => run && !ACTIVE.has(run.state) && !run.recovered_by)
    .map(run => ({ id: run.run_id, state: run.state, at: Date.parse(run.updated_at || run.created_at) || 0 }));
  const last = response?.last_check;
  if (last?.run_id && !ACTIVE.has(last.state)) finished.push({ id: last.run_id, state: last.state, at: Date.parse(last.updated_at) || 0 });
  if (runs.some(run => ACTIVE.has(run?.state))) return null;
  const latest = finished.sort((a, b) => b.at - a.at)[0];
  return latest && MESSAGES[latest.state] ? { id: latest.id, message: MESSAGES[latest.state] } : null;
}

export function createSyncHealth({ onChange }) {
  let failure = null, owner = null, checkedAt = 0, reading = null, summaryKey = null;
  const dismissed = () => { try { return localStorage.getItem(KEY) || ""; } catch { return ""; } };
  function accept(next) {
    const changed = next?.id !== failure?.id || next?.message !== failure?.message;
    failure = next;
    if (changed) onChange();
  }
  function check(user, { force = false } = {}) {
    if (!user) return;
    if (owner !== user.id) { reading = null; checkedAt = 0; failure = null; owner = user.id; }
    if (reading || !force && Date.now() - checkedAt < 120000) return reading;
    const request = api("/api/sources/sync-runs").then(response => {
      if (reading !== request) return;
      checkedAt = Date.now();
      accept(latestSyncFailure(response));
    }, () => { if (reading === request) summaryKey = null; })
      .finally(() => { if (reading === request) reading = null; });
    reading = request;
    return request;
  }
  return {
    check,
    observe(user, update) {
      const last = update.last_check;
      const key = JSON.stringify([user.id, update.active, last?.run_id, last?.state, last?.updated_at]);
      if (key === summaryKey) return;
      summaryKey = key;
      reading = null;
      if (update.active || last && !MESSAGES[last.state]) {
        owner = user.id;
        accept(null);
      } else {
        // Recovery can hide a historical failure. Consult the authoritative
        // history once per changed receipt (also supports pre-receipt accounts).
        void check(user, { force: true });
      }
    },
    alert() { return failure && failure.id !== dismissed() ? failure : null; },
    dismiss() {
      if (failure) try { localStorage.setItem(KEY, failure.id); } catch {}
      onChange();
    },
    reset() { failure = null; owner = null; checkedAt = 0; reading = null; summaryKey = null; },
  };
}

// Only the visible task page owns this timer. Repainting must not postpone it.
export function createTaskWatcher({ read, apply }) {
  let owner = null, timer, visit = 0, running = false, lastStarted = 0, queued = false;
  async function poll() {
    if (owner === null || running) return;
    const token = visit, current = () => visit === token;
    running = true;
    lastStarted = Date.now();
    let delay = 15000;
    try {
      const update = await read(current);
      if (update && current()) {
        if (update.active) delay = 1000;
        apply(update);
      } else delay = 1000;
    } catch { /* A later check retries transient reads without disturbing an editor. */ }
    finally {
      if (current()) {
        running = false;
        timer = setTimeout(poll, queued ? 0 : delay);
        queued = false;
      }
    }
  }
  return function watch(next, wake = false) {
    if (next !== owner) {
      visit++;
      clearTimeout(timer);
      owner = next;
      running = false;
      lastStarted = 0;
      queued = false;
      if (owner !== null) void poll();
    } else if (owner !== null && wake === "revision") {
      if (running) queued = true;
      else { clearTimeout(timer); void poll(); }
    } else if (owner !== null && wake && !running && Date.now() - lastStarted >= 250) {
      clearTimeout(timer);
      void poll();
    }
  };
}
