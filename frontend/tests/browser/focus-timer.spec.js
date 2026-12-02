import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const password = "Synthetic-focus-2026!";
const task = { id: "focus-task", title: "练习线性代数", status: "not_started", plans: [], subtasks: [] };
let backend, child, folder;

test.beforeAll(async ({ baseURL }) => {
  test.setTimeout(90000);
  folder = await mkdtemp(join(tmpdir(), "niuma-focus-browser-"));
  const root = resolve(".."), env = { ...process.env, PYTHONPATH: root + ":" + join(root, "server"),
    NIUMA_DB: join(folder, "niuma.sqlite3"), NIUMA_ALLOWED_ORIGINS: baseURL, NIUMA_ENABLE_SCHEDULED_SYNC: "0" };
  delete env.NIUMA_ENVIRONMENT;
  child = spawn(process.env.NIUMA_TEST_PYTHON || "python3", ["-u", "-c", `
import app
from auth_test_support import seed_legacy_account
app.initialize(recover=False)
for name in ('owner','other'):
    seed_legacy_account(app.DB, dict(email=name+'@focus.test', name=name, password='Synthetic-focus-2026!'))
server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
print(server.server_port,flush=True)
server.serve_forever()
`], { cwd: root, env, stdio: ["ignore", "pipe", "pipe"] });
  const port = await new Promise((resolve, reject) => {
    let errors = "";
    const deadline = setTimeout(() => reject(new Error(errors || "计时测试 API 启动超时")), 45000);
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
  expect((await request(page, "auth/login", "POST", { email: name + "@focus.test", password })).status).toBe(200);
  await page.reload();
  await expect(page.locator(".account-name")).toContainText(name);
}

async function openTimer(page) {
  const opener = page.getByRole("button", { name: "专注计时", exact: true });
  if (page.viewportSize().width <= 700 && await page.locator("#sidebar").getAttribute("inert") !== null)
    await page.locator("#sidebar-show").click();
  await opener.click();
  await expect(page.getByLabel("剩余时间")).toBeVisible();
  return page.getByRole("dialog", { name: "专注计时" });
}

test("starts, pauses, resumes, restores and records confirmed time on the linked task", async ({ page }, info) => {
  test.setTimeout(90000);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  const initial = (await request(page, "workspace")).value;
  expect((await request(page, "data/tasks", "PUT", { value: [task], version: initial.tasks?.version || 0 })).status).toBe(200);
  let panel = await openTimer(page);
  await panel.getByLabel("时长").selectOption("3000");
  await panel.getByLabel("关联任务").selectOption(task.id);
  await panel.getByRole("button", { name: "开始", exact: true }).click();
  await expect(panel.getByRole("status")).toHaveText("专注中");
  expect((await request(page, "workspace")).value.focus.value).toMatchObject({ running: true, duration: 3000, taskId: task.id });
  await page.reload();
  panel = await openTimer(page);
  await expect(panel.getByRole("status")).toHaveText("专注中");
  await panel.getByRole("button", { name: "暂停" }).click();
  await expect(panel.getByRole("status")).toHaveText("已暂停");
  const paused = (await request(page, "workspace")).value.focus;
  expect(paused.value).toMatchObject({ running: false, taskId: task.id });
  await page.reload();
  panel = await openTimer(page);
  await expect(panel.getByRole("status")).toHaveText("已暂停");
  await panel.getByRole("button", { name: "继续" }).click();
  await expect(panel.getByRole("status")).toHaveText("专注中");
  const before = (await request(page, "workspace")).value;
  const expired = { ...before.focus.value, endsAt: Date.now() - 1 };
  expect((await request(page, "data/focus", "PUT", { value: expired, version: before.focus.version })).status).toBe(200);
  await page.reload();
  panel = await openTimer(page);
  await expect(panel.getByRole("status")).toHaveText("本轮专注结束");
  const otherTab = await page.context().newPage();
  await passToAPI(otherTab);
  await otherTab.goto("/");
  expect((await request(otherTab, "data/tasks", "PUT", {
    value: [{ ...task, status: "completed" }], version: before.tasks.version,
  })).status).toBe(200);
  await panel.getByRole("button", { name: "刷新任务状态" }).click();
  await expect(panel.getByLabel("实际用时（分钟）")).toHaveValue("50");
  expect((await request(page, "workspace")).value.feedback?.value || []).toEqual([]);
  expect((await request(otherTab, "data/feedback", "PUT",
    { value: [{ taskId: task.id, actualMinutes: 36 }], version: before.feedback?.version ?? 0 })).status).toBe(200);
  await panel.getByLabel("实际用时（分钟）").fill("43");
  await panel.getByRole("button", { name: "保存实际用时" }).click();
  await expect(panel.getByRole("alert")).toContainText("其他窗口更新");
  await expect(panel.getByText("当前已保存：36 分钟")).toBeVisible();
  await expect(panel.getByLabel("实际用时（分钟）")).toHaveValue("43");
  await otherTab.close();
  await panel.getByLabel("实际用时（分钟）").fill("43");
  await panel.getByRole("button", { name: "保存实际用时" }).click();
  await expect(panel.getByRole("status")).toHaveText("已保存实际用时");
  if (process.env.NIUMA_FOCUS_SCREENSHOTS) await panel.screenshot({ path: `${process.env.NIUMA_FOCUS_SCREENSHOTS}/focus-${info.project.name}.png` });
  await page.reload();
  panel = await openTimer(page);
  await expect(panel.getByLabel("实际用时（分钟）")).toHaveValue("43");
  await panel.getByRole("button", { name: "重置" }).click();
  await expect(panel.getByRole("status")).toHaveText("准备开始");
  await panel.getByRole("button", { name: "关闭专注计时" }).click();
  await startAccount(page, "other");
  panel = await openTimer(page);
  await expect(panel.getByLabel("剩余时间")).toHaveText("25:00");
  await expect(panel.getByLabel("关联任务").locator("option")).toHaveCount(1);
  expect((await request(page, "workspace")).value.feedback?.value || []).toEqual([]);
});
