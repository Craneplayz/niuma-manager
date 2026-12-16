import { test, expect } from "@playwright/test";
import { openNav } from "./shell.js";
import { createHash } from "node:crypto";

const teachingTask = { id: "synced-1", title: "教学网同步来的作业", due: "2026-11-02", dueTime: "23:59", course: "高等数学", category: "课程作业", priority: "medium", status: "not_started", source: "教学网", subtasks: [], plans: [], createdAt: "2026-10-28T00:00:00Z" };

async function workspace(page, { connected = true, devices = [], tasks = [teachingTask], mailAccounts = [], beforeReply } = {}) {
  const runs = [];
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
    else if (path === "/api/recognition/batches") value = [];
    else if (path === "/api/recognition/text-jobs" && request.method() === "POST") {
      const body = request.postDataJSON();
      submitted.push(body);
      value = { contract_version: "text-import-jobs/0.1", jobs: [{ request_id: body.request_id, state: "queued" }] };
    } else if (path.startsWith("/api/recognition/text-jobs/")) {
      const id = decodeURIComponent(path.split("/").pop());
      value = { contract_version: "text-import-jobs/0.1", jobs: [{ request_id: id, state: "queued" }] };
    } else if (path === "/api/recognition/text-jobs") value = { contract_version: "text-import-jobs/0.1", jobs: [] };
    else if (path === "/api/recognition/task-evidence") value = { evidence: [] };
    else if (path === "/api/sources/credentials" && request.method() === "POST") { connected = true; value = { configured: true, username: request.postDataJSON().username }; }
    else if (path === "/api/sources/credentials") value = connected ? { configured: true, username: "2400000000" } : { configured: false };
    else if (path === "/api/sources/sync-runs" && request.method() === "POST") {
      value = { contract_version: "source-sync/0.1", run_id: "guide-run", state: "queued", revision: 0, skipped: 0, records: [], counts: { queued: 0, running: 0, succeeded: 0, failed: 0, incomplete: 0, cancelled: 0, interrupted: 0, total: 0, skipped: 0, added: 0 } };
      runs.push(value);
    }
    else if (path === "/api/sources/sync-runs") value = { contract_version: "source-sync/0.1", runs };
    else if (path.startsWith("/api/sources/sync-runs/")) value = runs[0];
    // A freshly connected account has not switched the sync on yet.
    else if (path === "/api/sources/sync-schedule") value = { contract_version: "source-sync/0.1", enabled: connected, available: true, revision: 0, interval_minutes: 60, sources: ["teaching_web"] };
    else if (path === "/api/materials/imports") value = { jobs: [] };
    else if (path === "/api/sources/public/imports") value = { imports: [] };
    else if (path === "/api/mail/accounts") value = { accounts: mailAccounts, limit: 5 };
    else if (path === "/api/tasks/duplicates/summary") value = { items: [] };
    else if (/^\/api\/tasks\/[^/]+\/duplicates$/.test(path)) value = { task_id: decodeURIComponent(path.split("/")[3]), items: [], sources: [], decisions: [] };
    else { unknown.push(path); return route.fulfill({ status: 404, json: { error: "Unknown synthetic API" } }); }
    if (beforeReply) await beforeReply(path);
    await route.fulfill({ json: value });
  });
  await page.goto("/");
  await expect(page.locator(".loading-state")).toHaveCount(0);
  return { unknown, errors, submitted };
}

const taskStep = page => page.locator(".guide-step").filter({ hasText: "试着添加一个任务" });

