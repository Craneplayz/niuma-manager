import { test, expect } from "@playwright/test";
import { openNav, openTool } from "./shell.js";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import focusTimerExamples from "../../../contracts/examples/focus-timer-v01.json" with { type: "json" };

const password = "Synthetic-focus-2026!";
const task = { id: "focus-task", title: "线性代数练习", status: "not_started", plans: [], subtasks: [] };
const research = { ...task, id: "focus-research", title: "重庆调研" };
let backend, child, folder;

test.beforeEach(async ({ baseURL }) => {
  test.setTimeout(90_000);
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
    const deadline = setTimeout(() => reject(new Error(errors || "计时测试 API 启动超时")), 45_000);
    child.stderr.on("data", data => { errors += data; });
    child.once("error", reject);
    child.once("exit", code => reject(new Error(`API exit ${code}: ${errors}`)));
    child.stdout.once("data", data => { clearTimeout(deadline); resolve(Number(String(data).trim())); });
  });
  backend = "http://127.0.0.1:" + port;
});

test.afterEach(async () => {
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

async function clickTimerEntry(page) {
  await openTool(page, "open-focus");
}

function taskPicker(panel) {
  return panel.getByRole("combobox", { name: "关联任务" });
}

async function linkTask(panel, title) {
  await taskPicker(panel).fill(title);
  await panel.getByRole("option", { name: title, exact: true }).click();
}

async function openTimer(page) {
  await clickTimerEntry(page);
  const panel = page.getByRole("dialog", { name: "专注计时" });
  await expect(panel.locator("#focus-stage")
    .or(panel.getByLabel("实际用时（分钟）"))).toBeVisible();
  return panel;
}

async function expectIconActions(panel, names) {
  const footer = panel.locator(".focus-actions");
  const buttons = footer.getByRole("button");
  await expect(buttons).toHaveCount(names.length);
  for (const name of names) {
    const button = footer.getByRole("button", { name, exact: true });
    await expect(button.locator("svg")).toHaveCount(1);
    await expect(button).toHaveText("");
  }
  const row = await footer.boundingBox();
  const last = await buttons.last().boundingBox();
  expect(Math.abs(last.x + last.width - row.x - row.width)).toBeLessThan(2);
  const dialog = await panel.boundingBox();
  expect(dialog.y + dialog.height - last.y - last.height).toBeLessThan(40);
}

async function captureFocus(page, project, state) {
  const folder = process.env.NIUMA_FOCUS_SCREENSHOTS;
  if (folder) await page.screenshot({
    path: join(folder, "latest-focus-" + project + "-" + state + ".png"), animations: "disabled",
  });
}

async function freezeClock(page) {
  const time = Date.now();
  await page.clock.install({ time });
  await page.clock.pauseAt(time + 2000);
}

test("a round that ends with the panel closed counts down in the launcher and reopens for confirmation", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await freezeClock(page);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  const initial = (await request(page, "workspace")).value;
  expect((await request(page, "data/tasks", "PUT", { value: [task], version: initial.tasks?.version || 0 })).status).toBe(200);
  let panel = await openTimer(page);
  await linkTask(panel, task.title);
  await panel.getByRole("button", { name: "开始", exact: true }).click();
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  // Behind the open panel the launcher already follows the same clock.
  const time = page.locator("#focus-launcher .focus-launcher-time");
  await expect(time).toHaveText(await panel.locator(".focus-clock").textContent());
  await panel.getByRole("button", { name: "关闭专注计时" }).click();
  await expect(page.locator("#focus-launcher")).toHaveClass(/is-live/);
  await expect(page.locator("#focus-launcher")).toHaveCSS("background-color", "rgb(255, 255, 255)");
  const endsAt = (await request(page, "workspace")).value.focus.value.endsAt;
  await page.clock.fastForward(await page.evaluate(end => end - Date.now(), endsAt) - 61_000);
  await expect(time).toHaveText(/^01:0[01]$/);
  await page.clock.fastForward(62_000);
  panel = page.getByRole("dialog", { name: "专注计时" });
  await expect(panel.getByRole("status").filter({ hasText: "本轮专注结束" })).toBeVisible();
  await expect(panel.getByRole("button", { name: "完成", exact: true })).toBeVisible();
  await expect(page.locator("#focus-launcher")).not.toHaveClass(/is-live/);
});

test("starts, pauses, resumes and reconciles completion and feedback from another tab", async ({ page }, info) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await freezeClock(page);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  const initial = (await request(page, "workspace")).value;
  expect((await request(page, "data/tasks", "PUT", { value: [task], version: initial.tasks?.version || 0 })).status).toBe(200);
  // The timer opens from the floating launcher at the bottom right, not from the sidebar or settings.
  await expect(page.locator("#focus-launcher")).toHaveCount(1);
  await expect(page.locator("#sidebar [data-action=open-focus], .settings-page [data-action=open-focus]")).toHaveCount(0);
  let panel = await openTimer(page);
  expect(await panel.evaluate(element => getComputedStyle(element).animationName)).toBe("focus-panel-in");
  const ready = panel.locator("#focus-stage[data-state=ready]");
  await expect(ready.getByRole("group", { name: "设置专注时长" })).toBeVisible();
  await expect(ready.getByText("准备开始", { exact: true })).toBeHidden();
  await expect(ready.getByText("点击分秒自定义时长", { exact: true })).toBeHidden();
  await expect(panel.getByRole("group", { name: "常用时长" }).getByRole("radio")).toHaveCount(2);
  await expectIconActions(panel, ["开始"]);
  await captureFocus(page, info.project.name, "ready");
  await panel.getByRole("radio", { name: "50 分钟" }).check();
  await expect(panel.getByLabel("分钟", { exact: true })).toHaveValue("50");
  await expect(panel.getByLabel("秒钟", { exact: true })).toHaveValue(/^0{1,2}$/);
  await panel.getByRole("radio", { name: "25 分钟" }).check();
  await linkTask(panel, task.title);
  await panel.getByRole("button", { name: "开始", exact: true }).click();
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  await expectIconActions(panel, ["提前结束", "暂停"]);
  await expect(panel.locator("[data-focus-total]")).toHaveCount(0);
  await expect(panel.getByText("关闭这个窗口后，计时仍会继续。")).toHaveCount(0);
  await expect(taskPicker(panel)).toHaveCount(0);
  expect((await request(page, "workspace")).value.focus.value).toMatchObject({ running: true, duration: 1500, taskId: task.id });
  // After closing a running round the launcher keeps showing the countdown.
  await panel.getByRole("button", { name: "关闭专注计时" }).click();
  const launcher = page.locator("#focus-launcher");
  await expect(launcher).toHaveClass(/is-live/);
  await expect(launcher.locator(".focus-launcher-time")).toHaveText(/^2[45]:\d\d$/);
  await expect(launcher).toBeVisible();
  await expect(launcher).toHaveCSS("visibility", "visible");
  await captureFocus(page, info.project.name, "docked");
  await page.reload();
  await expect(page.locator("#focus-launcher .focus-launcher-time")).toHaveText(/^2[45]:\d\d$/);
  panel = await openTimer(page);
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  await panel.getByRole("button", { name: "暂停" }).click();
  await expect(panel.locator(".focus-status")).toHaveText("已暂停");
  await expectIconActions(panel, ["提前结束", "继续"]);
  const paused = (await request(page, "workspace")).value.focus;
  expect(paused.value).toMatchObject({ running: false, taskId: task.id });
  await page.reload();
  panel = await openTimer(page);
  await expect(panel.locator(".focus-status")).toHaveText("已暂停");
  await panel.getByRole("button", { name: "继续" }).click();
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  const before = (await request(page, "workspace")).value;
  const otherTab = await page.context().newPage();
  await passToAPI(otherTab);
  await otherTab.goto("/");
  await expect(otherTab.locator(".account-name")).toContainText("owner");
  // The name shows before the workspace read ends, and a tap during loading is ignored.
  await expect(otherTab.locator(".loading-state")).toHaveCount(0);
  await otherTab.waitForLoadState("networkidle");
  await otherTab.locator('[data-task-complete="' + task.id + '"]').click();
  // The paused browser clock also applies to the new tab. A mailbox or
  // teaching status refresh may interrupt the strike-through animation.
  // Let its 600 ms fallback elapse while keeping the focus round running.
  await page.clock.fastForward(700);
  await expect.poll(async () => (await request(otherTab, "workspace")).value.tasks.value[0].status)
    .toBe("completed");
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  const remainingMillis = await page.evaluate(endsAt => endsAt - Date.now(), before.focus.value.endsAt);
  await page.clock.fastForward(remainingMillis + 250);
  const actual = panel.getByLabel("实际用时（分钟）");
  await expect(actual).toHaveValue("25");
  await expect(panel.getByRole("heading", { name: "确认实际用时" })).toHaveCount(0);
  await expect(panel.locator(".focus-round")).toContainText(task.title);
  await expect(taskPicker(panel)).toHaveCount(0);
  await expect(panel.getByRole("button", { name: "下一轮专注", exact: true })).toHaveCount(0);
  expect((await request(page, "workspace")).value.feedback?.value || []).toEqual([]);
  await actual.fill("43");
  const recordedAt = await page.evaluate(() => new Date().toISOString());
  expect((await request(otherTab, "data/feedback", "PUT", {
    value: [{ taskId: task.id, actualMinutes: 36, recordedAt }], version: before.feedback?.version ?? 0,
  })).status).toBe(200);
  await panel.getByRole("button", { name: "保存实际用时" }).click();
  await expect(panel.getByRole("alert")).toContainText("已在其他窗口更新");
  await expect(panel.getByText("当前已保存：36 分钟", { exact: true })).toBeVisible();
  await expect(actual).toHaveValue("43");
  await otherTab.close();
  await panel.getByRole("button", { name: "保存实际用时" }).click();
  await expect(panel.locator(".focus-saved")).toHaveText("已记录 43 分钟");
  if (process.env.NIUMA_FOCUS_SCREENSHOTS) await panel.screenshot({ path: `${process.env.NIUMA_FOCUS_SCREENSHOTS}/focus-${info.project.name}.png` });
  await page.reload();
  panel = await openTimer(page);
  await expect(panel.getByLabel("实际用时（分钟）")).toHaveValue("43");
  await panel.getByRole("button", { name: "下一轮专注", exact: true }).click();
  await expect(ready).toBeVisible();
  await expect(taskPicker(panel)).toHaveValue("");
  // The server clock did not advance with the Playwright clock.
  await page.clock.setSystemTime(Date.now());
  await panel.getByRole("button", { name: "开始", exact: true }).click();
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  await expect(panel.getByRole("button", { name: "完成", exact: true })).toHaveCount(0);
  await panel.getByRole("button", { name: "提前结束", exact: true }).click();
  await expect(panel.locator(".focus-status")).toHaveText("已提前结束");
  await panel.getByRole("button", { name: "关闭专注计时" }).click();
  await startAccount(page, "other");
  panel = await openTimer(page);
  await expect(panel.getByLabel("分钟", { exact: true })).toHaveValue("25");
  await taskPicker(panel).fill(task.title);
  await expect(panel.getByRole("option", { name: task.title, exact: true })).toHaveCount(0);
  expect((await request(page, "workspace")).value.feedback?.value || []).toEqual([]);
});

