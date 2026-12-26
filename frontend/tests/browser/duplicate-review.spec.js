import { test, expect } from "@playwright/test";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";
import { delimiter, join, resolve } from "node:path";

const seed = `
import json, sys, app
from test_event_publication import PublicationTests
# HTTP handlers can still be logging when setup returns. Reserve stdout for READY.
ready_out = sys.stdout
sys.stdout = sys.stderr
case = PublicationTests()
case.setUp()
try:
    left = dict(case.task, title="语音识别实验报告", course="人工智能", due="2031-09-01")
    right = dict(left, id="b", title="提交语音识别实验报告", due=None)
    case.put([left, right])
    print("READY " + json.dumps([case.url[:-4], app.runtime_environment.cookie_name()]), file=ready_out, flush=True)
    if sys.stdin.readline().strip() == "verify":
        case.assertEqual(case.state(), dict(value=[left, right], version=4))
        case.assertFalse(case.view("a")["items"])
finally:
    case.tearDown()
`;

test("a delayed merge, undo and separation persist without losing the dated task", async ({ page, context, baseURL }, info) => {
  const root = resolve("..");
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^(NIUMA_|DDL_|VITE_|WECHAT_)/.test(key)));
  env.PYTHONPATH = [root, join(root, "server")].join(delimiter);
  env.NIUMA_ALLOWED_ORIGINS = baseURL;
  const child = spawn(process.env.NIUMA_TEST_PYTHON || "python3", ["-u", "-c", seed], { cwd: root, env });
  const exited = once(child, "exit");
  let errors = "", verified = false, release;
  const hold = new Promise(resolve => { release = resolve; });
  child.stderr.on("data", data => { errors += data; });
  try {
    let origin, name;
    for await (const line of createInterface({ input: child.stdout })) {
      if (line.startsWith("READY ")) { [origin, name] = JSON.parse(line.slice(6)); break; }
    }
    expect(origin, errors).toBeTruthy();
    await context.addCookies([{ name, value: "alice", url: baseURL }]);
    let reads = 0, waiting = false, mismatched = true;
    const writes = [];
    await page.route("**/api/**", async route => {
      const request = route.request();
      const { pathname, search } = new URL(request.url());
      const url = origin + pathname + search;
      if (pathname === "/api/auth/me" || (pathname === "/api/workspace" && !search)) reads++;
      if (mismatched && pathname === "/api/tasks/b/duplicates") {
        mismatched = false;
        const response = await route.fetch({ url });
        const data = await response.json();
        return route.fulfill({ response, json: { ...data, tasks_version: data.tasks_version + 1 } });
      }
      if (request.method() !== "POST" || !pathname.includes("/duplicates/")) return route.continue({ url });
      writes.push([pathname.split("/").pop(), request.postDataJSON().tasks_version]);
      const response = await route.fetch({ url });
      if (pathname.endsWith("/merge")) { waiting = true; await hold; }
      if (pathname.endsWith("/different")) {
        // A mismatched receipt must fall back to a read, never install the bogus snapshot.
        return route.fulfill({ response, json: { ...await response.json(), operation_id: "another", tasks: { value: [], version: 50 } } });
      }
      return route.fulfill({ response });
    });
    await page.goto("/");
    const flags = page.locator(".task-flag.is-duplicate");
    await expect(flags).toHaveCount(2);
    const initial = reads;
    const drawer = page.locator("#task-drawer");
    await page.locator('[data-task-id="b"] .task-open').click();
    const keepDate = drawer.locator('[data-dup-keep-other="a"]');
    await expect(drawer.locator("#task-duplicates")).toContainText("内容已更新");
    await expect(keepDate).toHaveCount(0);
    await page.screenshot({ path: info.outputPath("duplicates-need-refresh.png") });
    await drawer.locator("[data-dup-retry]").click();
    await expect(keepDate).toHaveClass(/primary/);
    expect(reads).toBeGreaterThan(initial);
    expect(writes).toEqual([]);
    const before = reads;
    await expect(drawer.locator(".duplicate-deadline")).toContainText("不再按这个日期提醒");
    await keepDate.scrollIntoViewIfNeeded();
    expect(await drawer.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath("keep-date.png") });
    expect(await drawer.locator(".drawer-footer").evaluate(footer => {
      const box = footer.getBoundingClientRect();
      return Array.from(footer.children).every(item => {
        const { left, right } = item.getBoundingClientRect();
        return left >= box.left && right <= box.right;
      });
    })).toBe(true);
    await keepDate.click();
    await expect.poll(() => waiting).toBe(true);
    await drawer.locator('[data-action="drawer-close"]').click();
    release();
    await expect(page.locator('[data-task-id="b"]')).toHaveCount(0);
    await expect(drawer).not.toBeVisible();
    await page.locator('[data-task-id="a"] .task-open').click();
    await drawer.locator("[data-dup-undo]").click();
    await expect(flags).toHaveCount(2);
    // The dated side now comes from the workspace, not the other item's API projection.
    await expect(drawer.locator(".duplicate-compare > div").first()).toContainText("9月1日", { timeout: 2000 });
    await expect(drawer.locator(".duplicate-deadline")).toContainText("建议保留当前任务的日期");
    await expect(drawer.locator('[data-dup-merge="b"]')).toHaveClass(/primary/);
    expect(reads).toBe(before);
    await drawer.locator('[data-dup-different="b"]').click();
    await expect(drawer.locator(".duplicate-decisions")).toContainText("不是同一件事");
    expect(reads).toBeGreaterThan(before);
    expect(writes).toEqual([["merge", 1], ["undo", 2], ["different", 3]]);
    await page.reload();
    await expect(page.locator(".task-row")).toHaveCount(2);
    await page.locator('[data-task-id="a"] .task-open').click();
    await expect(drawer.locator(".duplicate-decisions")).toContainText("不是同一件事");
    await expect(flags).toHaveCount(0);
    verified = true;
  } finally {
    release();
    await page.close();
    if (child.exitCode === null) child.stdin.end(verified ? "verify\n" : "\n");
    const [code] = await exited;
    if (verified) expect(code, errors).toBe(0);
  }
});