test("first paint and other steps stay available while mailbox and teaching status load", async ({ page }) => {
  const release = {}, reads = { "/api/mail/accounts": 0, "/api/sources/credentials": 0 };
  const state = await workspace(page, {
    connected: false, mailAccounts: [{ account_id: "ma_guide", trial: { state: "ready", decided: true } }],
    beforeReply(path) {
      if (path in reads) {
        reads[path]++;
        return new Promise(resolve => { release[path] = resolve; });
      }
    },
  });
  await page.locator('[data-action="guide-toggle"]').click();
  const step = title => page.locator(".guide-step").filter({ hasText: title });
  const mail = step("绑定邮箱"), teaching = step("连接教学网");
  await expect(mail.getByRole("button", { name: "绑定邮箱 查看" })).toBeVisible();
  await expect(teaching.getByRole("button", { name: "连接教学网 查看" })).toBeVisible();
  await expect(taskStep(page)).toContainText("试一试");
  await expect(page.locator(".guide-count")).toHaveCount(0);
  const taskTop = () => taskStep(page).evaluate(element => element.getBoundingClientRect().top);
  const before = await taskTop();
  await expect.poll(() => Object.keys(release).length).toBe(2);
  release["/api/mail/accounts"]();
  await expect(mail).toContainText("管理邮箱");
  await expect(teaching).toHaveAttribute("aria-busy", "true");
  await expect(page.locator(".guide-count")).toHaveCount(0);
  release["/api/sources/credentials"]();
  await expect(teaching).toContainText("去连接");
  await expect(page.locator(".guide-count")).toHaveText("1/4");
  expect(Math.abs(await taskTop() - before)).toBeLessThan(2);
  await expect(page.locator(".coach")).toHaveCount(0);
  expect(reads).toEqual({ "/api/mail/accounts": 1, "/api/sources/credentials": 1 });
  expect(state.errors).toEqual([]);
});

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

test("synced tasks do not tick the task step; the step opens a ready-to-add example", async ({ page }) => {
  const state = await workspace(page);
  await page.locator('[data-action="guide-toggle"]').click();
  await expect(taskStep(page)).not.toHaveClass(/is-done/);
  await expect(taskStep(page)).toContainText("试着添加一个任务");

  await taskStep(page).locator(".guide-card").click();
  const input = page.locator("#quick-text");
  await expect(input).toBeFocused();
  await expect(input).toHaveValue("今天只做简单尝试，明天早晨8点我想仔细瞅瞅这个牛马管理器究竟有什么厉害的功能");
  // Selected, so typing replaces the example while 加入 keeps it.
  const [start, end, length] = await input.evaluate(element => [element.selectionStart, element.selectionEnd, element.value.length]);
  expect([start, end]).toEqual([0, length]);

  await page.locator(".quick-submit").click();
  await expect(page.locator("#task-drawer")).not.toBeVisible();

  // Having tried it once, the user is shown where adding lives from now on.
  const coach = page.locator(".coach-card");
  await expect(coach).toContainText("以后从这里添加任务");
  await page.mouse.click(5, 5);
  await expect(page.locator(".coach")).toHaveCount(1);
  await expect(page.locator("#task-drawer")).not.toBeVisible();
  await page.locator(".sidebar .sidebar-add:visible, .tab-bar .tab-add:visible").first().click();
  await expect(page.locator(".coach")).toHaveCount(0);
  await expect(page.locator("#quick-text")).toHaveValue("");
  await page.keyboard.press("Escape");
  await expect(page.locator("#task-drawer")).not.toBeVisible();
  expect(state.submitted).toHaveLength(1);
  expect(state.submitted[0].text ?? JSON.stringify(state.submitted[0])).toContain("牛马管理器究竟有什么厉害的功能");
  if (!(await taskStep(page).isVisible())) await page.locator('[data-action="guide-toggle"]').click();
  await expect(taskStep(page)).toHaveClass(/is-done/);

  await page.reload();
  await expect(page.locator(".loading-state")).toHaveCount(0);
  await page.locator('[data-action="guide-toggle"]').click();
  await expect(taskStep(page)).toHaveClass(/is-done/);
  await expect(page.locator(".coach")).toHaveCount(0);
  await page.locator('[data-action="guide-close"]').click();
  await openNav(page, "settings");
  await page.locator('[data-action="guide-reset"]').click();
  await expect(taskStep(page)).toHaveClass(/is-done/);
  await taskStep(page).locator(".guide-card").click();
  await expect(page.locator("#quick-text")).toHaveValue("");
  expect(state.unknown).toEqual([]);
  expect(state.errors).toEqual([]);
});

