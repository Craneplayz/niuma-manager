import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const password = "Synthetic-completion-2026!";
let backend, child, folder;

test.beforeAll(async ({ baseURL }) => {
  test.setTimeout(90000);
  folder = await mkdtemp(join(tmpdir(), "niuma-completion-browser-"));
  const root = resolve(".."), env = { ...process.env, PYTHONPATH: root + ":" + join(root, "server"),
    NIUMA_DB: join(folder, "niuma.sqlite3"), NIUMA_ALLOWED_ORIGINS: baseURL, NIUMA_ENABLE_SCHEDULED_SYNC: "0" };
  delete env.NIUMA_ENVIRONMENT;
  child = spawn(process.env.NIUMA_TEST_PYTHON || "python3", ["-u", "-c", `
import app
from auth_test_support import seed_legacy_account
app.initialize(recover=False)
for name in ('owner','other'):
    seed_legacy_account(app.DB, dict(email=name+'@completion.test', name=name, password='Synthetic-completion-2026!'))
server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
print(server.server_port,flush=True)
server.serve_forever()
`], { cwd: root, env, stdio: ["ignore", "pipe", "pipe"] });
  const port = await new Promise((resolve, reject) => {
    let errors = "";
    const deadline = setTimeout(() => reject(new Error(errors || "实际用时测试 API 启动超时")), 45000);
    child.stderr.on("data", data => { errors += data; });
    child.once("error", reject);
    child.once("exit", code => reject(new Error(`API exit ${code}: ${errors}`)));
    child.stdout.once("data", data => { clearTimeout(deadline); resolve(Number(String(data).trim())); });
  });
  backend = "http://127.0.0.1:" + port;
});

test.afterAll(async () => {
  if (child?.exitCode === null) {
    const exited = once(child, "exit");
    child.kill();
    await exited;
  }
  if (folder) await rm(folder, { recursive: true, force: true });
});

async function passToAPI(page) {
  await page.route("**/api/**", route => {
    const url = new URL(route.request().url());
    return route.continue({ url: backend + url.pathname + url.search });
  });
}

async function request(page, path, method = "GET", body) {
  return page.evaluate(async ({ path, method, body }) => {
    const response = await fetch("/api/" + path, {
      method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined,
    });
    return { status: response.status, value: await response.json() };
  }, { path, method, body });
}

async function startAccount(page, name) {
  expect((await request(page, "auth/login", "POST", { email: name + "@completion.test", password })).status).toBe(200);
  await page.reload();
  await expect(page.locator(".account-name")).toContainText(name);
}


async function openSettings(page) {
  if (page.viewportSize().width <= 700 && await page.locator("#sidebar").getAttribute("inert") !== null)
    await page.locator("#sidebar-show").click();
  await page.getByRole("button", { name: "账号与数据" }).click();
  await page.getByRole("button", { name: "实际用时设置", exact: true }).click();
  const panel = page.getByRole("dialog", { name: "实际用时设置" });
  await expect(panel.getByRole("checkbox")).toBeEnabled();
  return panel;
}

test("confirmed task completion offers optional minutes and keeps recorded time private", async ({ page }, info) => {
  test.setTimeout(90000);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  const tasks = ["first", "second"].map(id => ({ id, title: "任务 " + id, content_type: "task",
    status: "not_started", plans: [], subtasks: [] }));
  expect((await request(page, "data/tasks", "PUT", { value: tasks, version: 0 })).status).toBe(200);
  await page.reload();

  const completion = page.getByRole("dialog", { name: "记录实际用时" });
  const firstRead = page.waitForResponse(response => response.url().endsWith("/api/workspace"));
  await page.locator('[data-task-complete="first"]').click();
  await firstRead;
  await expect(completion).toHaveCount(0);

  const settings = await openSettings(page);
  await expect(settings.getByRole("checkbox")).not.toBeChecked();
  await settings.getByRole("checkbox").check();
  await settings.getByRole("button", { name: "保存设置" }).click();
  await expect(settings.getByRole("status")).toHaveText("已保存用时设置");
  await page.reload();
  await expect((await request(page, "workspace")).value.preferences.value.askCompletionMinutes).toBe(true);
  await page.locator('[data-task-complete="second"]').click();
  const input = completion.getByLabel("实际用时（分钟）");
  await expect(input).toBeEnabled();
  await input.fill("42");
  await completion.getByRole("button", { name: "保存实际用时" }).click();
  await expect(completion.getByRole("status")).toHaveText("已保存实际用时");
  if (process.env.NIUMA_COMPLETION_SCREENSHOTS)
    await completion.screenshot({ path: join(process.env.NIUMA_COMPLETION_SCREENSHOTS, `completion-${info.project.name}.png`) });
  await completion.getByRole("button", { name: "关闭记录实际用时" }).click();
  await page.reload();
  if (page.viewportSize().width <= 700 && await page.locator("#sidebar").getAttribute("inert") !== null)
    await page.locator("#sidebar-show").click();
  await page.locator('[data-scope="done"]').click();
  await page.locator('[data-task-open="second"]').first().click();
  await page.getByRole("button", { name: "记录实际用时", exact: true }).click();
  await expect(input).toHaveValue("42");

  const current = (await request(page, "workspace")).value;
  const updated = current.feedback.value.map(entry => ({ ...entry, actualMinutes: 48 }));
  expect((await request(page, "data/feedback", "PUT", { value: updated, version: current.feedback.version })).status).toBe(200);
  await input.fill("45");
  await completion.getByRole("button", { name: "保存实际用时" }).click();
  await expect(completion.getByRole("status")).toContainText("其他窗口已更新");
  await expect(input).toHaveValue("45");
  await completion.getByRole("button", { name: "重新读取" }).click();
  await expect(input).toHaveValue("48");
  await startAccount(page, "other");
  const other = (await request(page, "workspace")).value;
  expect(other.feedback?.value ?? []).toEqual([]);
  const otherSettings = await openSettings(page);
  await expect(otherSettings.getByRole("checkbox")).not.toBeChecked();
});
