import { expect } from "@playwright/test";

// Navigation helpers for the app shell. The sidebar (wide) and the task-range
// chips (narrow) list task views; the calendar is a view switch on 全部任务;
// import sources live under 设置, reached from the account entry or 我的 tab.
const mobile = page => page.locator(".tab-bar").isVisible();
const settingsKeys = new Set(["teaching", "public", "history"]);

async function openSettings(page) {
  if (await mobile(page)) await page.locator('.tab-bar [data-nav="settings"]').click();
  else {
    await expect(page.locator(".sidebar #save-status")).not.toHaveText("连接中…");
    await page.locator(".sidebar .account-entry").click();
  }
  await expect(page.locator(".settings-page")).toBeVisible();
}

export async function openNav(page, key) {
  if (key === "settings") return openSettings(page);
  if (settingsKeys.has(key)) {
    await openSettings(page);
    await page.locator(`.settings-page [data-nav="${key}"]`).click();
    return;
  }
  if (key === "calendar" || key === "notices") {
    await openNav(page, "all");
    if (key === "calendar") await page.locator('[data-task-view="calendar"]').click();
    else {
      if (await page.locator('[data-task-view="list"][aria-pressed="false"]').count()) await page.locator('[data-task-view="list"]').click();
      if (!await page.locator("#kind-filter").isVisible()) await page.locator('[data-action="filter-toggle"]').click();
      await page.locator("#kind-filter").selectOption("notice");
      // Fold the filters again so the sticky toolbar does not cover the rows.
      await page.locator('[data-action="filter-toggle"]').click();
      await expect(page.locator("#kind-filter")).toHaveCount(0);
    }
    return;
  }
  if (!await mobile(page)) await page.locator(`.sidebar [data-nav="${key}"]`).click();
  else {
    if (!await page.locator(".scope-chips").isVisible()) await page.locator('.tab-bar [data-nav="all"]').click();
    await page.locator(`.scope-chips [data-nav="${key}"]`).click();
  }
  // 全部任务 remembers the calendar view; callers asking for "all" mean the list.
  const list = page.locator('[data-task-view="list"][aria-pressed="false"]');
  if (key === "all" && await list.count()) await list.click();
}

// Signed out: opens the login dialog and returns it. Signed in: opens the
// settings page and returns it.
export async function openAccount(page) {
  if (await mobile(page)) {
    await page.locator('.tab-bar [data-nav="settings"]').click();
    const signIn = page.locator('.settings-signin [data-account-action="open"]');
    if (await signIn.isVisible()) {
      await signIn.click();
      return page.locator("#dialog");
    }
    return page.locator(".settings-page");
  }
  // The entry becomes a settings link once the session has loaded.
  await expect(page.locator(".sidebar #save-status")).not.toHaveText("连接中…");
  await page.locator(".sidebar .account-entry").click();
  await expect(page.locator("#dialog[open], .settings-page .account-summary").first()).toBeVisible();
  return await page.locator("#dialog[open]").isVisible() ? page.locator("#dialog") : page.locator(".settings-page");
}

export const accountEntry = page => page.locator(".sidebar .account-entry, .tab-bar [data-nav=settings]").locator("visible=true");
export const addTaskButton = page => page.locator(".sidebar .sidebar-add, .tab-bar .tab-add").locator("visible=true");

export const openTrash = page => openNav(page, "trash");

export async function openTool(page, action) {
  if (action === "open-focus") { await page.locator("#focus-launcher").click(); return; }
  await openSettings(page);
  await page.locator(`.settings-page [data-action="${action}"], .settings-page [data-account-action="${action === "open-reminders" ? "system-push" : action}"]`).first().click();
}
