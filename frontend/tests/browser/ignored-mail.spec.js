import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";
import { delimiter, join, resolve } from "node:path";

// MailCase uses an isolated SQLite database, an in-memory inbox and a synthetic recognizer.
const setup = `
import json, sys, time
import app, mail_trial
from test_mail_import import MailCase
# HTTP handlers can still be logging when setup returns. Reserve stdout for READY.
ready_out = sys.stdout
sys.stdout = sys.stderr
case = MailCase()
try:
    case.setUp()
    aid = case.bind()
    case.box.put(99, time.time(), "装订舞台图纸。请按原版式提交。")
    mail_trial.run(case.path, aid, app.ApiError)
    case.assertEqual(case.api(f"/mail/accounts/{aid}/trial/decision",
        dict(add_item_ids=[], missed_mail_ids=[], skipped=True))[0], 200)
    case.box.put(100, time.time(), "过期报名")
    case.check(aid, time.time() + 3600)
    case.assertEqual(case.api(f"/mail/accounts/{aid}/remove", {})[0], 200)
    case.assertEqual(case.api("/recognition/batches"), (200, []))
    case.model.reset_mock()
    print("READY " + json.dumps([case.base[:-4], app.runtime_environment.cookie_name()]), file=ready_out, flush=True)
    if sys.stdin.readline().strip() == "verify":
        case.model.assert_not_called()
        case.assertEqual(len(case.tasks()), 1)
        case.assertEqual(case.tasks()[0]["due"]["date"], "2020-01-02")
finally:
    case.doCleanups()
`;

test("skipped trial and quiet check remain recoverable without manufacturing a receipt", async ({ page, context, baseURL }, info) => {
  const root = resolve("..");
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^(NIUMA_|DDL_|VITE_|WECHAT_)/.test(key)));
  env.PYTHONPATH = [root, join(root, "server")].join(delimiter);
  env.NIUMA_ALLOWED_ORIGINS = baseURL;
  const child = spawn(process.env.NIUMA_TEST_PYTHON || "python3", ["-u", "-c", setup], { cwd: root, env });
  const exited = once(child, "exit");
  let errors = "", verified = false;
  child.stderr.on("data", data => { errors += data; });
  try {
    const lines = createInterface({ input: child.stdout });
    let origin, name;
    for await (const line of lines) {
      if (line.startsWith("READY ")) { [origin, name] = JSON.parse(line.slice(6)); break; }
    }
    expect(origin, errors).toBeTruthy();
    await context.addCookies([{ name, value: "a", url: baseURL }]);
    let reads = 0, writes = 0;
    await page.route("**/api/**", route => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith("/ignored-items")) reads++;
      if (url.pathname.endsWith("/resolve")) writes++;
      return route.continue({ url: origin + url.pathname + url.search });
    });
    await page.goto("/?page=import&importSource=history");
    const mail = page.locator('[data-history-group="mail"]');
    await mail.locator(":scope > summary").click();
    await expect(mail.locator("[data-history-entry]")).toHaveCount(0);
    expect(reads).toBe(0);
    await mail.getByRole("button", { name: "查看可补加事项" }).click();
    const panel = mail.locator("#mail-recovery-items");
    await expect(panel.locator("li")).toHaveCount(2);
    expect(reads).toBe(1);
    await expect(panel).toContainText("装订舞台图纸");
    await expect(panel).toContainText("2020-01-02");
    await panel.locator("li").filter({ hasText: "装订舞台图纸" }).locator("summary").click();
    await expect(panel.getByText("装订舞台图纸。请按原版式提交。")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    const title = await page.locator("#page-title").boundingBox();
    const refresh = await page.locator('[data-import-action="refresh"]').boundingBox();
    expect(title.x + title.width <= refresh.x || title.y + title.height <= refresh.y).toBe(true);
    await page.screenshot({ path: info.outputPath("mail-recovery.png"), fullPage: true });
    const add = panel.getByRole("button", { name: "加入过期报名" });
    await add.click();
    await page.locator('[data-confirm-answer="no"]').click();
    expect(writes).toBe(0);
    await add.click();
    await page.locator('[data-confirm-answer="yes"]').click();
    await expect(panel.locator("li")).toHaveCount(1);
    await expect(add).toHaveCount(0);
    expect(writes).toBe(1);
    await page.reload();
    await mail.locator(":scope > summary").click();
    await mail.getByRole("button", { name: "查看可补加事项" }).click();
    await expect(panel.locator("li")).toHaveCount(1);
    await expect(panel).not.toContainText("过期报名");
    await expect(mail.locator("[data-history-entry]")).toHaveCount(0);
    verified = true;
  } finally {
    await page.close();
    if (child.exitCode === null) child.stdin.end(verified ? "verify\n" : "\n");
    const [code] = await exited;
    if (verified) expect(code, errors).toBe(0);
  }
});
