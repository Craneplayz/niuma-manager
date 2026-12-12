import { test, expect } from "@playwright/test";
import { importTargetRoutes } from "../import-target-fixtures.js";

async function open(page, source) {
  const routes = {
    ...importTargetRoutes(),
    "/api/auth/me": { user: { id: "synthetic", name: "合成用户", emailVerified: true } },
    "/api/workspace": { taskWriteOwner: "synthetic", tasks: { value: [], version: 1 } },
    "/api/sources/sync-schedule": { contract_version: "source-sync/0.1", enabled: false, available: true, interval_minutes: 60, revision: 0 },
    "/api/recognition/text-jobs": { jobs: [] },
  };
  await page.route("**/api/**", route => route.fulfill({ json: routes[new URL(route.request().url()).pathname] ?? {} }));
  await page.goto("/?page=import&importSource=" + source);
}

for (const [source, id, summary, group, result] of [
  ["teaching", "teach:chosen", "新增 3 项 · 1 条失败", "teaching", "模型未在规定时间内完成识别"],
  ["mail", "mc_chosen", "新增 1 项", "mail:ma_one", "交实验报告"],
]) {
  test(source + " status opens the exact receipt with its first result expanded", async ({ page }) => {
    await open(page, source);
    const link = page.locator(`[data-history-target="${id}"]`);
    await expect(link).toContainText(summary);
    await link.click();
    const row = page.locator("[data-history-highlight]");
    await expect(row).toHaveCount(1);
    await expect(row).toHaveAttribute("data-history-entry", id);
    await expect(row).toBeInViewport();
    await expect(page.locator(`[data-history-group="${group}"]`)).toHaveJSProperty("open", true);
    await expect(row.locator(".sync-category[aria-expanded=true]")).toHaveCount(1);
    await expect(row).toContainText(result);
  });
}