test("validates a custom clock and uses the combined active time when completing a task", async ({ page }, info) => {
  const earlyFinish = focusTimerExamples.customEarlyFinish;
  await freezeClock(page);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  const initial = (await request(page, "workspace")).value;
  expect((await request(page, "data/tasks", "PUT", {
    value: [task], version: initial.tasks?.version ?? 0,
  })).status).toBe(200);

  let panel = await openTimer(page);
  const minutes = panel.getByLabel("分钟", { exact: true });
  const seconds = panel.getByLabel("秒钟", { exact: true });
  const start = panel.getByRole("button", { name: "开始", exact: true });
  await minutes.fill("00");
  await seconds.fill("00");
  await start.click();
  await expect(panel.getByRole("alert")).toHaveText("专注时长至少为 1 秒。");
  await expect(minutes).toBeFocused();
  await minutes.fill("01");
  await seconds.fill("60");
  await start.click();
  await expect(panel.getByRole("alert")).toHaveText("秒数请输入 00 到 59。");
  await expect(seconds).toBeFocused();
  const afterInvalid = (await request(page, "workspace")).value;
  expect(afterInvalid.focus).toEqual(initial.focus);

  await panel.getByRole("radio", { name: "25 分钟" }).check();
  await expect(minutes).toHaveValue("25");
  await expect(panel.getByRole("alert")).toBeEmpty();
  await minutes.fill("1");
  await seconds.fill("30");
  await seconds.press("Tab");
  await expect(minutes).toHaveValue("01");
  await linkTask(panel, task.title);
  await start.click();
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  await expect(minutes).toHaveCount(0);
  await expect(seconds).toHaveCount(0);
  const timer = panel.getByRole("timer", { name: "剩余时间" });
  await expect(timer).toHaveText("01:30");
  await captureFocus(page, info.project.name, "running");
  expect((await request(page, "workspace")).value.focus.value).toMatchObject({
    duration: earlyFinish.duration, taskId: task.id, running: true,
  });

  await page.clock.runFor(12000);
  await expect(timer).toHaveText("01:18");
  await panel.getByRole("button", { name: "暂停", exact: true }).click();
  await expect(panel.locator(".focus-status")).toHaveText("已暂停");
  await captureFocus(page, info.project.name, "paused");
  const paused = (await request(page, "workspace")).value;
  expect(paused.focus.value.remaining).toBe(78);
  await page.reload();
  panel = await openTimer(page);
  await page.clock.fastForward(30000);
  await expect(timer).toHaveText("01:18");
  await panel.getByRole("button", { name: "提前结束", exact: true }).click();
  await expect(panel.locator(".focus-status")).toHaveText("已提前结束");
  const total = panel.locator("[data-focus-total]");
  await expect(total).toHaveText("00:12");
  await expect(panel.getByText(task.title, { exact: true })).toBeVisible();
  await expect(panel.getByText("设定时长", { exact: true })).toHaveCount(0);
  await expect(panel.getByText("专注用时", { exact: true })).toHaveCount(0);
  await expect(timer).toHaveCount(0);
  const finished = (await request(page, "workspace")).value;
  expect(finished.focus.value).toMatchObject({ ...earlyFinish, endsAt: expect.any(Number) });
  expect(finished.tasks.value[0].status).toBe("not_started");
  expect(finished.feedback?.value || []).toEqual([]);
  await expect(panel.getByLabel("实际用时（分钟）")).toHaveCount(0);

  await page.reload();
  panel = await openTimer(page);
  await expect(panel.locator(".focus-status")).toHaveText("已提前结束");
  await expect(total).toHaveText("00:12");
  await panel.getByRole("button", { name: "下一轮专注", exact: true }).click();
  await expect(taskPicker(panel)).toHaveValue(task.title);
  await minutes.fill("0");
  await seconds.fill("48");
  await start.click();
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  expect((await request(page, "workspace")).value.focus.value).toMatchObject({
    duration: 48, taskId: task.id, settledSecondsByTask: { [task.id]: 12 },
  });
  await page.clock.runFor(48000);
  await expect(panel.locator(".focus-status")).toHaveText("本轮专注结束");
  await expect(total).toHaveText("01:00");
  const offset = await total.evaluate(element => {
    const text = document.createRange();
    text.selectNodeContents(element);
    const digits = text.getBoundingClientRect();
    const stage = element.closest(".focus-stage").getBoundingClientRect();
    return Math.abs(digits.left + digits.width / 2 - stage.left - stage.width / 2);
  });
  expect(offset).toBeLessThan(2);
  await expect(panel.getByLabel("实际用时（分钟）")).toHaveCount(0);
  const footer = panel.locator(".focus-actions");
  const complete = footer.getByRole("button", { name: "完成", exact: true });
  await expect(footer.getByRole("button")).toHaveCount(2);
  await expect(complete.locator("svg")).toHaveCount(1);
  const { x, width } = await complete.boundingBox();
  const row = await footer.boundingBox();
  expect(Math.abs(x + width - row.x - row.width)).toBeLessThan(2);
  await captureFocus(page, info.project.name, "ended");
  await complete.click();
  const actual = panel.getByLabel("实际用时（分钟）");
  await expect(actual).toHaveValue("1");
  await expect(panel.locator("#focus-record-summary")).toBeFocused();
  const next = panel.getByRole("button", { name: "下一轮专注", exact: true });
  await expect(next).toHaveCount(0);
  await captureFocus(page, info.project.name, "recap");
  const completed = (await request(page, "workspace")).value;
  expect(completed.tasks.value[0]).toMatchObject({ id: task.id, status: "completed" });
  expect(completed.feedback?.value || []).toEqual([]);

  await page.reload();
  panel = await openTimer(page);
  await expect(actual).toHaveValue("1");
  await actual.fill("1.75");
  await actual.press("Tab");
  await expect(actual).toHaveValue("2");
  await panel.getByRole("button", { name: "保存实际用时" }).click();
  await expect(panel.locator(".focus-saved")).toHaveText("已记录 2 分钟");
  await expect(next).toBeVisible();
  expect((await request(page, "workspace")).value.feedback.value[0]).toMatchObject({
    taskId: task.id, actualMinutes: 2,
  });
});

