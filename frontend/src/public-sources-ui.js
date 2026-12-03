import { api, session, accountVersion, flushStore, getTaskVersion } from "./team-store.js";
import { newId } from "./id.js";
import { sourceLink } from "./task-evidence.js";

const root = "/api/sources/public";
const version = "public-import/0.1";
const states = { running: "采集中", succeeded: "采集完成", failed: "采集失败" };

function timeLabel(value) {
  return value ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" }) : "";
}

export function createPublicSourcesUI(host) {
  const esc = host.escapeHtml, selections = new Map();
  let catalog = [], runs = [], source, operation, loading, busy, timer, message = "", failure = "";
  let statusAvailable = true, reading = false, revision = 0, pollFailure = "";
  const current = (epoch, generation = revision) => generation === revision && epoch === accountVersion() && session.user && !session.changing && !host.isDemo();
  const visible = () => host.isVisible() && current(accountVersion());
  const operationKey = () => "niuma.public.pending:" + session.user.id;

  function clearOperation() {
    sessionStorage.removeItem(operationKey());
    operation = null;
  }

  function schedule() {
    clearTimeout(timer);
    const active = runs.find(run => run.state === "running");
    if (visible() && active) timer = setTimeout(() => load(active), 2200);
  }

  async function load(active) {
    if (!visible() || reading || busy) return;
    const epoch = accountVersion(), generation = revision;
    let render = true;
    reading = true;
    // Background reads must not block selecting or importing historical events.
    loading = !active;
    try {
      if (active && statusAvailable) {
        try {
          const status = await api(root + "/runs/" + encodeURIComponent(active.run_id) + "/status");
          if (!current(epoch, generation)) return;
          if (status.state === "running") {
            render = Boolean(pollFailure);
            pollFailure = "";
            return;
          }
        } catch (error) {
          if (!current(epoch, generation)) return;
          if (error.status !== 404) throw error;
          // Older backends still provide the full run list.
          statusAvailable = false;
        }
      }
      if (!operation) {
        const saved = JSON.parse(sessionStorage.getItem(operationKey()));
        if (saved?.contract_version === version && saved.operation_id) operation = saved;
      }
      const [catalogue, history] = await Promise.all([
        catalog.length ? null : api(root + "/catalog"),
        api(root + "/runs"),
      ]);
      if (!current(epoch, generation)) return;
      if (catalogue) catalog = catalogue.sources;
      source ??= operation?.source_id ?? catalog[0]?.id;
      runs = history.runs;
      pollFailure = "";
      if (!active) failure = "";
    } catch (error) {
      if (current(epoch, generation)) {
        if (active) pollFailure = error.message;
        else failure = error.message;
      }
    } finally {
      if (current(epoch, generation)) {
        reading = loading = false;
        if (render) host.render();
        schedule();
      }
    }
  }

  function reset() {
    revision++;
    clearTimeout(timer);
    catalog = [];
    runs = [];
    source = operation = null;
    reading = loading = busy = false;
    statusAvailable = true;
    message = failure = pollFailure = "";
    selections.clear();
  }

  function input(target) {
    if (target.matches?.("[data-public-source]")) {
      if (!busy && !operation) source = target.value;
      return true;
    }
    if (target.matches?.("[data-public-event]")) {
      if (!busy) {
        const ids = selections.get(target.dataset.run) ?? new Set();
        if (target.checked) ids.add(target.dataset.publicEvent);
        else ids.delete(target.dataset.publicEvent);
        selections.set(target.dataset.run, ids);
        host.render();
      }
      return true;
    }
    return false;
  }

  async function click(button) {
    const action = button.dataset.publicAction;
    if (action === "refresh") return load();
    if (!visible() || busy || loading) return;
    const epoch = accountVersion(), generation = revision;
    busy = true;
    failure = message = "";
    host.render();
    try {
      if (action === "start") {
        if (!operation) {
          const next = { contract_version: version, source_id: source, operation_id: newId() };
          sessionStorage.setItem(operationKey(), JSON.stringify(next));
          operation = next;
        }
        const run = await api(root + "/runs", operation);
        if (!current(epoch, generation)) return;
        clearOperation();
        runs = [run, ...runs.filter(item => item.run_id !== run.run_id)];
      } else if (action === "import") {
        const id = button.dataset.run;
        const eventIds = [...(selections.get(id) ?? [])];
        if (!eventIds.length) return;
        await flushStore();
        if (!current(epoch, generation)) return;
        const result = await api(root + "/runs/" + encodeURIComponent(id) + "/import", {
          contract_version: version, event_ids: eventIds, tasks_version: getTaskVersion(),
        });
        if (!current(epoch, generation)) return;
        selections.delete(id);
        message = `已加入 ${result.added.length} 条通知，${result.already_imported} 条此前已加入。`;
        await host.refresh();
      }
    } catch (error) {
      if (!current(epoch, generation)) return;
      failure = error.message;
      if (action === "start" && [400, 409, 503].includes(error.status)) clearOperation();
      if (action === "import" && error.status === 409) {
        try {
          await host.refresh();
          if (current(epoch, generation)) failure = "任务已更新，请核对原选择后再次加入。";
        } catch {
          if (current(epoch, generation)) failure = "任务已更新，请刷新通知后重试。";
        }
      }
    } finally {
      if (current(epoch, generation)) {
        busy = false;
        host.render();
        schedule();
      }
    }
  }

  function renderRun(run) {
    const label = catalog.find(item => item.id === run.source_id)?.label ?? "公开活动";
    return `<article class="sync-run" data-public-run="${esc(run.run_id)}">
      <h3>${esc(label)} · ${esc(states[run.state])}</h3>
      <p class="status-note">${esc(timeLabel(run.created_at))}</p>
      ${run.error ? `<p role="alert">${esc(run.error)}</p>` : ""}
      ${run.result?.pages_failed ? `<p class="status-note">${esc(run.result.pages_failed)} 个页面未能读取。</p>` : ""}
      ${(run.result?.events ?? []).map(event => `<div class="public-event">
        <label><input type="checkbox" data-public-event="${esc(event.id)}" data-run="${esc(run.run_id)}"
          ${selections.get(run.run_id)?.has(event.id) ? "checked" : ""} ${busy ? "disabled" : ""}> ${esc(event.title)}</label>
        <p class="status-note">${[event.start_time ? timeLabel(event.start_time) : "时间待确认", timeLabel(event.end_time), event.location].filter(Boolean).map(esc).join(" · ")}</p>
        <details><summary>查看活动说明</summary><p>${esc(event.description)}</p>${sourceLink(event.url, "打开活动原网页")}</details>
      </div>`).join("")}
      ${run.result?.events.length ? `<button type="button" class="btn" data-public-action="import" data-run="${esc(run.run_id)}" ${busy || loading || !selections.get(run.run_id)?.size ? "disabled" : ""}>加入所选活动</button>`
        : run.result ? '<p>这次采集没有活动。</p>' : ""}
    </article>`;
  }

  function render() {
    if (!session.user) return '<p class="status-note">登录后可获取公开活动并加入通知。</p>';
    if (visible() && !catalog.length && !busy && !loading && !failure) queueMicrotask(load);
    return `<section class="public-sources">
      <label class="field">活动来源<select data-public-source ${busy || operation ? "disabled" : ""}>${catalog.map(item =>
        `<option value="${esc(item.id)}" ${item.id === source ? "selected" : ""}>${esc(item.label)}</option>`).join("")}</select></label>
      <div class="import-form-actions">
        <button type="button" class="btn primary" data-public-action="start" ${busy || loading || !source || (runs.some(run => run.state === "running") && !operation) ? "disabled" : ""}>${operation ? "重试采集提交" : "获取近期活动"}</button>
        <button type="button" class="btn quiet" data-public-action="refresh" ${busy || loading ? "disabled" : ""}>刷新采集进度</button>
      </div>
      ${failure || pollFailure ? `<p role="alert">${esc(failure || pollFailure)}</p>` : ""}
      ${message ? `<p role="status">${esc(message)}</p>` : ""}
      ${runs.map(renderRun).join("")}</section>`;
  }

  return { render, input, click, load, reset, schedule };
}
