import { test, expect } from "@playwright/test";
import { openAccount } from "./shell.js";

const user = { id: "pairing-synthetic", name: "合成账号", emailVerified: true };
const code = "A".repeat(43);

async function openPhone(page) {
  const state = { connections: [], pairs: [], reads: 0 };
  await page.route("**/api/**", async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    let value = {}, status = 200;
    if (path.startsWith("/api/phone-calendar")) expect(url.searchParams.get("owner")).toBe(user.id);
    if (path === "/api/auth/me") value = { user };
    else if (path === "/api/workspace") value = { tasks: { version: 1, value: [] } };
    else if (path === "/api/phone-calendar" && request.method() === "GET") {
      state.reads++;
      value = { secure: true, connections: state.connections, skippedStudyPlans: 0 };
    } else if (path === "/api/phone-calendar/pair") {
      const body = request.postDataJSON();
      state.pairs.push(body);
      value = { id: "nm-pair" + state.pairs.length, url: "https://niuma.example.test/calendar-subscribe.html#" + code,
        expires: Math.floor(Date.now() / 1000) + 600 };
      status = 201;
    }
    else if (path === "/api/version") value = { environment: "test", revision: "synthetic", managed: true };
    else if (path === "/api/usage/visit") value = { offerRating: false };
    else if (path === "/api/usage/guest-visit") value = {};
    else if (path === "/api/recognition/batches") value = [];
    else if (path === "/api/recognition/task-evidence") value = { evidence: [] };
    else if (path === "/api/sources/credentials") value = { configured: false };
    else if (path === "/api/sources/sync-runs") value = { contract_version: "source-sync/0.1", runs: [] };
    else if (path === "/api/sources/sync-schedule") value = { contract_version: "source-sync/0.1", enabled: false, available: true, revision: 0, interval_minutes: 60, sources: ["teaching_web"] };
    else if (path === "/api/mail/accounts") value = { accounts: [], limit: 3 };
    else if (path === "/api/sources/public/imports") value = { contract_version: "import-history/0.1", imports: [] };
    else if (path === "/api/tasks/duplicates/summary") value = { items: [] };
    else throw new Error("Unmocked API: " + path);
    await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(value) });
  });
  await page.goto("/");
  await expect(page.locator(".loading-state")).toHaveCount(0);
  const settings = await openAccount(page);
  await settings.locator('[data-account-action="phone-open"]').click();
  const panel = page.locator("[data-phone-calendar]");
  await expect(panel.locator(".phone-modes")).toBeVisible();
  await panel.getByRole("button", { name: "只读订阅或一次导入" }).click();
  return { state, panel };
}

const drawn = canvas => canvas.evaluate(node => {
  const pixels = node.getContext("2d").getImageData(0, 0, node.width, node.height).data;
  let dark = 0;
  for (let i = 0; i < pixels.length; i += 4) if (pixels[i] < 80 && pixels[i + 3] > 0) dark++;
  return dark;
});

test("a computer shows a scope-bound subscription code and notices when the phone claims it", async ({ page }) => {
  const { state, panel } = await openPhone(page);
  await panel.locator('[name="phone-create-scope-study"]').check();
  await panel.getByRole("button", { name: "扫码订阅" }).click();
  const canvas = panel.locator("[data-phone-subscribe-code]");
  await expect(canvas).toBeVisible();
  await expect.poll(() => drawn(canvas)).toBeGreaterThan(500);
  expect(state.pairs).toEqual([{ includeStudyPlans: true, includeActivities: false }]);
  // The scope is fixed into the code, so its boxes are not offered again while it shows.
  await expect(panel.locator('[name="phone-create-scope-study"]')).toHaveCount(0);
  await expect(panel.getByRole("button", { name: "更新订阅码" })).toBeFocused();

  const reads = state.reads;
  state.connections.push({ id: "nm-pair1", kind: "feed", created: Math.floor(Date.now() / 1000), lastContact: null,
    includeStudyPlans: true, includeActivities: false, scopeVersion: 1 });
  await expect(panel.getByText(/手机已领取订阅（截止日期 · 学习安排）/)).toBeVisible({ timeout: 8000 });
  expect(state.reads).toBeGreaterThan(reads);
  await expect(canvas).toHaveCount(0);
  await expect(panel.locator(".phone-connections")).toContainText("只读订阅 · air1");
});

test("an updated code replaces the shown one, and closing the panel stops looking for a claim", async ({ page }) => {
  const { state, panel } = await openPhone(page);
  await panel.getByRole("button", { name: "扫码订阅" }).click();
  await expect.poll(() => drawn(panel.locator("[data-phone-subscribe-code]"))).toBeGreaterThan(500);
  await panel.getByRole("button", { name: "更新订阅码" }).click();
  await expect.poll(() => state.pairs.length).toBe(2);
  await expect.poll(() => drawn(panel.locator("[data-phone-subscribe-code]"))).toBeGreaterThan(500);
  await panel.locator('[data-account-action="close"]').click();
  await expect(panel).toBeHidden();
  const reads = state.reads;
  await page.waitForTimeout(6000);
  expect(state.reads).toBe(reads);
});

test("the pickup page explains where to get a code when opened without one", async ({ page }) => {
  await page.goto("/calendar-subscribe.html");
  await expect(page.locator("[data-subscribe-status]")).toContainText("手机日历 → 只读订阅或一次导入");
  await expect(page.locator("[data-subscribe-claim]")).toBeHidden();
});
