import assert from "node:assert/strict";
import test from "node:test";
import { loadApp } from "./harness/app.js";
import { createServer, guard } from "./harness/fetch.js";
import { example, makeWorkspace } from "./harness/workspace.js";

const calendar = "/?view=calendar&anchor=2026-12-15&date=";
const edges = () => createServer(makeWorkspace({ tasks: 0, edges: true }));

test("r3 #18 old 23:30 plans without an end use the server's one-hour duration", async t => {
  const f = await loadApp(t, { server: edges(), url: calendar + "2026-12-15" });
  const time = f.get('.study-row[data-task-open="legacy"] .study-row-time').textContent;
  assert.match(time, /23:30.*00:30/);
});

test("r3 #18 overnight study time also appears on the second Beijing day", async t => {
  const f = await loadApp(t, { server: edges(), url: calendar + "2026-12-15" });
  assert.ok(f.doc.querySelector('.study-row[data-task-open="overnight"]'));
  await f.click('[data-calendar-day="2026-12-16"]');
  assert.equal(location.searchParams.get("date"), "2026-12-16");
  const secondDay = f.doc.querySelector('.study-row[data-task-open="overnight"]');
  assert.ok(secondDay?.textContent.includes("00:30"), "the next day omits the continuation to 00:30");
});

test("r3 #18 calendar orders mixed UTC and Beijing blocks by instant", async t => {
  const ws = makeWorkspace({ tasks: 1 });
  ws.tasks.value[0].plans = [
    { id: "later", startAt: "2026-12-15T12:00:00Z", endAt: "2026-12-15T12:30:00Z" },
    { id: "earlier", startAt: "2026-12-15T19:00:00+08:00", endAt: "2026-12-15T19:30:00+08:00" },
  ];
  const f = await loadApp(t, { server: createServer(ws), url: calendar + "2026-12-15" });
  assert.deepEqual(f.doc.querySelectorAll(".study-row-time").map(el => el.textContent.slice(0, 5)), ["19:00", "20:00"]);
});

test("r3 #18 an event time alone cannot enable the deadline planner", async t => {
  const f = await loadApp(t, { server: edges() });
  await f.click('[data-task-open="event"]');
  assert.equal(f.get("#drawer-heading").textContent, "仅活动时间");
  assert.equal(Boolean(f.drawer.querySelector("[data-planner-task]")), false);
});

test("a real deadline still offers planning, and a block ending at midnight stays on its own day", async t => {
  const ws = makeWorkspace({ tasks: 1 });
  ws.tasks.value[0].plans.push({ id: "evening", startAt: "2026-12-15T23:30:00+08:00", endAt: "2026-12-16T00:00:00+08:00" });
  const f = await loadApp(t, { server: createServer(ws), url: calendar + "2026-12-15" });
  await f.click('.study-row[data-task-open="task-1"]');
  assert.ok(f.drawer.querySelector("[data-planner-task]"));
  await f.click('[data-action="drawer-close"]');
  await f.click('[data-calendar-day="2026-12-16"]');
  assert.equal(f.doc.querySelectorAll(".study-row").length, 0);
});

test("r3 #20 weekly review is reachable outside the desktop sidebar on mobile", async t => {
  const f = await loadApp(t, { width: 390 });
  f.server.on("GET /api/review/weekly", ({ owner }) => ({ ...example("personal-review/weekly-example"), owner }));
  await f.click('.tab-bar [data-nav="settings"]');
  const target = f.doc.querySelector('.tab-bar [data-nav="review"],.settings-page [data-nav="review"]');
  assert.ok(target, "no review entry in the bottom navigation or settings");
  await f.click(target);
  assert.equal(location.searchParams.get("page"), "review");
});

async function mobileCalendar(t) {
  const ws = makeWorkspace({ tasks: 2, plans: 1 });
  Object.assign(ws.tasks.value[1].plans[0], { startAt: "2026-12-14T20:00:00+08:00", endAt: "2026-12-14T20:30:00+08:00" });
  const f = await loadApp(t, { server: createServer(ws), url: calendar + "2026-12-14", width: 390 });
  const cell = f.get('[data-calendar-drop-date="2026-12-14"]');
  assert.equal(cell.querySelectorAll(".calendar-study").length, 2);
  assert.equal(cell.querySelectorAll(".calendar-task").length, 0);
  assert.equal(cell.hasAttribute("data-activity-kind"), false, "study time is not a deadline warning");
  return cell.querySelector(".calendar-date-button");
}

