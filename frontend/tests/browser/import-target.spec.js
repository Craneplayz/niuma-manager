import { test, expect } from "@playwright/test";
import { importTargetRoutes } from "../import-target-fixtures.js";

async function open(page, source, overrides = {}, url = "/?page=import&importSource=" + source) {
  const routes = {
    ...importTargetRoutes(),
    "/api/auth/me": { user: { id: "synthetic", name: "合成用户", emailVerified: true } },
    "/api/workspace": { taskWriteOwner: "synthetic", tasks: { value: [], version: 1 } },
    "/api/sources/sync-schedule": { contract_version: "source-sync/0.1", enabled: false, available: true, interval_minutes: 60, revision: 0 },
    "/api/recognition/text-jobs": { jobs: [] },
    ...overrides,
  };
  await page.route("**/api/**", route => route.fulfill({ json: routes[new URL(route.request().url()).pathname] ?? {} }));
  await page.goto(url);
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

test("a mail receipt counts only new items while history still links both sources", async ({ page }) => {
  const routes = importTargetRoutes();
  const batch = routes["/api/recognition/batches"].find(entry => entry.importId === "mc_chosen");
  batch.items.push({ id: "merged", state: "applied", version: 1, candidate: { title: "归还借书" } });
  const value = batch.items.map(item => ({
    id: "task-" + item.id, title: item.candidate.title, status: "not_started",
    recognitionHistory: [{ storageId: item.id, requestId: batch.request.request_id, action: "create" }],
  }));
  routes["/api/workspace"] = { taskWriteOwner: "synthetic", tasks: { value, version: 2 } };
  await open(page, "mail", routes);
  const receipt = page.locator('[data-history-target="mc_chosen"]');
  await expect(receipt).toContainText("新增 1 项");
  await receipt.click();
  const row = page.locator("[data-history-highlight]");
  await expect(row).toContainText("新增与合并 2 项");
  await expect(row.locator(".sync-result-title")).toHaveText(["交实验报告", "归还借书"]);
  await expect(row.locator(".sync-item-status")).toHaveText(["未完成", "未完成"]);
  await page.screenshot({ path: test.info().outputPath("mail-mixed-history.png"), fullPage: true });
});

test("task alert opens the failed teaching run without showing internal details", async ({ page }) => {
  const { syncRun } = await import("../sync-fixtures.js");
  const run = syncRun({ id: "teach:login", state: "failed", states: [] });
  run.error = { code: "collection_failed", collection_failure: { stage: "login", code: "operation_failed" },
    diagnostics: '{"filename":"PRIVATE"}' };
  await open(page, "teaching", {
    "/api/sources/sync-runs": { contract_version: "source-sync/0.1", runs: [run] },
    "/api/sources/sync-runs/teach%3Alogin": run,
  }, "/");
  await page.locator('.teaching-sync-alert [data-history-target="teach:login"]').click();
  const target = page.locator("[data-history-highlight]");
  await expect(target).toHaveAttribute("data-history-entry", run.run_id);
  await expect(target).toContainText(/登录没有成功.*学校网站.*管理连接/);
  await expect(target).not.toContainText(/PRIVATE|filename|诊断详情/);
});