test("keeps a task open after a failed completion write and retries through the task queue", async ({ page }) => {
  await freezeClock(page);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  const initial = (await request(page, "workspace")).value;
  expect((await request(page, "data/tasks", "PUT", {
    value: [task], version: initial.tasks?.version ?? 0,
  })).status).toBe(200);
  const panel = await openTimer(page);
  await linkTask(panel, task.title);
  await panel.getByRole("button", { name: "开始", exact: true }).click();
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  await page.clock.runFor(12000);
  await panel.getByRole("button", { name: "提前结束", exact: true }).click();
  await expect(panel.locator(".focus-status")).toHaveText("已提前结束");
  let failedCompletionWrites = 0;
  await page.route("**/api/tasks/delta", route => {
    failedCompletionWrites++;
    return route.fulfill({ status: 503, json: { error: "本次任务状态未保存" } });
  }, { times: 1 });
  await panel.getByRole("button", { name: "完成", exact: true }).click();
  await expect(panel.getByRole("alert")).toContainText("本次任务状态未保存");
  expect(failedCompletionWrites).toBe(1);
  await expect(panel.locator(".focus-status")).toHaveText("已提前结束");
  await expect(panel.getByLabel("实际用时（分钟）")).toHaveCount(0);
  expect((await request(page, "workspace")).value.tasks.value[0].status).toBe("not_started");
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  await page.getByRole("button", { name: "重试保存", exact: true }).click();
  await expect.poll(async () => (await request(page, "workspace")).value.tasks.value[0].status)
    .toBe("completed");
  // The task is committed before the frontend refresh and success toast.
  // Start the virtual timeout only once that toast actually exists.
  const toast = page.locator("#toast");
  await expect(toast).toHaveClass(/\bvisible\b/);
  await expect(toast).toHaveText("已保存");
  await page.clock.fastForward(4000);
  await expect(toast).not.toHaveClass(/\bvisible\b/);
  await openTimer(page);
  await expect(panel.getByLabel("实际用时（分钟）")).toHaveValue("1");
  const completed = (await request(page, "workspace")).value;
  expect(completed.focus.value).toMatchObject({ running: false, remaining: 0, elapsedSeconds: 12 });
  expect(completed.tasks.value[0].status).toBe("completed");
  expect(completed.feedback?.value || []).toEqual([]);
});

