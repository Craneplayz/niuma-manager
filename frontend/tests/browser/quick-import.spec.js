import { test, expect } from "@playwright/test";
import { addTaskButton } from "./shell.js";

test("quick entry waits for the workspace instead of prompting a returning user to log in", async ({ page }) => {
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/auth/me") return route.fulfill({ json: { user: { id: "student", name: "学生", emailVerified: true } } });
    if (path === "/api/workspace") {
      await pending;
      return route.fulfill({ json: { taskWriteOwner: "student", tasks: { value: [], version: 0 } } });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto("/");
  try {
    await expect(page.locator(".loading-state")).toBeVisible();
    await expect(addTaskButton(page)).toBeDisabled();
    await page.screenshot({ path: test.info().outputPath("quick-entry-waiting.png"), animations: "disabled" });
  } finally { release(); }
  await addTaskButton(page).click();
  await expect(page.locator("#quick-text")).toBeFocused();
});

test("a guest can still open login from quick entry once the account check finishes", async ({ page }) => {
  await page.route("**/api/**", route => route.fulfill(new URL(route.request().url()).pathname === "/api/auth/me"
    ? { status: 401, json: { error: "请先登录" } } : { json: {} }));
  await page.goto("/");
  await expect(page.locator(".welcome")).toBeVisible();
  await addTaskButton(page).click();
  await expect(page.locator('[data-account-form="login"]')).toBeVisible();
});

async function workspace(page, start = "/") {
  const requests = [];
  const textJobs = new Map();
  let rejected = true;
  await page.route("**/api/**", async route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    let json = {}, status = 200;
    if (path === "/api/auth/me") json = { user: { id: "student", name: "学生", emailVerified: true } };
    if (path === "/api/workspace") json = { tasks: { value: [], version: 0 }, taskWriteOwner: "student", taskWriteGeneration: 0 };
    if (path === "/api/recognition/batches") json = [];
    if (path === "/api/materials/limits") json = { limits: { asset_bytes: 20 * 1048576 } };
    if (path === "/api/materials/assets") {
      requests.push("asset");
      json = { contract_version: "manual-materials/0.1", file_ref: "asset:abc", file_name: "讲座.png", mime_type: "image/png", size_bytes: 3, sha256: "a".repeat(64) };
    }
    if (path === "/api/materials/imports") {
      json = { jobs: [] };
      if (req.method() === "POST") {
        requests.push(req.postDataJSON());
        json = { job_id: "job-synthetic" };
        if (rejected) { rejected = false; status = 503; json = { error: "请重试" }; }
      }
    }
    if (path === "/api/recognition/text-jobs") {
      if (req.method() === "POST") {
        const body = req.postDataJSON();
        requests.push(body);
        if (!textJobs.has(body.request_id)) {
          const now = new Date().toISOString();
          textJobs.set(body.request_id, {
            request_id: body.request_id, state: "queued", attempt: 1,
            created_at: now, updated_at: now, error: null,
          });
        }
      }
      json = { contract_version: "text-import-jobs/0.1", jobs: [...textJobs.values()] };
    }
    await route.fulfill({ status, json });
  });
  await page.goto(start); await addTaskButton(page).click();
  return { requests };
}

test("drop anywhere in the dialog, retry the same upload and keep the typed note", async ({ page }) => {
  const { requests } = await workspace(page);
  await page.locator("#quick-text").fill("请记录讲座时间");
  await page.locator("#quick-course-button").evaluate(el => {
    const dt = new DataTransfer(); dt.items.add(new File(["abc"], "讲座.png", { type: "image/png" }));
    el.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt }));
  });
  await expect(page.locator("#quick-selected-files")).toContainText("讲座.png");
  expect(requests).toEqual([]);
  await page.getByRole("button", { name: "加入" }).click();
  await expect(page.locator("#task-edit-error")).not.toBeEmpty();
  await expect(page.locator("#quick-text")).toHaveValue("请记录讲座时间");
  await page.getByRole("button", { name: "加入" }).click();
  await expect(page.locator("#quick-task-form")).toHaveCount(0);
  await expect(page).not.toHaveURL(/page=import/);
  expect(requests.length).toBe(3);
  expect(requests[0]).toBe("asset");
  expect(requests[1]).toEqual(requests[2]);
  expect(requests[2].records[0].text).toBe("请记录讲座时间");
});

test("multi-action notice uses the batch importer and optional publication time", async ({ page }) => {
  const { requests } = await workspace(page);
  const text = "下周一提交报名表；下周三前把访谈提纲发给组长。报名地址 https://example.org/register";
  await page.locator("#quick-text").fill(text);
  await page.getByRole("button", { name: "设置通知发布时间" }).click();
  await page.locator("#quick-published").fill("2026-11-20T08:00");
  await page.getByRole("button", { name: "加入" }).click();
  await expect(page.locator("#quick-task-form")).toHaveCount(0);
  await expect(page).not.toHaveURL(/page=import/);
  expect(requests[0].records[0]).toMatchObject({ text, source_url: null, published_at: { value: "2026-11-20T08:00:00+08:00" } });
});