test("a finished step replays the walk to its entry in settings", async ({ page }) => {
  const state = await workspace(page);
  await page.locator('[data-action="guide-toggle"]').click();
  const teaching = page.locator(".guide-step").first();
  await expect(teaching).toHaveClass(/is-done/);
  await teaching.getByRole("button", { name: "连接教学网：入口在哪" }).click();

  const card = page.locator(".coach-card");
  await expect(card).toContainText("以后去哪儿找教学网？");
  await expect(card).toContainText("1 / 3");
  // Only the lit entry is reachable while the tour waits for it.
  await page.locator(".sidebar .account-entry:visible, .tab-bar [data-nav='settings']:visible").first().click();
  await expect(page.locator(".settings-page")).toBeVisible();
  await expect(card).toContainText("教学网同步");
  await expect(card).toContainText("2 / 3");
  await card.getByRole("button", { name: "下一步" }).click();
  await expect(card).toContainText("教学网账号");
  await card.getByRole("button", { name: "知道了" }).click();
  await expect(page.locator(".coach")).toHaveCount(0);
  expect(state.unknown).toEqual([]);
  expect(state.errors).toEqual([]);
});

test("Escape skips a tour and leaves the page usable", async ({ page }) => {
  const state = await workspace(page);
  await page.locator('[data-action="guide-toggle"]').click();
  await page.locator(".guide-step").first().getByRole("button", { name: "连接教学网：入口在哪" }).click();
  await expect(page.locator(".coach-card")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator(".coach")).toHaveCount(0);
  await page.locator('[data-action="guide-toggle"]').click();
  await expect(page.locator(".guide-steps")).toHaveCount(0);
  expect(state.errors).toEqual([]);
});

async function connectTeaching(page) {
  await page.locator('[data-action="guide-toggle"]').click();
  await page.locator('[data-action="guide-teaching"]').click();
  const form = page.locator('form[data-import-form="credentials"]');
  await form.locator('input[name="username"]').fill("2400000000");
  await form.locator('input[name="password"]').fill("synthetic-password");
  await form.getByRole("button", { name: "保存连接" }).click();
  await expect(page.locator("#dialog")).not.toBeVisible();
}

test("connecting the teaching site first helps start the sync, then shows where it lives", async ({ page }) => {
  const state = await workspace(page, { connected: false });
  await connectTeaching(page);
  // Saving the account does not finish the tour: the sync is still off.
  const card = page.locator(".coach-card");
  await expect(card).toContainText("最后一步：开启同步");
  await expect(card).not.toContainText("以后去哪儿找教学网？");
  // Choosing a frequency inside the lit controls keeps the step open.
  await page.locator("#teaching-frequency").selectOption("once");
  await expect(card).toContainText("最后一步：开启同步");
  await page.locator('.teaching-controls [data-import-action="sync"]').click();
  await expect(card).toContainText("同步已开启");
  await card.getByRole("button", { name: "下一步" }).click();
  await expect(card).toContainText("以后去哪儿找教学网？");
  await page.keyboard.press("Escape");

  // A tour runs once: reloading does not bring it back.
  await page.reload();
  await expect(page.locator(".loading-state")).toHaveCount(0);
  await page.waitForTimeout(900);
  await expect(page.locator(".coach")).toHaveCount(0);
  expect(state.unknown).toEqual([]);
  expect(state.errors).toEqual([]);
});

test("the mailbox guide step reflects the account's trial decision", async ({ page }) => {
  const mailAccounts = [{ account_id: "ma_guide", trial: { state: "ready", decided: false } }];
  const state = await workspace(page, { mailAccounts });
  const toggle = page.locator('[data-action="guide-toggle"]');
  const step = page.locator(".guide-step").filter({ hasText: "绑定邮箱" });
  await toggle.click();
  await expect(step.locator('[data-action="guide-mail"]')).toBeVisible();
  mailAccounts[0].trial.decided = true;
  await page.reload();
  await toggle.click();
  await expect(step.locator('[data-nav="mail"]')).toBeVisible();
  await expect(step).toHaveClass(/is-done/);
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
  const reminder = page.locator(".guide-step").filter({ hasText: "开启作业提醒" });
  await expect(page.locator(".guide-count")).toHaveText("1/4");
  await expect(reminder).not.toHaveClass(/is-done/);
  devices[1].endpointHash = endpointHash;
  await page.reload();
  await page.locator('[data-action="guide-toggle"]').click();
  await expect(reminder).toHaveClass(/is-done/);
  await expect(page.locator(".guide-count")).toHaveText("2/4");
  expect(state.errors).toEqual([]);
});

