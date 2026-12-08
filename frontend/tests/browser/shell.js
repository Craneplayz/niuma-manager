import { expect } from "@playwright/test";

// Navigation helpers for the app shell: a sidebar on wide layouts, and a bottom
// tab bar plus task-range chips on narrow ones.
const mobile = page => page.locator(".tab-bar").isVisible();
const tabKeys = new Set(["all", "calendar", "teaching", "public", "settings"]);

export async function openNav(page, key) {
  if (!await mobile(page)) {
    await page.locator(`.sidebar [data-nav="${key}"]`).click();
    return;
  }
  if (tabKeys.has(key)) {
    const tab = key === "teaching" || key === "public"
      ? page.locator('.tab-bar [data-nav="teaching"], .tab-bar [data-nav="public"]')
      : page.locator(`.tab-bar [data-nav="${key}"]`);
    await tab.click();
    if ((key === "teaching" || key === "public") && !await page.locator(`.import-source-switch [data-import-source="${key}"][aria-pressed="true"]`).count())
      await page.locator(`.import-source-switch [data-import-source="${key}"]`).click();
    return;
  }
  if (!await page.locator(".scope-chips").isVisible()) await page.locator('.tab-bar [data-nav="all"]').click();
  await page.locator(`.scope-chips [data-nav="${key}"]`).click();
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

export async function openTrash(page) {
  const sidebar = page.locator('.sidebar [data-action="open-trash"]');
  if (await sidebar.isVisible()) await sidebar.click();
  else {
    if (!await page.locator(".scope-chips").isVisible()) await page.locator('.tab-bar [data-nav="all"]').click();
    await page.locator('.scope-chips [data-action="open-trash"]').click();
  }
}

export async function openTool(page, action) {
  const sidebar = page.locator(`.sidebar [data-action="${action}"]`);
  if (await sidebar.isVisible()) { await sidebar.click(); return; }
  await openNav(page, "settings");
  await page.locator(`.settings-page [data-action="${action}"], .settings-page [data-account-action="${action === "open-reminders" ? "system-push" : action}"]`).first().click();
}
