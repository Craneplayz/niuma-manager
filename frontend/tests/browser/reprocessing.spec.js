import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const password = "Synthetic-reprocessing-2026!";
let backend, child, folder;

test.beforeAll(async ({ baseURL }) => {
  test.setTimeout(90000);
  folder = await mkdtemp(join(tmpdir(), "niuma-reprocessing-browser-"));
  const root = resolve(".."), env = { ...process.env, PYTHONPATH: root + ":" + join(root, "server"),
    NIUMA_DB: join(folder, "niuma.sqlite3"), NIUMA_ALLOWED_ORIGINS: baseURL, NIUMA_ENABLE_SCHEDULED_SYNC: "0" };
  delete env.NIUMA_ENVIRONMENT;
  child = spawn(process.env.NIUMA_TEST_PYTHON || "python3", ["-u", "-c", `
import json,time
from pathlib import Path
import app,recognition
from auth_test_support import seed_legacy_account
app.initialize(recover=False)
for name in ('owner','other'):
    seed_legacy_account(app.DB, dict(email=name+'@reprocessing.test', name=name, password='Synthetic-reprocessing-2026!'))
fixture=json.loads(Path('contracts/text-to-app/text-contract-v0.2.json').read_text())
with app.connection() as db:
    uid=db.execute("SELECT id FROM users WHERE email='owner@reprocessing.test'").fetchone()['id']
    for index in range(102):
        identity='record:'+str(index).zfill(3)+' / 合成'
        row=dict(fixture['request']['records'][0],input_id=identity,source_label='合成通知 '+str(index).zfill(3))
        request=dict(fixture['request'],request_id='saved:'+str(index),records=[row])
        db.execute('INSERT INTO source_versions VALUES(?,?,?,?,?)',(uid,'synthetic-source',identity,'test-digest',json.dumps(request)))
def model(request,*args,**kwargs):
    input_id=request['records'][0]['input_id']
    if input_id.startswith('record:000'):
        time.sleep(6)
    recognition._EXECUTION.policy=dict(version='text-policy-v1:'+'a'*64)
    return dict(contract_version='0.2',request_id=request['request_id'],status='no_tasks',record_results=[dict(input_id=input_id,status='no_tasks',task_ids=[],warnings=[])],tasks=[],errors=[])
recognition.recognize=model
server=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
print(server.server_port,flush=True)
server.serve_forever()
`], { cwd: root, env, stdio: ["ignore", "pipe", "pipe"] });
  const port = await new Promise((resolve, reject) => {
    let errors = "";
    const deadline = setTimeout(() => reject(new Error(errors || "重识别测试 API 启动超时")), 45000);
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
  expect((await request(page, "auth/login", "POST", { email: name + "@reprocessing.test", password })).status).toBe(200);
  await page.reload();
  await expect(page.locator(".account-name")).toContainText(name);
}


async function openSources(page) {
  if (page.viewportSize().width <= 700 && await page.locator("#sidebar").getAttribute("inert") !== null)
    await page.locator("#sidebar-show").click();
  await page.getByRole("button", { name: "导入内容", exact: true }).click();
  await page.getByRole("button", { name: "重新识别已保存来源", exact: true }).click();
  return page.getByRole("dialog", { name: "重新识别已保存来源" });
}

test("saved sources can be selected across pages and stopped or recovered after reload", async ({ page }, info) => {
  test.setTimeout(90000);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  let dialog = await openSources(page);
  const start = () => dialog.getByRole("button", { name: "重新识别所选记录" });
  const progress = () => dialog.locator("[data-reprocess-history] [role=status]");
  await expect(start()).toBeDisabled();
  await dialog.getByRole("button", { name: "加载更多记录" }).click();
  await dialog.getByRole("checkbox", { name: /合成通知 101/ }).check();
  await start().click();
  await expect(progress()).toHaveText("识别完成 · 1/1 条已处理", { timeout: 18000 });
  await expect(dialog.locator(".reprocess-records")).toContainText("无任务");
  const single = (await request(page, "recognition/reprocessing/runs")).value.runs[0];
  expect(single.records.map(item => item.input_id)).toEqual(["record:101 / 合成"]);
  await dialog.getByRole("checkbox", { name: /合成通知 000/ }).check();
  await dialog.getByRole("checkbox", { name: /合成通知 001/ }).check();
  await start().click();
  await dialog.getByRole("button", { name: "停止本次运行" }).click();
  await expect(progress()).toHaveText("已停止 · 2/2 条已处理", { timeout: 18000 });

  await page.reload();
  dialog = await openSources(page);
  await expect(progress()).toHaveText("已停止 · 2/2 条已处理");
  const { value: history } = await request(page, "recognition/reprocessing/runs");
  expect(history.runs).toHaveLength(2);
  expect(history.runs[0].records.map(item => item.input_id)).toEqual(["record:000 / 合成", "record:001 / 合成"]);
  expect(history.runs[0].records.every(item => ["interrupted", "cancelled"].includes(item.state))).toBe(true);
  await dialog.getByLabel("查看运行").selectOption(single.run_id);
  await expect(progress()).toHaveText("识别完成 · 1/1 条已处理");
  if (process.env.NIUMA_REPROCESSING_SCREENSHOTS)
    await dialog.screenshot({ path: join(process.env.NIUMA_REPROCESSING_SCREENSHOTS, `reprocessing-${info.project.name}.png`) });

  const runsRoute = "**/api/recognition/reprocessing/runs";
  let acceptedOperation;
  const dropReceipt = async route => {
    if (route.request().method() !== "POST") return route.fallback();
    const response = await route.fetch({ url: backend + "/api/recognition/reprocessing/runs" });
    expect(response.status()).toBe(202);
    acceptedOperation = route.request().postDataJSON().operation_id;
    await route.abort();
  };
  await page.route(runsRoute, dropReceipt);
  await dialog.getByRole("checkbox", { name: /合成通知 002/ }).check();
  await start().click();
  await expect(dialog.getByRole("button", { name: "重试提交" })).toBeEnabled();
  await page.unroute(runsRoute, dropReceipt);
  await page.reload();
  dialog = await openSources(page);
  await expect(progress()).toHaveText("识别完成 · 1/1 条已处理", { timeout: 18000 });
  await expect(dialog.getByRole("button", { name: "重试提交" })).toHaveCount(0);
  const recovered = (await request(page, "recognition/reprocessing/runs")).value.runs;
  expect(recovered).toHaveLength(3);
  expect(recovered[0].operation_id).toBe(acceptedOperation);
  await dialog.getByRole("checkbox", { name: /合成通知 002/ }).check();
  await start().click();
  await expect.poll(async () => (await request(page, "recognition/reprocessing/runs")).value.runs.length).toBe(4);
  const repeated = (await request(page, "recognition/reprocessing/runs")).value.runs;
  expect(repeated).toHaveLength(4);
  expect(repeated[0].operation_id).not.toBe(acceptedOperation);

  await startAccount(page, "other");
  dialog = await openSources(page);
  await expect(dialog.getByText("暂无可重新识别的记录。")).toBeVisible();
  await expect(dialog.getByText("暂无运行记录。")).toBeVisible();
  expect((await request(page, "recognition/reprocessing/runs/" + single.run_id)).status).toBe(404);
});
