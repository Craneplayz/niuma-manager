import { test, expect } from "@playwright/test";

test("a later mailbox trial replaces old selections, same-round polling preserves them", async ({ page }) => {
  await page.clock.install();
  const account = { account_id: "box", address: "student@example.test", state: "active",
    counts: { added_tasks: 0, added_notices: 0 }, trial: { state: "ready", decided: false } };
  const replies = {
    "/api/auth/me": { user: { id: "student", name: "合成用户", emailVerified: true } },
    "/api/workspace": { taskWriteOwner: "student", tasks: { value: [], version: 1 } },
    "/api/mail/accounts": { accounts: [account], limit: 5 },
    "/api/mail/ignored-senders": { senders: [] },
    "/api/mail/providers": { providers: [], consent_version: "test" },
    "/api/mail/types": { types: [] },
    "/api/mail/profile": { types: {} },
  };
  let run = 1, reads = 0, failed = false;
  const decisions = [];
  await page.route("**/api/**", async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (path === "/api/mail/accounts/box/trial") {
      reads++;
      if (failed) return route.fulfill({ status: 503, json: { error: "unavailable" } });
      return route.fulfill({ json: { run, state: "ready", summary: { scanned: 1, items: 1 }, unextracted: [],
        items: [{ item_id: "item-" + run, title: "第" + run + "轮作业", mail: { subject: "作业通知" }, expired: false }] } });
    }
    if (path === "/api/mail/accounts/box/trial/decision") {
      const body = request.postDataJSON();
      decisions.push(body);
      if (body.run !== run) return route.fulfill({ status: 409, json: {
        error: { code: "trial_changed", message: "stale preview", retryable: false },
      } });
      account.trial.decided = true;
      return route.fulfill({ json: { decision: { missed_mail_ids: [] }, added_task_ids: ["a"] } });
    }
    if (request.method() !== "GET" && !path.startsWith("/api/usage/")) throw Error("Unexpected write " + path);
    return route.fulfill({ json: replies[path] ?? {} });
  });
  await page.goto("/?page=import&importSource=mail");
  const first = page.locator('[data-mail-trial-item="item-1"]');
  await expect(first).toBeChecked();
  await first.uncheck();
  await page.clock.fastForward(61000);
  await expect.poll(() => reads).toBe(2);
  await expect(first).not.toBeChecked();
  failed = true;
  await page.clock.fastForward(61000);
  await expect(page.locator(".mail-trial")).toContainText("暂时无法读取");
  await page.clock.fastForward(5000);
  expect(reads).toBe(3);
  failed = false;
  run++;
  await page.locator('[data-mail-action="retry"]').click();
  await expect(first).toHaveCount(0);
  await expect(page.locator('[data-mail-trial-item="item-2"]')).toBeChecked();
  // A second tab finishes another rerun before this one polls. An empty
  // skip must reload the new selection and wait for the user's decision.
  run++;
  await page.locator('[data-mail-action="skip"]').click();
  await expect(page.locator(".mail-account")).toContainText("试跑结果已更新");
  await expect(page.locator('[data-mail-trial-item="item-3"]')).toBeChecked();
  expect(decisions).toEqual([{ run: 2, add_item_ids: [], missed_mail_ids: [], skipped: true }]);
  await page.locator('[data-mail-action="decide"]').click();
  await expect(page.locator(".mail-trial")).toHaveCount(0);
  await expect(page.locator(".mail-account")).not.toContainText("试跑结果已更新");
  expect(decisions).toHaveLength(2);
  expect(decisions[1]).toEqual({ run: 3, add_item_ids: ["item-3"], missed_mail_ids: [] });
});
