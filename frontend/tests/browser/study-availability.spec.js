import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const password = "Synthetic-study-2026!";
let backend, child, folder;

test.beforeAll(async ({ baseURL }) => {
  test.setTimeout(90000);
  folder = await mkdtemp(join(tmpdir(), "niuma-study-browser-"));
  const root = resolve(".."), env = { ...process.env, PYTHONPATH: root + ":" + join(root, "server"),
    NIUMA_DB: join(folder, "niuma.sqlite3"), NIUMA_ALLOWED_ORIGINS: baseURL, NIUMA_ENABLE_SCHEDULED_SYNC: "0" };
  delete env.NIUMA_ENVIRONMENT;
  child = spawn(process.env.NIUMA_TEST_PYTHON || "python3", ["-u", "-c", `
import app
from auth_test_support import seed_legacy_account
app.initialize(recover=False)
for name in ('owner','other'):
    seed_legacy_account(app.DB, dict(email=name+'@study.test', name=name, password='Synthetic-study-2026!'))
server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
print(server.server_port,flush=True)
server.serve_forever()
`], { cwd: root, env, stdio: ["ignore", "pipe", "pipe"] });
  const port = await new Promise((resolve, reject) => {
    let errors = "";
    const deadline = setTimeout(() => reject(new Error(errors || "学习时间测试 API 启动超时")), 45000);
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
  expect((await request(page, "auth/login", "POST", { email: name + "@study.test", password })).status).toBe(200);
  await page.reload();
  await expect(page.locator(".account-name")).toContainText(name);
}


async function openStudy(page) {
  if (page.viewportSize().width <= 700 && await page.locator("#sidebar").getAttribute("inert") !== null)
    await page.locator("#sidebar-show").click();
  await page.getByRole("button", { name: "账号与数据" }).click();
  await page.getByRole("button", { name: "学习时间", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "学习时间" });
  await expect(dialog.getByLabel("开始时间")).toBeEnabled();
  return dialog;
}

test("learning hours persist, reject stale saves and remain private to the account", async ({ page }, info) => {
  test.setTimeout(90000);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  let panel = await openStudy(page);
  await panel.getByLabel("开始时间").fill("18:30");
  await panel.getByLabel("周六").check();
  await panel.getByRole("button", { name: "保存学习时间" }).click();
  await expect(panel.getByRole("status")).toHaveText("已保存学习时间");
  if (process.env.NIUMA_STUDY_SCREENSHOTS) {
    await panel.screenshot({ path: join(process.env.NIUMA_STUDY_SCREENSHOTS, `study-${info.project.name}.png`) });
  }
  await page.reload();
  panel = await openStudy(page);
  await expect(panel.getByLabel("开始时间")).toHaveValue("18:30");
  await expect(panel.getByLabel("周六")).toBeChecked();
  const { value: workspace } = await request(page, "workspace");
  const { value, version } = workspace.availability;
  expect((await request(page, "data/availability", "PUT", { value: { ...value, endTime: "21:00" }, version })).status).toBe(200);
  await panel.getByLabel("开始时间").fill("17:30");
  await panel.getByRole("button", { name: "保存学习时间" }).click();
  await expect(panel.getByRole("status")).toContainText("版本已变化");
  await expect(panel.getByLabel("开始时间")).toHaveValue("17:30");
  await panel.getByRole("button", { name: "重新读取" }).click();
  await expect(panel.getByLabel("开始时间")).toHaveValue("18:30");
  await expect(panel.getByLabel("结束时间")).toHaveValue("21:00");
  await panel.getByRole("button", { name: "关闭学习时间" }).click();
  await startAccount(page, "other");
  panel = await openStudy(page);
  await expect(panel.getByLabel("开始时间")).toHaveValue("19:00");
  await expect(panel.getByLabel("周六")).not.toBeChecked();
});