test("keyboard guiding permits the lit entry but not other controls, and restores focus", async ({ page }) => {
  const state = await workspace(page);
  await page.locator('[data-action="guide-toggle"]').click();
  const entry = page.locator(".guide-step").first().getByRole("button", { name: "连接教学网：入口在哪" });
  const card = page.locator(".coach-card"), skip = card.getByRole("button", { name: "跳过" });
  const settings = page.locator(".sidebar .account-entry:visible, .tab-bar [data-nav='settings']:visible").first();
  await entry.click();
  await expect(card).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(settings).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(skip).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(settings).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(card).toHaveCount(0);
  await expect(entry).toBeFocused();
  await expect(page.locator(".settings-page")).toHaveCount(0);
  await expect(page.locator("#dialog")).not.toBeVisible();
  await page.keyboard.press("Enter");
  await expect(card).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(skip).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(settings).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator(".settings-page")).toBeVisible();
  await expect(card).toContainText("2 / 3");
  await page.keyboard.press("Escape");
  await expect(page.locator(".coach")).toHaveCount(0);
  expect(state.errors).toEqual([]);
});

test("sidebar shortcuts cannot move focus outside an entry tour", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await workspace(page);
  await page.locator('[data-action="guide-toggle"]').click();
  const entry = page.getByRole("button", { name: "连接教学网：入口在哪" });
  const toggle = page.locator("#sidebar-toggle");
  await entry.click();
  const card = page.locator(".coach-card");
  await expect(card).toBeFocused();
  await page.keyboard.press("Control+b");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(card).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  const settings = page.locator(".sidebar .account-entry");
  await expect(settings).toBeFocused();
  await page.keyboard.press("Meta+b");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(settings).toBeFocused();
  await page.screenshot({ path: test.info().outputPath("tour-keyboard.png"), animations: "disabled" });
  await page.keyboard.press("Enter");
  await expect(card).toContainText("2 / 3");
  await page.keyboard.press("Escape");
  await expect(card).toHaveCount(0);
  await page.keyboard.press("Control+b");
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await page.keyboard.press("Meta+b");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(state.errors).toEqual([]);
});

function settingsAt(page, width) {
  return page.locator(width <= 700 ? ".tab-bar [data-nav='settings']" : ".sidebar .account-entry");
}

for (const [from, to, focusOld] of [[1440, 390, false], [390, 1440, true], [320, 1440, false]]) {
  test(`viewport switch ${from}→${to} keeps the current guide usable`, async ({ page }) => {
    await page.setViewportSize({ width: from, height: 900 });
    const state = await workspace(page);
    await page.locator('[data-action="guide-toggle"]').click();
    const entry = page.locator(".guide-step").first().getByRole("button", { name: "连接教学网：入口在哪" });
    const card = page.locator(".coach-card");
    await entry.click();
    await expect(card).toBeFocused();
    if (focusOld) {
      await page.keyboard.press("Shift+Tab");
      await expect(settingsAt(page,from)).toBeFocused();
    }
    const original = await card.elementHandle();
    await page.setViewportSize({ width: to, height: 900 });
    await expect(card).toContainText(to <= 700 ? "右下角" : "左下角");
    await expect(card).toContainText("1 / 3");
    expect(await original.evaluate(node => node.isConnected)).toBe(true);
    const settings = settingsAt(page,to);
    await expect.poll(async () => {
      const spot = await page.locator(".coach-spot").boundingBox(), target = await settings.boundingBox();
      return spot && target && Math.abs(spot.x - target.x + 6) < 1 && Math.abs(spot.y - target.y + 6) < 1;
    }).toBe(true);
    if (!focusOld) await page.keyboard.press("Shift+Tab");
    await expect(settings).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(card).toHaveCount(0);
    await expect(entry).toBeFocused();
    await page.keyboard.press("Enter");
    await page.keyboard.press("Shift+Tab");
    await expect(settings).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.locator(".settings-page")).toBeVisible();
    await expect(card).toContainText("2 / 3");
    expect(state.errors).toEqual([]);
  });
}

