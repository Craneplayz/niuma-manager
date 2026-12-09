import { test, expect } from "@playwright/test";
import { openNav } from "./shell.js";

async function workspace(page, focusSnapshot) {
  await page.clock.setFixedTime(new Date("2026-10-29T04:00:00Z"));
  await page.route("**/api/**", async route => {
    const { pathname: path } = new URL(route.request().url());
    let value;
    if (path === "/api/auth/me") value = { user: { id: "focus-dock-browser", name: "合成账号", email: "focus@example.test", emailVerified: true } };
    else if (path === "/api/workspace") value = { taskWriteOwner: "focus-dock-browser", focus: focusSnapshot(), tasks: { version: 1, value: [] }, trash: { version: 1, value: [] } };
    else if (path === "/api/version") value = { environment: "test", revision: "focus-dock-synthetic" };
    else if (path === "/api/usage/visit") value = { offerRating: false };
    else if (path === "/api/sources/credentials") value = { configured: false };
    else return route.fulfill({ status: 404, json: { error: "Unknown synthetic API" } });
    await route.fulfill({ json: value });
  });
  await page.goto("/");
  await expect(page.locator(".loading-state")).toHaveCount(0);
}

test("the dock follows newer paused and cleared workspace snapshots without reloading", async ({ page }) => {
  let focus={version:1,value:{duration:1500,remaining:1500,running:true,endsAt:Date.parse("2026-10-29T04:20:00Z"),taskId:""}};
  await workspace(page, () => focus);
  const launcher=page.locator("#focus-launcher");
  await launcher.click();
  const panel=page.getByRole("dialog",{name:"专注计时"});
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  await panel.getByRole("button",{name:"关闭专注计时"}).click();
  await expect(launcher.locator(".focus-launcher-time")).toHaveText("20:00");
  focus={version:2,value:{...focus.value,running:false,remaining:1240}};
  const actual=await page.evaluate(async()=>{
    const store=await import('/src/team-store.js');
    await store.refreshStore();
    return store.storedFocus("focus-dock-browser")?.value;
  });
  expect(actual).toMatchObject({running:false,remaining:1240});
  await page.clock.setFixedTime(new Date("2026-10-29T04:01:00Z"));
  await expect(launcher.locator(".focus-launcher-time")).toHaveText("20:40");
  await expect(launcher).toHaveClass(/is-paused/,{timeout:1500});
  await page.clock.setFixedTime(new Date("2026-10-29T04:02:00Z"));
  await expect(launcher.locator(".focus-launcher-time")).toHaveText("20:40");
  focus = { version: 3, value: null };
  await page.evaluate(async () => (await import("/src/team-store.js")).refreshStore());
  // A normal page interaction re-renders the launcher even though its paused tick is idle.
  await openNav(page, "settings");
  await expect(launcher).not.toHaveClass(/is-live/);
});
