import test from "node:test";
import assert from "node:assert/strict";

globalThis.window = new EventTarget();
globalThis.sessionStorage = { getItem: () => null };
const { session, initSession } = await import("../src/team-store.js");
const { createPublicSourcesUI } = await import("../src/public-sources-ui.js");
const active = { run_id: "run:active", source_id: "cs", state: "running" };
const history = { run_id: "run:history", source_id: "cs", state: "succeeded", result: {
  events: [{ id: "event:history", title: "历史活动", url: "https://example.test/event" }],
} };
const tick = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}
function fixture(t) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  session.user = { id: "owner" };
  session.changing = false;
  let runs = [active, history], status = active, renders = 0, html = "", refreshes = 0, imported = { added: ["notice:history"], already_imported: 0 };
  const calls = [];
  t.mock.method(globalThis, "fetch", async (path, options) => {
    calls.push({ path, options });
    let value;
    if (path.endsWith("/status")) value = await status;
    else if (path.endsWith("/catalog")) value = { sources: [{ id: "cs", label: "公开活动" }] };
    else if (path.endsWith("/runs")) value = { runs };
    else if (path.endsWith("/import")) value = imported;
    else if (path === "/api/auth/me") value = { user: { id: "other" } };
    else if (path === "/api/workspace") value = {};
    else throw new Error("Unexpected request: " + path);
    return { ok: !value.error, status: value.error ? value.status ?? 404 : 200, json: async () => structuredClone(value) };
  });
  const ui = createPublicSourcesUI({
    escapeHtml: String, isVisible: () => true, isDemo: () => false,
    render: () => { renders++; html = ui.render(); }, refresh: async () => { refreshes++; },
  });
  t.after(() => { ui.reset(); session.user = null; });
  return { ui, calls, renders: () => renders, html: () => html, refreshes: () => refreshes,
    status: value => { status = value; }, imported: value => { imported = value; }, runs: value => { runs = value; },
    reads: suffix => calls.filter(call => call.path.endsWith(suffix)).length,
    select: () => ui.input({ matches: selector => selector === "[data-public-event]", checked: true,
      dataset: { run: history.run_id, publicEvent: "event:history" } }),
    import: () => ui.click({ dataset: { publicAction: "import", run: history.run_id } }),
  };
}
const importTag = html => html.match(/<button[^>]*data-public-action="import"[^>]*>/)?.[0];

test("historical activities remain importable during a pending poll and after running arrives", async t => {
  const f = fixture(t);
  await f.ui.load();
  const held = deferred(); f.status(held.promise);
  const polling = f.ui.load(active);
  f.select();
  assert.doesNotMatch(importTag(f.html()), /disabled/);
  await f.import();
  assert.equal(f.reads("/import"), 1);
  assert.equal(f.refreshes(), 1);
  f.select();
  const rendered = f.renders();
  held.resolve(active); await polling;
  assert.equal(f.renders(), rendered, "running receipt stays quiet");
  assert.doesNotMatch(importTag(f.html()), /disabled/);
  await f.import();
  assert.equal(f.reads("/import"), 2);
});

test("polls are single-flight and a terminal receipt refreshes the full list once", async t => {
  const f = fixture(t);
  await f.ui.load();
  const held = deferred(); f.status(held.promise);
  t.mock.timers.tick(2200); await tick();
  await f.ui.load(); await f.ui.load(active);
  f.ui.schedule(); t.mock.timers.tick(2200); await tick();
  assert.equal(f.reads("/status"), 1);
  assert.equal(f.reads("/runs"), 1);
  const completed = { ...active, state: "succeeded", result: { events: [] } };
  f.runs([completed, history]); held.resolve(completed); await tick();
  assert.equal(f.reads("/runs"), 2);
  assert.match(f.html(), /采集完成/);
  t.mock.timers.tick(10000); await tick();
  assert.equal(f.reads("/runs"), 2);
  assert.equal(f.reads("/status"), 1);
});

test("old backends fall back to quiet full-list polling and keep selections", async t => {
  const f = fixture(t);
  await f.ui.load(); f.select();
  f.status({ error: "not found" });
  await f.ui.load(active); await f.ui.load(active);
  assert.equal(f.reads("/status"), 1);
  assert.equal(f.reads("/runs"), 3);
  assert.match(f.html(), /checked/);
  assert.doesNotMatch(importTag(f.html()), /disabled/);
  await f.import();
  assert.equal(f.reads("/import"), 1);
});

for (const accountSwitch of [false, true]) {
  test(`late status receipt cannot change a new load after ${accountSwitch ? "account switch" : "same-account reset"}`, async t => {
    const f = fixture(t);
    await f.ui.load();
    const old = deferred(); f.status(old.promise);
    const polling = f.ui.load(active);
    if (accountSwitch) await initSession();
    f.ui.reset();
    const next = deferred(); f.status(next.promise);
    const fresh = f.ui.load(active);
    const before = f.calls.length, rendered = f.renders();
    old.resolve({ ...active, state: "failed" }); await polling;
    await f.ui.load();
    assert.equal(f.calls.length, before, "old finally cannot unlock the new request");
    assert.equal(f.renders(), rendered);
    next.resolve(active); await fresh;
    assert.doesNotMatch(f.ui.render(), /采集失败|历史活动/);
  });
}


test("a quiet running receipt cannot erase a foreground import conflict", async t => {
  const f = fixture(t);
  await f.ui.load();
  const held = deferred(); f.status(held.promise);
  const polling = f.ui.load(active);
  f.select(); f.imported({ error: "conflict", status: 409 });
  await f.import();
  assert.match(f.html(), /任务已更新，请核对原选择后再次加入/);
  held.resolve(active); await polling;
  assert.match(f.ui.render(), /任务已更新，请核对原选择后再次加入/);
});
