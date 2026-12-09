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
  let failure = null, owner = null, checkedAt = 0, reading = null;
  const dismissed = () => { try { return localStorage.getItem(KEY) || ""; } catch { return ""; } };
  return {
    check(user, { force = false } = {}) {
      if (!user) { failure = null; owner = null; return; }
      if (owner !== user.id) { failure = null; checkedAt = 0; }
      if (reading || !force && owner === user.id && Date.now() - checkedAt < 120000) return;
      owner = user.id;
      const reader = user.id;
      reading = api("/api/sources/sync-runs", undefined, "GET").then(response => {
        if (owner !== reader) return;
        const next = latestSyncFailure(response);
        const changed = next?.id !== failure?.id;
        failure = next;
        checkedAt = Date.now();
        if (changed) onChange();
      }, () => {}).finally(() => { reading = null; });
    },
    alert() { return failure && failure.id !== dismissed() ? failure : null; },
    dismiss() {
      if (failure) try { localStorage.setItem(KEY, failure.id); } catch {}
      onChange();
    },
    reset() { failure = null; owner = null; checkedAt = 0; },
  };
}