test("first sync can start once across a viewport change", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await workspace(page, { connected: false });
  let starts = 0;
  page.on("request", req => {
    if (req.method() === "POST" && new URL(req.url()).pathname === "/api/sources/sync-runs") starts++;
  });
  await connectTeaching(page);
  const card = page.locator(".coach-card");
  await expect(card).toContainText("最后一步：开启同步");
  await page.setViewportSize({ width: 390, height: 900 });
  await expect(card).toContainText("最后一步：开启同步");
  expect(starts).toBe(0);
  await page.locator("#teaching-frequency").selectOption("once");
  await page.locator('.teaching-controls [data-import-action="sync"]').click();
  await expect(card).toContainText("同步已开启");
  expect(starts).toBe(1);
  await card.getByRole("button", { name: "下一步" }).click();
  await expect(card).toContainText("右下角");
  await page.keyboard.press("Shift+Tab");
  await expect(settingsAt(page,390)).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator(".settings-page")).toBeVisible();
  await expect(card).toContainText("教学网同步");
  expect(starts).toBe(1);
  expect(state.errors).toEqual([]);
});

test("dismissing the checklist cancels a queued automatic entry tour", async ({ page }) => {
  await page.clock.install();
  await workspace(page);
  // Keep the 600 ms timer from firing while Playwright waits for the drawer to close.
  await page.clock.pauseAt(new Date("2026-10-29T04:00:05Z"));
  await page.locator('[data-action="guide-toggle"]').click();
  await taskStep(page).locator(".guide-card").click();
  await page.locator(".quick-submit").click();
  await expect(page.locator("#task-drawer")).not.toBeVisible();
  await page.clock.fastForward(500);
  await expect(page.locator(".coach")).toHaveCount(0);
  await page.locator('[data-action="guide-close"]').click();
  await expect(page.locator(".guide")).toHaveCount(0);
  await page.clock.fastForward(1000);
  await expect(page.locator(".coach")).toHaveCount(0);
  await openNav(page, "settings");
  await page.locator('[data-action="guide-reset"]').click();
  await page.clock.fastForward(1000);
  await expect(page.locator(".coach")).toHaveCount(0);
  await taskStep(page).getByRole("button", { name: /入口在哪/ }).click();
  await expect(page.locator(".coach-card")).toContainText("以后从这里添加任务");
});

test("Back before the teaching tour starts cancels the popup but keeps manual replay", async ({ page }) => {
  await page.clock.install();
  const state = await workspace(page, { connected: false });
  // Hold the 600 ms delay until navigation has finished.
  await page.clock.pauseAt(new Date("2026-10-29T04:00:05Z"));
  await connectTeaching(page);
  await expect(page.locator(".teaching-connection")).toContainText("已连接");
  await page.goBack();
  await expect(page.locator(".task-page")).toBeVisible();
  await page.clock.fastForward(1000);
  await expect(page.locator(".coach")).toHaveCount(0);
  await page.getByRole("button", { name: "连接教学网：入口在哪" }).click();
  await expect(page.locator(".coach-card")).toContainText("以后去哪儿找教学网？");
  expect(state.errors).toEqual([]);
});

test("browser Back leaves the tour when its settings target goes away", async ({ page }) => {
  await workspace(page);
  await page.locator('[data-action="guide-toggle"]').click();
  await page.getByRole("button", { name: "连接教学网：入口在哪" }).click();
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Enter");
  await expect(page.locator(".coach-card")).toContainText("2 / 3");
  await page.goBack();
  await expect(page.locator(".task-page")).toBeVisible();
  await expect(page.locator(".coach")).toHaveCount(0);
  await openNav(page, "settings");
  await expect(page.locator(".settings-page")).toBeVisible();
});

test("reopening a fully completed checklist still offers the individual tours", async ({ page }) => {
  const endpoint = "https://push.example.test/complete";
  await page.addInitScript(endpoint => {
    localStorage.setItem("niuma.guide.v1:guide-browser-user", JSON.stringify({ taskTried: true }));
    Object.defineProperty(Notification, "permission", { value: "granted" });
    navigator.serviceWorker.getRegistration = async () => ({
      pushManager: { getSubscription: async () => ({ endpoint }) },
    });
  }, endpoint);
  const devices = [{ current: true, endpointHash: createHash("sha256").update(endpoint).digest("hex") }];
  const mailAccounts = [{ account_id: "ma_guide", trial: { state: "ready", decided: true } }];
  await workspace(page, { devices, mailAccounts });
  await expect(page.locator(".guide-finished")).toBeVisible();
  await page.locator('[data-action="guide-close"]').click();
  await openNav(page, "settings");
  await page.locator('[data-action="guide-reset"]').click();
  await page.getByRole("button", { name: "连接教学网：入口在哪" }).click();
  await expect(page.locator(".coach-card")).toContainText("1 / 3");
  await page.keyboard.press("Escape");
  await expect(page.locator(".coach")).toHaveCount(0);
});

