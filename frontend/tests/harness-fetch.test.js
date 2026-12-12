import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "./harness/fetch.js";
import { makeWorkspace } from "./harness/workspace.js";

test("held responses keep the original owner and data while a later tab changes accounts", async () => {
  const server = createServer(makeWorkspace({ feedback: 2 }));
  const url = "/api/completion-minutes?taskId=task-1";
  const first = server.hold("GET " + url);
  const order = [];
  const pending = server.fetch(url).then(r => r.json()).then(data => order.push(data));
  assert.equal((await first.received).owner, "synthetic-1");
  server.workspace.feedback.value[0].actualMinutes = 45;
  server.switchAccount(makeWorkspace({ owner: "synthetic-2", feedback: 2, generation: 4 }));
  order.push(await (await server.fetch("/api/completion-minutes?taskId=task-2")).json());
  first.release();
  await pending;
  assert.deepEqual(order.map(r => [r.owner, r.taskId, r.actualMinutes]), [
    ["synthetic-2", "task-2", 20], ["synthetic-1", "task-1", 12.5],
  ]);
  const put = data => server.fetch("/api/completion-minutes", { method: "PUT", body: JSON.stringify(data) });
  assert.equal((await put(order[1])).status, 409);
  assert.equal((await put({ ...order[0], actualMinutes: 58 })).status, 200);
  assert.deepEqual(server.calls("PUT /api/completion-minutes").map(r => r.body.taskId), ["task-1", "task-2"]);
  assert.equal(server.workspace.feedback.value.at(-1).actualMinutes, 58);
});

test("delay uses the test clock and abort interrupts a withheld reply", async t => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const server = createServer();
  server.delay("GET /slow", 50, { ok: true });
  let delivered = false;
  const result = server.fetch("/slow").then(r => { delivered = true; return r.json(); });
  t.mock.timers.tick(49);
  await new Promise(setImmediate);
  assert.equal(delivered, false);
  t.mock.timers.tick(1);
  assert.deepEqual(await result, { ok: true });
  const controller = new AbortController();
  const gate = server.hold("GET /api/auth/me");
  const read = server.fetch("/api/auth/me", { signal: controller.signal });
  controller.abort();
  await assert.rejects(read, { name: "AbortError" });
  gate.release();
});

test("failures are scoped by method and query, then the default response resumes", async () => {
  const server = createServer();
  server.on("GET /example", ({ query }) => ({ value: query.get("id") }));
  for (const status of [409, 401, 500]) {
    server.fail("GET /example?id=1", status, "失败");
    assert.equal((await server.fetch("/example?id=2")).status, 200);
    const response = await server.fetch("/example?id=1");
    assert.equal(response.status, status);
    assert.deepEqual(await response.json(), { error: "失败" });
  }
  server.fail("GET /example", "network");
  await assert.rejects(server.fetch("/example"), TypeError);
  assert.deepEqual(await (await server.fetch("/example?id=1")).json(), { value: "1" });
  await assert.rejects(server.fetch("/example", { method: "POST" }), /Unhandled synthetic request/);
  assert.deepEqual(server.unexpected, ["POST /example"]);
});
