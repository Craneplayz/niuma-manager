import { test, expect } from "@playwright/test";
import { openNav } from "./shell.js";
import { createHash } from "node:crypto";

const teachingTask = { id: "synced-1", title: "教学网同步来的作业", due: "2026-11-02", dueTime: "23:59", course: "高等数学", category: "课程作业", priority: "medium", status: "not_started", source: "教学网", subtasks: [], plans: [], createdAt: "2026-10-28T00:00:00Z" };

async function workspace(page, { devices = [], tasks = [teachingTask] } = {}) {
  await page.clock.setFixedTime(new Date("2026-10-29T04:00:00Z"));
  const unknown = [], errors = [], submitted = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/api/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    let value;
    if (path === "/api/auth/me") value = { user: { id: "guide-browser-user", name: "合成账号", email: "guide@example.test", emailVerified: true } };
    else if (path === "/api/push/settings") {
      expect(new URL(request.url()).searchParams.get("owner")).toBe("guide-browser-user");
      value = { owner: "guide-browser-user", service: "ready", devices };
    }
    else if (path === "/api/workspace") value = { tasks: { version: 1, value: tasks }, trash: { version: 1, value: [] } };
    else if (path === "/api/version") value = { environment: "test", revision: "guide-synthetic" };
    else if (path === "/api/usage/visit") value = { offerRating: false };
    else if (path === "/api/usage/guest-visit") value = { saved: true };
    else if (path === "/api/recognition/batches") value = { batches: [] };
    else if (path === "/api/recognition/text-jobs" && request.method() === "POST") {
      const body = request.postDataJSON();
      submitted.push(body);
      value = { contract_version: "text-import-jobs/0.1", jobs: [{ request_id: body.request_id, state: "queued" }] };
    } else if (path.startsWith("/api/recognition/text-jobs/")) {
      const id = decodeURIComponent(path.split("/").pop());
      value = { contract_version: "text-import-jobs/0.1", jobs: [{ request_id: id, state: "queued" }] };
    } else if (path === "/api/recognition/text-jobs") value = { contract_version: "text-import-jobs/0.1", jobs: [] };
    else if (path === "/api/recognition/task-evidence") value = { evidence: [] };
    else if (path === "/api/sources/credentials") value = { configured: true };
    else if (path === "/api/sources/sync-runs") value = { contract_version: "source-sync/0.1", runs: [] };
    else if (path === "/api/sources/sync-schedule") value = { contract_version: "source-sync/0.1", enabled: true, available: true, revision: 0, interval_minutes: 60, sources: ["teaching_web"] };
    else if (path === "/api/materials/imports") value = { jobs: [] };
    else { unknown.push(path); return route.fulfill({ status: 404, json: { error: "Unknown synthetic API" } }); }
    await route.fulfill({ json: value });
  });
  await page.goto("/");
  await expect(page.locator(".loading-state")).toHaveCount(0);
  return { unknown, errors, submitted };
}

test("empty accounts can reopen and dismiss the guide after switching to calendar", async ({ page }) => {
  await workspace(page, { tasks: [] });
  await expect(page.locator(".guide-full")).toBeVisible();
  await page.locator('[data-task-view="calendar"]').click();
  await expect(page.locator(".calendar-grid-wrap")).toBeVisible();
  await openNav(page, "settings");
  await page.locator('[data-action="guide-reset"]').click();
  await expect(page.locator(".guide-full")).toBeVisible();
  await expect(page).toHaveURL(/view=list/);
  await page.getByRole("button", { name: "关闭开始使用" }).click();
  await expect(page.locator(".guide")).toHaveCount(0);
  await page.reload();
  await expect(page.locator(".empty-panel")).toBeVisible();
  await expect(page.locator(".guide")).toHaveCount(0);
  await openNav(page, "settings");
  await page.locator('[data-action="guide-reset"]').click();
  await expect(page.locator(".guide-full")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

const taskStep = page => page.locator(".guide-step").nth(1);

test("synced tasks do not tick the task step; the step opens a ready-to-add example", async ({ page }) => {
  const state = await workspace(page);
  await page.locator('[data-action="guide-toggle"]').click();
  await expect(taskStep(page)).not.toHaveClass(/is-done/);
  await expect(taskStep(page)).toContainText("试着添加一个任务");

  await taskStep(page).locator("button").click();
  const input = page.locator("#quick-text");
  await expect(input).toBeFocused();
  await expect(input).toHaveValue("今天只做简单尝试，明天早晨8点我想仔细瞅瞅这个牛马管理器究竟有什么厉害的功能");
  // Selected, so typing replaces the example while 加入 keeps it.
  const [start, end, length] = await input.evaluate(element => [element.selectionStart, element.selectionEnd, element.value.length]);
  expect([start, end]).toEqual([0, length]);

  await page.locator(".quick-submit").click();
  await expect(page.locator("#task-drawer")).not.toBeVisible();
  expect(state.submitted).toHaveLength(1);
  expect(state.submitted[0].text ?? JSON.stringify(state.submitted[0])).toContain("牛马管理器究竟有什么厉害的功能");
  if (!(await taskStep(page).isVisible())) await page.locator('[data-action="guide-toggle"]').click();
  await expect(taskStep(page)).toHaveClass(/is-done/);

  await page.reload();
  await expect(page.locator(".loading-state")).toHaveCount(0);
  await page.locator('[data-action="guide-toggle"]').click();
  await expect(taskStep(page)).toHaveClass(/is-done/);
  await page.locator('[data-action="guide-close"]').click();
  await openNav(page, "settings");
  await page.locator('[data-action="guide-reset"]').click();
  await expect(taskStep(page)).toHaveClass(/is-done/);
  await taskStep(page).locator("button").click();
  await expect(page.locator("#quick-text")).toHaveValue("");
  expect(state.unknown).toEqual([]);
  expect(state.errors).toEqual([]);
});

test("the guide only counts a local subscription bound to this account and device", async ({ page }) => {
  const endpoint = "https://push.example.test/guide";
  const endpointHash = createHash("sha256").update(endpoint).digest("hex");
  await page.addInitScript(endpoint => {
    Object.defineProperty(Notification, "permission", { value: "granted" });
    navigator.serviceWorker.getRegistration = async () => ({
      pushManager: { getSubscription: async () => ({ endpoint }) },
    });
  }, endpoint);
  const devices = [{ current: false, endpointHash }, { current: true, endpointHash: "old-endpoint" }];
  const state = await workspace(page, { devices });
  await page.locator('[data-action="guide-toggle"]').click();
  const reminder = page.locator(".guide-step").nth(2);
  await expect(page.locator(".guide-count")).toHaveText("1/3");
  await expect(reminder).not.toHaveClass(/is-done/);
  devices[1].endpointHash = endpointHash;
  await page.reload();
  await page.locator('[data-action="guide-toggle"]').click();
  await expect(reminder).toHaveClass(/is-done/);
  await expect(page.locator(".guide-count")).toHaveText("2/3");
  expect(state.errors).toEqual([]);
});