test("early teaching sync skips the start action in the queued tour", async ({ page }) => {
  await page.clock.install();
  await workspace(page, { connected: false });
  await page.clock.pauseAt(new Date("2026-10-29T04:00:05Z"));
  await connectTeaching(page);
  await page.locator("#teaching-frequency").selectOption("once");
  const sync = page.locator('.teaching-controls [data-import-action="sync"]');
  await sync.click();
  await expect(sync).toContainText("停止");
  await page.clock.fastForward(1000);
  await expect(page.locator(".coach-card")).toContainText("以后去哪儿找教学网");
  await expect(sync).toContainText("停止");
  await expect(page.locator('[data-source-sync-action="refresh"]')).toHaveCount(0);
  await page.screenshot({ path: test.info().outputPath("tour-after-start.png"), animations: "disabled" });
});

test("automatic tour skips setup while the first run is still being submitted", async ({ page }) => {
  await page.clock.install();
  await workspace(page, { connected: false });
  await page.clock.pauseAt(new Date("2026-10-29T04:00:05Z"));
  await connectTeaching(page);
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route("**/api/sources/sync-runs", async route => {
    if (route.request().method() === "POST") await pending;
    await route.fallback();
  });
  const button = page.locator('.teaching-controls [data-import-action="sync"]');
  try {
    await page.locator("#teaching-frequency").selectOption("once");
    await button.click();
    await expect(button).toBeDisabled();
    await page.clock.fastForward(1000);
    await expect(page.locator(".coach-card")).toContainText("以后去哪儿找教学网");
  } finally { release(); }
  await expect(button).toContainText("停止");
  await expect(page.locator(".coach-card")).toContainText("以后去哪儿找教学网");
  await expect(page.locator('[data-source-sync-action="refresh"]')).toHaveCount(0);
});

test("a saved schedule with a failed first run never guides the user to stop it", async ({ page }) => {
  const state = await workspace(page, { connected: false });
  await connectTeaching(page);
  const card = page.locator(".coach-card");
  await expect(card).toContainText("最后一步：开启同步");
  const settings = [];
  let starts = 0;
  await page.route("**/api/sources/sync-schedule", route => {
    if (route.request().method() !== "PUT") return route.fallback();
    const body = route.request().postDataJSON();
    settings.push(body.enabled);
    return route.fulfill({ json: { ...body, available: true, revision: 1 } });
  });
  await page.route("**/api/sources/sync-runs", route => {
    if (route.request().method() !== "POST") return route.fallback();
    starts++;
    return route.fulfill({ status: 503, json: { error: "暂时无法开始本次识别" } });
  });
  await page.locator("#teaching-frequency").selectOption("1440");
  await page.locator("#teaching-consent").check();
  await page.locator('[data-sync-intent="start"]').click();
  await expect(page.locator('[data-sync-intent="stop"]')).toBeEnabled();
  await expect(card).toHaveCount(0);
  await expect(page.locator('[data-source-sync-action="refresh"]')).toBeVisible();
  expect(settings).toEqual([true]);
  expect(starts).toBe(1);
  expect(state.errors).toEqual([]);
  expect(state.unknown).toEqual([]);
});

test("a rejected one-off run keeps the start step available for retry", async ({ page }) => {
  await workspace(page, { connected: false });
  await connectTeaching(page);
  const card = page.locator(".coach-card");
  await expect(card).toContainText("最后一步：开启同步");
  await page.route("**/api/sources/sync-runs", route =>
    route.fulfill({ status: 503, json: { error: "暂时无法开始本次识别" } }), { times: 1 });
  const start = page.locator('[data-sync-intent="start"]');
  await start.click();
  await expect(page.locator('[data-source-sync-action="refresh"]')).toBeVisible();
  await expect(card).toContainText("最后一步：开启同步");
  await start.click();
  await expect(card).toContainText("同步已开启");
});