test("finds eligible tasks by full pinyin, initials, and Chinese in the timer", async ({ page }) => {
  const shortViewport = page.viewportSize().width === 320;
  if (shortViewport) await page.setViewportSize({ width: 320, height: 360 });
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  const initial = (await request(page, "workspace")).value;
  expect((await request(page, "data/tasks", "PUT", {
    value: [task, research, { ...task, id: "finished", title: "已完成线性代数", status: "completed" }],
    version: initial.tasks?.version ?? 0,
  })).status).toBe(200);
  const panel = await openTimer(page);
  const picker = taskPicker(panel);
  for (const [query, title] of [
    ["xianxingdaishulianxi", task.title],
    ["xxds", task.title],
    ["chongqingdiaoyan", research.title],
    ["cqdy", research.title],
    ["重庆", research.title],
  ]) {
    await picker.fill(query);
    await expect(panel.getByRole("option", { name: title, exact: true })).toBeVisible();
    await expect(panel.getByRole("option", { name: title === task.title ? research.title : task.title, exact: true }))
      .toHaveCount(0);
  }
  await picker.fill("线性代数");
  await expect(panel.getByRole("option", { name: "已完成线性代数" })).toHaveCount(0);
  await picker.press("Escape");
  await expect(picker).toHaveAttribute("aria-expanded", "false");
  await expect(panel).toBeVisible();
  await picker.fill("重庆");
  await picker.press("ArrowDown");
  await picker.press("Enter");
  await expect(picker).toHaveValue(research.title);
  const start = panel.getByRole("button", { name: "开始", exact: true });
  if (shortViewport) {
    await start.scrollIntoViewIfNeeded();
    expect(await panel.evaluate(dialog => dialog.scrollTop)).toBeGreaterThan(0);
  }
  await start.click();
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
  expect((await request(page, "workspace")).value.focus.value.taskId).toBe(research.id);
});

