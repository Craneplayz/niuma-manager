import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const password = "Synthetic-public-2026!";
let backend, child, folder;

test.beforeAll(async ({ baseURL }) => {
  test.setTimeout(90000);
  folder = await mkdtemp(join(tmpdir(), "niuma-public-browser-"));
  const root = resolve(".."), env = { ...process.env, PYTHONPATH: root + ":" + join(root, "server"),
    NIUMA_DB: join(folder, "niuma.sqlite3"), NIUMA_ALLOWED_ORIGINS: baseURL, NIUMA_ENABLE_SCHEDULED_SYNC: "0" };
  delete env.NIUMA_ENVIRONMENT;
  child = spawn(process.env.NIUMA_TEST_PYTHON || "python3", ["-u", "-c", `
import app, json, public_sources, sys, threading
from pathlib import Path
from auth_test_support import seed_legacy_account
app.initialize(recover=False)
for name in ('owner','other','poll'):
    seed_legacy_account(app.DB, dict(email=name+'@public.test', name=name, password='Synthetic-public-2026!'))
capture=json.loads(Path('contracts/examples/public-import-v01.json').read_text())['capture']
capture['pages_failed']=1
capture['events'][0]['end_time']='2099-10-20T10:00:00+08:00'
# Each worker owns this process and semaphore; only the test can finish a capture.
collection_release=threading.Semaphore(0)
def release_collections():
    for line in sys.stdin:
        if line.strip()=='release':collection_release.release()
threading.Thread(target=release_collections,daemon=True).start()
def collect(source):
    if not collection_release.acquire(timeout=60):
        raise TimeoutError('synthetic collection was not released by the test')
    return capture
public_sources.collect=collect
server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
print(server.server_port,flush=True)
server.serve_forever()
`], { cwd: root, env, stdio: ["pipe", "pipe", "pipe"] });
  const port = await new Promise((resolve, reject) => {
    let errors = "";
    const deadline = setTimeout(() => reject(new Error(errors || "公开活动测试 API 启动超时")), 45000);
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

async function releaseCollection() {
  await new Promise((resolve, reject) => {
    child.stdin.write("release\n", error => error ? reject(error) : resolve());
  });
}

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
  expect((await request(page, "auth/login", "POST", { email: name + "@public.test", password })).status).toBe(200);
  await page.reload();
  await expect(page.locator(".account-name")).toContainText(name);
}


test("public activities preview, reload and import selected notices without deadlines", async ({ page }, info) => {
  test.setTimeout(90000);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  await page.goto("/?page=import");
  await page.getByRole("button", { name: "公开活动", exact: true }).click();
  await expect(page).toHaveURL(/importSource=public/);
  await page.goBack();
  await expect(page.locator(".teaching-connection")).toBeVisible();
  await page.goForward();
  const panel = page.locator(".public-sources");
  const start = panel.getByRole("button", { name: "获取近期活动" });
  const row = panel.locator("article");
  const controls = panel.getByLabel("活动来源");
  await expect(controls.locator("option")).toHaveCount(3);
  await start.click();
  await expect(row.getByRole("heading")).toContainText("采集中");
  let listReads = 0;
  page.on("request", request => {
    if (request.method() === "GET" && new URL(request.url()).pathname === "/api/sources/public/runs") listReads++;
  });
  const polled = page.waitForResponse(response => response.request().method() === "GET" &&
    /^\/api\/sources\/public\/runs\/[^/]+\/status$/.test(new URL(response.url()).pathname));
  await page.reload();
  await expect(row.getByRole("heading")).toContainText("采集中");
  const latestStatus = await (await polled).json();
  expect(latestStatus.state).toBe("running");
  expect(latestStatus).not.toHaveProperty("result");
  // Keep collecting through another poll, regardless of reload or machine speed.
  const stillRunning = await page.waitForResponse(response => response.request().method() === "GET" &&
    /^\/api\/sources\/public\/runs\/[^/]+\/status$/.test(new URL(response.url()).pathname));
  expect((await stillRunning.json()).state).toBe("running");
  expect(listReads).toBe(1);
  await releaseCollection();
  await expect(row.getByRole("heading")).toContainText("采集完成", { timeout: 12000 });
  expect(listReads).toBe(2);
  await expect(panel.getByText("1 个页面未能读取。")).toBeVisible();
  const input = row.getByRole("checkbox", { name: "合成公开讲座" });
  const importButton = row.getByRole("button", { name: "加入所选活动" });
  await expect(importButton).toBeDisabled();
  expect((await request(page, "workspace")).value.tasks?.value ?? []).toEqual([]);

  const task = { id: "existing", title: "跨窗口任务", status: "not_started", plans: [], subtasks: [] };
  expect((await request(page, "data/tasks", "PUT", { version: 0, value: [task] })).status).toBe(200);
  await input.check();
  await importButton.click();
  await expect(panel.getByRole("alert")).toHaveText("任务已更新，请核对原选择后再次加入。");
  await expect(input).toBeChecked();
  await importButton.click();
  await expect(panel.getByRole("status")).toHaveText("已加入 1 条通知，0 条此前已加入。");
  const { value: workspace } = await request(page, "workspace");
  const notice = workspace.tasks.value.find(item => item.content_type === "notice");
  expect(notice.due).toBeNull();
  expect(notice.publicEvent.end_time).toBe("2099-10-20T10:00:00+08:00");
  expect(workspace.tasks.value.some(item => item.id === "existing")).toBe(true);
  if (process.env.NIUMA_PUBLIC_SCREENSHOTS)
    await panel.screenshot({ path: join(process.env.NIUMA_PUBLIC_SCREENSHOTS, `public-${info.project.name}.png`) });

  await input.check();
  await importButton.click();
  await expect(panel.getByRole("status")).toHaveText("已加入 0 条通知，1 条此前已加入。");
  const menu = page.locator("#sidebar-show");
  if (await menu.isVisible() && await page.locator("#sidebar").getAttribute("inert") !== null) await menu.click();
  await page.locator('[data-scope="notices"]').click();
  await page.locator(`[data-task-open="${notice.id}"]`).click();
  const drawer = page.locator("#task-drawer");
  await expect(drawer.getByText("活动开始")).toBeVisible();
  await expect(drawer.getByText("活动结束")).toBeVisible();
  await expect(drawer.getByRole("link", { name: "打开活动原网页" })).toBeVisible();

  await startAccount(page, "other");
  await page.goto("/?page=import&importSource=public");
  await expect(start).toBeEnabled();
  await expect(row).toHaveCount(0);
});


test("historical notices can be imported while status is pending and after running returns", async ({ page }) => {
  test.setTimeout(90000);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "poll");
  await page.goto("/?page=import&importSource=public");
  const panel = page.locator(".public-sources");
  const start = panel.getByRole("button", { name: "获取近期活动" });
  await expect(start).toBeEnabled();
  await start.click();
  const history = panel.locator("article").last();
  await expect(history.getByRole("heading")).toContainText("采集中");
  await releaseCollection();
  await expect(history.getByRole("heading")).toContainText("采集完成", { timeout: 12000 });
  const historyId = await history.getAttribute("data-public-run");
  const historical = panel.locator(`[data-public-run="${historyId}"]`);
  const choice = historical.getByRole("checkbox", { name: "合成公开讲座" });
  const add = historical.getByRole("button", { name: "加入所选活动" });

  let release, entered;
  const gate = new Promise(resolve => { release = resolve; });
  const pending = new Promise(resolve => { entered = resolve; });
  let statusReads = 0, listReads = 0;
  page.on("request", request => {
    if (request.method() === "GET" && new URL(request.url()).pathname === "/api/sources/public/runs") listReads++;
  });
  await page.route("**/api/sources/public/runs/*/status", async route => {
    statusReads++;
    if (statusReads > 1) return route.fallback();
    // Read the real local receipt, then control when the browser receives it.
    const response = await route.fetch({ url: backend + new URL(route.request().url()).pathname });
    const status = await response.json();
    expect(status.state).toBe("running");
    entered();
    await gate;
    await route.fulfill({ response, json: status });
  });
  await start.click();
  await pending;
  await choice.check();
  await expect(add).toBeEnabled();
  // Foreground refresh cannot open a second read while status is held.
  await panel.getByRole("button", { name: "刷新采集进度" }).click();
  expect(listReads).toBe(0);
  expect(statusReads).toBe(1);
  await add.click();
  await expect(panel.getByRole("status")).toHaveText("已加入 1 条通知，0 条此前已加入。");
  await choice.check();
  await expect(add).toBeEnabled();
  const received = page.waitForResponse(response => /\/status$/.test(new URL(response.url()).pathname));
  release();
  await received;
  await expect(add).toBeEnabled();
  expect(listReads).toBe(0);
  await add.click();
  await expect(panel.getByRole("status")).toHaveText("已加入 0 条通知，1 条此前已加入。");
  await releaseCollection();
  await expect(panel.locator("article").filter({ hasText: "采集中" })).toHaveCount(0, { timeout: 12000 });
  await expect(panel.locator("article")).toHaveCount(2);
  expect(listReads).toBe(1);
  expect((await request(page, "workspace")).value.tasks.value.filter(item => item.content_type === "notice")).toHaveLength(1);
});