test("pasting only a URL uses the ordinary text input", async ({ page }) => {
  const { requests } = await workspace(page);
  const input = page.locator("#quick-text");
  const text = "https://example.org/events";
  await input.dispatchEvent("paste");
  await input.fill(text);
  await page.getByRole("button", { name: "加入", exact: true }).click();
  await expect(page.locator("#quick-task-form")).toHaveCount(0);
  expect(requests).toHaveLength(1);
  expect(requests[0].records[0]).toMatchObject({ text, source_url: null });
});

test("a submitted notice survives reload and appears as a saved task on the list", async ({ page }) => {
  await workspace(page);
  let requestId, finished = false;
  await page.route("**/api/recognition/text-jobs", async route => {
    if (route.request().method() === "POST") requestId = route.request().postDataJSON().request_id;
    await route.fulfill({ json: { jobs: [{ request_id: requestId, state: finished ? "success" : "recognizing" }] } });
  });
  await page.route("**/api/workspace", route => route.fulfill({ json: {
    tasks: { value: finished ? [{ id: "created", title: "访谈提纲", status: "not_started", recognitionHistory: [{requestId}] }] : [], version: finished ? 1 : 0 },
    taskWriteOwner: "student", taskWriteGeneration: 0,
  } }));
  await page.locator("#quick-text").fill("下周一提交报名表；下周三前把访谈提纲发给组长。");
  await page.locator(".quick-submit").click();
  await expect(page.locator(".task-page")).toContainText("完成后将自动加入清单");
  await page.reload();
  await expect(page.locator(".task-page")).toContainText("完成后将自动加入清单");
  finished = true;
  await expect(page.locator('.task-row[data-task-id="created"]')).toContainText("访谈提纲");
  await expect(page.locator(".task-row.is-pending-review")).toHaveCount(0);
  await expect(page).not.toHaveURL(/page=import/);
});

test("typed and pasted personal plans enqueue once each without provisional tasks", async ({ page }) => {
  const { requests } = await workspace(page);
  const text = "我明天想去球馆从九点打球打到十一点，帮我记一下";
  let taskWrites = 0;
  await page.route("**/api/data/tasks", route => { taskWrites++; return route.fulfill({json: {}}); });
  for (const [i, sample] of [text, text, "买面包"].entries()) {
    if (i) {
      await addTaskButton(page).click();
      if (i === 1) await page.locator("#quick-text").dispatchEvent("paste");
    }
    await page.locator("#quick-text").fill(sample);
    await page.locator("#quick-course-button").click();
    await page.locator("#quick-course").fill("运动");
    await page.locator("#quick-date-button").click();
    await page.locator("#quick-date").fill("2026-12-02");
    await page.locator(".quick-submit").click();
    await expect(page.locator("#quick-task-form")).toHaveCount(0);
    await expect(page.locator(".task-row")).toHaveCount(0);
  }
  expect(taskWrites).toBe(0);
  expect(requests).toHaveLength(3);
  expect(requests[0].request_id).not.toBe(requests[1].request_id);
  for (const [i, request] of requests.entries()) {
    expect(request.records[0]).toMatchObject({ text: i === 2 ? "买面包" : text, timezone: await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone),
      quick_settings: { course: "运动", when: { date: "2026-12-02", precision: "date" } } });
  }
});

test("trash quick add shows failed recognition and retry", async ({ page }) => {
  await workspace(page, "/?scope=trash");
  let requestId;
  const retries = [];
  await page.route("**/api/recognition/text-jobs/*/retry", route => {
    retries.push([decodeURIComponent(new URL(route.request().url()).pathname.split("/").at(-2)), route.request().postDataJSON()]);
    return route.fulfill({ json: {} });
  });
  await page.route("**/api/recognition/text-jobs", route => {
    const post = route.request().method() === "POST";
    if (post) requestId = route.request().postDataJSON().request_id;
    return route.fulfill({ json: { contract_version: "text-import-jobs/0.1", jobs: requestId ? [{
      request_id: requestId, attempt: 1, state: post ? "queued" : retries.length ? "success" : "failed",
      error: post || retries.length ? null : { code: "agent_timeout", message: "识别超时" },
    }] : [] } });
  });
  await page.locator("#quick-text").fill("明天交作业");
  await page.locator(".quick-submit").click();
  await expect(page).toHaveURL(/scope=all/);
  await expect(page.locator("[data-quick-status]")).toContainText("任务识别未完成，请稍后重试或手动添加任务");
  await page.locator('[data-job-action="retry"]').click();
  await expect(page.locator("[data-quick-status]")).toHaveCount(0);
  expect(retries).toEqual([[requestId, { attempt: 1 }]]);
});

for (const [origin, query, calendar] of [
  ["trash", "page=tasks&scope=trash", false],
  ["settings", "page=settings&scope=all", false],
  ["calendar", "page=tasks&scope=all", true],
]) {
  test("only an active calendar supplies a default date when adding from " + origin, async ({ page }) => {
    const date = "2026-04-22";
    const { requests } = await workspace(page, "/?" + query + "&view=calendar&pane=day&date=" + date + "&anchor=" + date);
    await page.locator("#quick-text").fill("整理实验报告");
    await page.locator(".quick-submit").click();
    await expect(page.locator("#quick-task-form")).toHaveCount(0);
    expect(requests).toHaveLength(1);
    expect(requests[0].records[0].quick_settings?.default_date).toBe(calendar ? date : undefined);
  });
}