function optionPoint(option) {
  return option.evaluate(element => {
    const rect = element.getBoundingClientRect();
    const menu = element.closest("#focus-task-menu").getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    const top = Math.max(rect.top, menu.top);
    const bottom = Math.min(rect.bottom, menu.bottom);
    const y = (top + bottom) / 2;
    return { x, y, reachable: top < bottom && element.contains(document.elementFromPoint(x, y)) };
  });
}

function pickerLayout(panel) {
  return panel.evaluate(dialog => {
    const bounds = element => {
      const { x, y, width, height } = element.getBoundingClientRect();
      return [x, y, width, height].map(value => Math.round(value * 2) / 2);
    };
    return {
      dialog: bounds(dialog),
      header: bounds(dialog.querySelector(".dialog-header")),
      input: bounds(dialog.querySelector("#focus-task-search")),
      footer: bounds(dialog.querySelector("#focus-actions")),
      dialogScroll: dialog.scrollTop,
      pageScroll: window.scrollY,
    };
  });
}

for (const taskCount of [2, 16]) {
  test("opens " + taskCount + " available tasks below the picker without shifting the timer", async ({ page }, info) => {
    const shortViewport = page.viewportSize().width === 320;
    if (shortViewport) await page.setViewportSize({ width: 320, height: 360 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    await passToAPI(page);
    await page.goto("/");
    await startAccount(page, "owner");
    const initial = (await request(page, "workspace")).value;
    const tasks = taskCount === 2 ? [task, research]
      : Array.from({ length: taskCount }, (_, index) => ({
        ...task, id: "scroll-task-" + index, title: "待办任务 " + (index + 1),
      }));
    expect((await request(page, "data/tasks", "PUT", {
      value: tasks, version: initial.tasks?.version ?? 0,
    })).status).toBe(200);
    if (taskCount > 2) {
      await page.reload();
      await expect.poll(() => page.evaluate(() => document.scrollingElement.scrollHeight))
        .toBeGreaterThan(page.viewportSize().height);
    }
    const panel = await openTimer(page);
    const picker = taskPicker(panel);
    await picker.scrollIntoViewIfNeeded();
    const before = await pickerLayout(panel);
    await picker.click();
    const menu = panel.locator("#focus-task-menu");
    const list = panel.getByRole("listbox", { name: "可选任务" });
    await expect(list.getByRole("option")).toHaveCount(taskCount + 1);
    expect(await pickerLayout(panel)).toEqual(before);
    const box = await menu.boundingBox();
    const frame = await panel.boundingBox();
    const input = await picker.boundingBox();
    const viewport = page.viewportSize();
    const gap = box.y - input.y - input.height;
    expect(gap).toBeGreaterThanOrEqual(0);
    expect(gap).toBeLessThanOrEqual(8);
    expect(Math.abs(box.x - input.x)).toBeLessThan(1);
    expect(Math.abs(box.width - input.width)).toBeLessThan(1);
    expect(box.y + box.height).toBeLessThanOrEqual(viewport.height + 1);
    if (!shortViewport && taskCount > 2) {
      expect(box.y + box.height).toBeGreaterThan(frame.y + frame.height);
    }
    if (taskCount > 2) await captureFocus(page, info.project.name, "picker-open");

    const lastTitle = tasks.at(-1).title;
    const first = list.getByRole("option", { name: "不关联任务", exact: true });
    const last = list.getByRole("option", { name: lastTitle, exact: true });
    const pointer = await optionPoint(first);
    expect(pointer.reachable).toBe(true);
    if (taskCount > 2) expect((await optionPoint(last)).reachable).toBe(false);
    await page.mouse.move(pointer.x, pointer.y);
    await page.mouse.wheel(0, 1200);
    if (taskCount > 2) {
      const innerOffset = () => first.evaluate(element =>
        element.getBoundingClientRect().top - element.closest("#focus-task-menu").getBoundingClientRect().top);
      await expect.poll(innerOffset).toBeLessThan(0);
    }
    await expect.poll(() => optionPoint(last)).toMatchObject({ reachable: true });
    const visibleLast = await optionPoint(last);
    await page.mouse.move(visibleLast.x, visibleLast.y);
    await page.mouse.wheel(0, 1200);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    expect(await pickerLayout(panel)).toEqual(before);
    const choice = await optionPoint(last);
    expect(choice.reachable).toBe(true);
    if (!shortViewport && taskCount > 2) expect(choice.y).toBeGreaterThan(frame.y + frame.height);
    if (shortViewport) await page.touchscreen.tap(choice.x, choice.y);
    else await page.mouse.click(choice.x, choice.y);
    await expect(picker).toHaveValue(lastTitle);
    await expect(menu).toBeHidden();
    expect(await pickerLayout(panel)).toEqual(before);

    if (taskCount > 2) {
      await picker.click();
      await picker.press("ArrowDown");
      await picker.press("Enter");
      await expect(picker).toHaveValue("");
      await picker.press("ArrowUp");
      await expect(picker).toHaveAttribute("aria-activedescendant", await last.getAttribute("id"));
      await expect.poll(() => optionPoint(last)).toMatchObject({ reachable: true });
      expect(await pickerLayout(panel)).toEqual(before);
      await picker.press("Enter");
      await expect(picker).toHaveValue(lastTitle);
      await expect(menu).toBeHidden();
      expect(await pickerLayout(panel)).toEqual(before);
    }
  });
}

test("reopening while starting waits for the pending write", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  const panel = await openTimer(page);
  expect(await panel.evaluate(element => getComputedStyle(element).animationName)).toBe("none");
  const opened = await panel.boundingBox();
  let markIntercepted, releaseWrite;
  const intercepted = new Promise(resolve => { markIntercepted = resolve; });
  const release = new Promise(resolve => { releaseWrite = resolve; });
  await page.route("**/api/data/focus", async route => {
    markIntercepted();
    await release;
    await route.fallback();
  });
  try {
    await panel.getByRole("button", { name: "开始", exact: true }).click();
    await intercepted;
    await page.keyboard.press("Escape");
    await expect(panel).toBeHidden();
    await expect(page.locator('[data-action="open-focus"]').locator("visible=true")).toBeFocused();
    await clickTimerEntry(page);
    await expect(panel.locator(".focus-notice")).toHaveText("正在读取计时…");
    expect(await panel.boundingBox()).toEqual(opened);
  } finally {
    releaseWrite();
  }
  await expect(panel.locator(".focus-status")).toHaveText("专注中");
});

test("keeps the timer and its controls steady while ticking and saving pause or resume", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await freezeClock(page);
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  const panel = await openTimer(page);
  const timer = panel.getByRole("timer", { name: "剩余时间" });
  const status = panel.locator(".focus-status");
  const ready = await panel.boundingBox();
  const measure = () => panel.evaluate(dialog => {
    const bounds = element => {
      const { x, y, width, height } = element.getBoundingClientRect();
      return [x, y, width, height].map(value => Math.round(value * 2) / 2);
    };
    return {
      dialog: bounds(dialog),
      clock: bounds(dialog.querySelector("[role=timer]")),
      controls: [...dialog.querySelectorAll(".focus-actions button")].map(bounds),
    };
  });
  await panel.getByRole("button", { name: "开始", exact: true }).click();
  await expect(timer).toHaveText("25:00");
  expect(await panel.boundingBox()).toEqual(ready);
  const baseline = await measure();
  await page.clock.runFor(1000);
  await expect(timer).toHaveText("24:59");
  expect(await measure(), "first countdown tick").toEqual(baseline);
  await page.clock.runFor(8000);
  await expect(timer).toHaveText("24:51");
  expect(await measure(), "countdown after additional ticks").toEqual(baseline);

  for (const [button, phase] of [["暂停", "已暂停"], ["继续", "专注中"]]) {
    let markHeld, releaseWrite;
    const held = new Promise(resolve => { markHeld = resolve; });
    const release = new Promise(resolve => { releaseWrite = resolve; });
    await page.route("**/api/data/focus", async route => {
      markHeld();
      await release;
      await route.fallback();
    }, { times: 1 });
    try {
      await panel.getByRole("button", { name: button, exact: true }).click();
      await held;
      await expect(status).toHaveText("正在保存…");
      expect(await measure(), "pending " + button).toEqual(baseline);
    } finally {
      releaseWrite();
    }
    await expect(status).toHaveText(phase);
    expect(await measure(), "confirmed " + button).toEqual(baseline);
  }
});