test("r3 #21 study-only day announces both blocks in the date button's accessible name", async t => {
  const button = await mobileCalendar(t);
  assert.match(button.getAttribute("aria-label"), /2\s*(?:段|项|个)?\s*学习|学习安排.*2/);
});

test("r3 #21 study-only day has a mobile indicator outside the hidden preview list", async t => {
  const button = await mobileCalendar(t);
  const count = button.querySelector(".calendar-day-mobile-count");
  assert.ok(count && !count.classList.contains("calendar-day-mobile-empty") && count.textContent.includes("2")
    || button.querySelector('[data-study-count],.calendar-day-study-count'), "mobile date still has only an empty dot");
});

test("the phone calendar download follows new scope selections and keeps them after subscription", async t => {
  const server = createServer();
  server.on("GET /api/phone-calendar", { secure: true, connections: [] });
  server.on("POST /api/phone-calendar", ({ body }) => ({
    ...body, id: "fixture", created: 1796980800, url: "https://synthetic.test/calendar.ics",
  }));
  const f = await loadApp(t, { server });
  await f.click('[data-nav="settings"]');
  await f.click('[data-account-action="phone-open"]');
  await f.click('[data-mode="feed"]');
  function checkScope(study, activities) {
    const link = f.get("[data-phone-export]");
    const url = new URL(link.href || link.getAttribute("href"), location);
    assert.equal(url.pathname, "/api/phone-calendar/export.ics");
    assert.deepEqual(Object.fromEntries(url.searchParams), {
      owner: "synthetic-1", includeStudyPlans: String(study), includeActivities: String(activities),
    });
  }
  checkScope(0, 0);
  await f.change('[name="phone-create-scope-study"]', true);
  checkScope(1, 0);
  await f.change('[name="phone-create-scope-activities"]', true);
  checkScope(1, 1);
  await f.change('[name="phone-create-scope-study"]', false);
  checkScope(0, 1);
  await f.click('[data-account-action="phone-feed"]');
  assert.deepEqual(server.calls("POST /api/phone-calendar")[0].body,
    { kind: "feed", includeStudyPlans: false, includeActivities: true });
  checkScope(0, 1);
});

const restore = "POST /api/phone-calendar/restore-activity";
const restoreButton = '[data-action="restore-calendar-activity"]';

async function openHiddenActivity(t) {
  const ws = makeWorkspace({ tasks: 0, notices: 1 });
  Object.assign(ws.tasks.value[0], {
    eventAt: { date: "2026-12-21", precision: "datetime", time: "10:00" }, calendarActivityHidden: 123,
  });
  const f = await loadApp(t, { server: createServer(ws), url: "/?page=tasks&scope=notices&view=list" });
  await f.click('[data-task-open="notice-1"]');
  return f;
}

test("restoring a calendar activity rereads the notice and removes the stale drawer action", async t => {
  const f = await openHiddenActivity(t);
  const { owner, version, generation } = guard(f.server.workspace);
  f.server.on(restore, ({ workspace }) => {
    delete workspace.tasks.value[0].calendarActivityHidden;
    workspace.tasks.version++;
    return { restored: true, ...guard(workspace) };
  });
  await f.click(restoreButton);
  const [request] = f.server.calls(restore);
  assert.equal(request.query.get("owner"), owner);
  assert.deepEqual(request.body, { taskId: "notice-1", expectedHidden: 123, version, generation });
  assert.ok(f.drawer.open && !f.drawer.querySelector(restoreButton));
});

test("a changed activity stays hidden until the user retries against the new version", async t => {
  const f = await openHiddenActivity(t);
  const ws = f.server.workspace;
  ws.tasks.value[0].calendarActivityHidden = 456;
  ws.tasks.version++;
  f.server.fail(restore, 409, "活动已变化");
  await f.click(restoreButton);
  assert.equal(f.server.calls(restore).length, 1);
  assert.ok(f.drawer.querySelector(restoreButton));
  ws.tasks.value = [];
  ws.tasks.version++;
  f.server.fail(restore, 404, "通知已移除");
  await f.click(restoreButton);
  assert.equal(f.server.calls(restore)[1].body.expectedHidden, 456);
  assert.equal(f.drawer.open, false);
});
