import { makeWorkspace } from "./workspace.js";

const error = (status, message) => Response.json({ error: message }, { status });

export function guard(workspace) {
  return { owner: workspace.taskWriteOwner, generation: workspace.taskWriteGeneration, version: workspace.tasks.version };
}

function saveTasks({ workspace, body }) {
  const { tasks } = workspace;
  if (body.operation.owner !== workspace.taskWriteOwner || body.version !== tasks.version)
    return error(409, "任务列表已更新");
  if (body.changes) {
    const items = new Map(tasks.value.map(item => [item.id, item]));
    for (const item of body.changes) items.set(item.id, item);
    tasks.value = structuredClone([...items.values()]);
  } else tasks.value = structuredClone(body.value);
  return { version: ++tasks.version, operationId: body.operation.id };
}

function minutes({ workspace, query, body }) {
  const taskId = body ? body.taskId : query.get("taskId");
  const task = workspace.tasks.value.find(item => item.id === taskId);
  if (!task || task.recycleBin) return error(404, "找不到该任务");
  if (task.status !== "completed" || task.content_type === "notice") return error(409, "任务未完成");
  const { feedback } = workspace;
  const expected = { ...guard(workspace), feedbackVersion: feedback.version };
  if (body) {
    if (Object.keys(expected).some(key => body[key] !== expected[key])) return error(409, "用时已更新");
    feedback.value = feedback.value.filter(item => item.taskId !== taskId);
    feedback.value.push({ taskId, actualMinutes: body.actualMinutes, recordedAt: new Date().toISOString() });
    expected.feedbackVersion = ++feedback.version;
  }
  const actualMinutes = feedback.value.find(item => item.taskId === taskId)?.actualMinutes ?? null;
  return { ...expected, taskId, actualMinutes };
}

function defaults(server) {
  server.on("GET /api/auth/me", ({ owner }) => ({ user: { id: owner, name: "合成账号", emailVerified: true } }));
  server.on("POST /api/auth/logout", {});
  server.on("GET /api/workspace", ({ workspace, owner, query }) => query.get("panel") === "preferences"
    ? { taskWriteOwner: owner, preferences: workspace.preferences } : workspace);
  server.on("GET /api/workspace/task-updates", ({ workspace, query }) => {
    const snapshot = guard(workspace);
    const current = ["version", "generation"].every(key => query.get(key) === String(snapshot[key]));
    return { ...snapshot, active: false, last_check: null, ...(!current && { tasks: workspace.tasks.value }) };
  });
  server.on("PUT /api/tasks/delta", saveTasks);
  server.on("PUT /api/data/tasks", saveTasks);
  server.on("GET /api/completion-minutes", minutes);
  server.on("PUT /api/completion-minutes", minutes);
  server.on("GET /api/version", {});
  server.on("GET /api/mail/accounts", { contract_version: "mail-import/0.2", accounts: [], limit: 5 });
  server.on("GET /api/tasks/duplicates/summary", ({ workspace, owner }) => ({
    contract_version: "same-event/0.1", owner, generation: workspace.taskWriteGeneration,
    tasks_version: workspace.tasks.version, items: [],
  }));
  server.on("POST /api/usage/visit", { offerRating: false });
  server.on("POST /api/usage/guest-visit", { saved: true });
  server.on("GET /api/sources/credentials", {});
  server.on("GET /api/sources/sync-runs", { contract_version: "source-sync/0.1", runs: [] });
  server.on("GET /api/sources/sync-schedule", {
    contract_version: "source-sync/0.1", enabled: false, available: true, interval_minutes: 180, revision: 0,
  });
  server.on("GET /api/recognition/batches", []);
  server.on("GET /api/sources/public/imports", { contract_version: "import-history/0.1", imports: [] });
  server.on("GET /api/recognition/text-jobs", { contract_version: "text-import-jobs/0.1", jobs: [] });
  server.on("GET /api/materials/jobs", []);
  server.on("GET /api/materials/limits", {});
  server.on("POST /api/recognition/task-evidence", { evidence: [] });
}

function waitFor(promise, signal) {
  if (!signal) return promise;
  signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    const abort = () => reject(signal.reason);
    signal.addEventListener("abort", abort, { once: true });
    promise.then(resolve, reject).finally(() => signal.removeEventListener("abort", abort));
  });
}

// Keys are "METHOD /path" or "METHOD /path?exact=query". One-shot controls
// are consumed in request order. A hold delays delivery, not server execution.
export function createServer(initial = makeWorkspace()) {
  let workspace = initial;
  const routes = new Map(), pending = [], requests = [], unexpected = [];
  const matches = (request, key) => request.route === key || request.exact === key;
  function enqueue(key, options) { pending.push({ key, ...options }); }

  async function fetch(path, options = {}) {
    const url = new URL(path, "http://synthetic.test");
    const method = (options.method || "GET").toUpperCase();
    const route = method + " " + url.pathname;
    const owner = workspace.taskWriteOwner;
    const body = options.body == null ? undefined : JSON.parse(options.body);
    const request = { method, path: url.pathname, query: url.searchParams, route, exact: route + url.search, owner, body };
    requests.push(request);
    const index = pending.findIndex(item => matches(request, item.key));
    const control = index < 0 ? {} : pending.splice(index, 1)[0];
    let handler = control.handler ?? routes.get(request.exact) ?? routes.get(route);
    if (handler === undefined && /^GET \/api\/tasks\/[^/]+\/duplicates$/.test(route)) {
      const { generation, version } = guard(workspace);
      handler = { owner, generation, tasks_version: version, task_id: decodeURIComponent(request.path.split("/")[3]),
        items: [], sources: [], decisions: [] };
    }
    if (handler === undefined) {
      unexpected.push(request.exact);
      throw new Error("Unhandled synthetic request: " + request.exact);
    }
    control.started?.(request);
    options.signal?.throwIfAborted();
    let result = typeof handler === "function" ? handler({ ...request, body: structuredClone(body), workspace }) : handler;
    if (result?.then) result = await waitFor(result, options.signal);
    const response = result instanceof Response ? result : Response.json(result);
    if (control.gate) await waitFor(control.gate, options.signal);
    if (control.ms) {
      let timer;
      const delay = new Promise(resolve => { timer = setTimeout(resolve, control.ms); });
      try { await waitFor(delay, options.signal); }
      finally { clearTimeout(timer); }
    }
    return response;
  }

  const server = {
    fetch, requests, unexpected,
    get workspace() { return workspace; },
    // Deliberately no client event. The page only learns about this via a future response.
    switchAccount(next) { workspace = next; },
    calls: key => requests.filter(request => matches(request, key)),
    on(key, handler) { routes.set(key, handler); },
    once(key, handler) { enqueue(key, { handler }); },
    fail(key, status, message = "合成请求失败") {
      server.once(key, () => {
        if (status === "network") throw new TypeError(message);
        return error(status, message);
      });
    },
    delay(key, ms, handler) { enqueue(key, { ms, handler }); },
    hold(key, handler) {
      let release, started;
      const gate = new Promise(resolve => { release = resolve; });
      const received = new Promise(resolve => { started = resolve; });
      enqueue(key, { gate, started, handler });
      return { received, release };
    },
  };
  defaults(server);
  return server;
}