test("settings, completion, review, scheduling and locking share the same account", async ({ page }, info) => {
  await passToAPI(page);
  await page.goto("/");
  await startAccount(page, "owner");
  const initial = (await request(page, "workspace")).value;
  const future = new Date(Date.now() + (4 * 24 + 8) * 3600000).toISOString().slice(0, 10);
  const tasks = [
    { ...task, course: "线性代数" },
    { ...task, id: "essay", course: "计算机系统导论", title: "整理缓存实验结果并提交报告",
      due: { date: future, precision: "date" }, estimatedMinutes: 80 },
  ];
  expect((await request(page, "data/tasks", "PUT", { value: tasks, version: initial.tasks?.version ?? 0 })).status).toBe(200);
  expect((await request(page, "data/availability", "PUT", { owner: initial.taskWriteOwner,
    value: { startTime: "19:00", endTime: "22:00", weekdays: [0, 1, 2, 3, 4, 5, 6] },
    version: initial.availability?.version ?? 0 })).status).toBe(200);
  await page.reload();
  await openNav(page, "settings");
  const toggle = page.locator('[data-action="completion-ask-toggle"]');
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await page.reload();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  await openNav(page, "all");
  await page.locator('[data-task-complete="focus-task"]').click();
  await expect(page.locator("[data-completion-form]")).toHaveCount(0);
  await page.locator("#toast-extra").click();
  await page.locator("[data-completion-form] input").fill("35");
  await page.locator("[data-completion-form] button[type=submit]").click();
  await expect(page.locator("[data-completion-form]")).toHaveCount(0);
  await openNav(page, "settings");
  await page.locator('.settings-page [data-nav="review"]').click();
  const minutes = page.locator('[data-review-minutes="focus-task"]');
  await expect(minutes).toHaveText("35 分钟");
  await minutes.click();
  const form = page.locator("[data-review-minutes-form]");
  await form.locator("input").fill("42.5");
  await form.locator("[type=submit]").click();
  await expect(minutes).toHaveText("42.5 分钟");
  await expect(page.locator(".review-table")).toContainText("42.5 分钟");
  await expect(page.locator(".review-date")).toContainText("北京时间");
  await captureFocus(page, info.project.name, "weekly-review");
  await page.route("**/api/review/weekly**", route => route.fulfill({ status: 503, json: { error: "暂时不可用" } }), { times: 1 });
  await page.locator('[data-review-week="prev"]').click();
  await expect(page.locator(".review-page")).toContainText("仍是上次读取的统计");
  await expect(minutes).toHaveText("42.5 分钟");
  await page.locator('[data-review-week="retry"]').click();
  await expect(page.locator('[data-review-week="this"]')).toBeVisible();
  await expect(page.locator('[data-review-week="retry"]')).toHaveCount(0);
  await expect(minutes).toHaveCount(0);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.locator('[data-review-week="this"]').click();
  await expect(minutes).toHaveText("42.5 分钟");
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await openNav(page, "calendar");
  await expect(page.getByRole("button", { name: "安排学习", exact: true }).locator("span")).toBeVisible();
  await page.locator('[data-action="planner-open"]').click();
  await page.locator("[data-planner-generate]").click();
  await expect(page.locator(".planner-days")).toContainText(tasks[1].title);
  await expect(page.locator(".planner-summary")).toContainText("1 小时 20 分钟");
  await captureFocus(page, info.project.name, "study-preview");
  await page.locator("[data-planner-apply]").click();
  await expect(page.locator(".planner-dialog")).not.toBeVisible();
  const stored = (await request(page, "workspace")).value;
  expect(stored.feedback.value).toMatchObject([{taskId: task.id, actualMinutes: 42.5}]);
  const [block] = stored.tasks.value.find(item => item.id === "essay").plans;
  await page.getByRole("button", { name: "查看安排", exact: true }).click();
  await expect(page.locator("#calendar-jump")).toHaveValue(block.startAt.slice(0, 10));
  await expect(page.locator('.study-row[data-task-open="essay"]')).toBeInViewport();
  const lock = page.locator('[data-study-lock="essay"]');
  await expect(lock).toHaveAttribute("aria-pressed", "false");
  await lock.click();
  await expect(lock).toHaveAttribute("aria-pressed", "true");
  await page.reload();
  await expect(lock).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await captureFocus(page, info.project.name, "study-lock");
  await openNav(page, "settings");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await openNav(page, "all");
  await page.locator('[data-task-complete="essay"]').click();
  await expect(page.locator("#toast-undo")).toBeVisible();
  await expect(page.locator("#toast-extra")).toHaveCount(0);
});
