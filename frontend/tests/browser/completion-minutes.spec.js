import { test, expect } from "@playwright/test";

for (const enabled of [false, true]) test("完成后记录用时 " + (enabled ? "点击才打开，保存到当前任务" : "默认关闭，仍可撤销"), async ({page}) => {
  let version = 1;
  const task = {id: "lab", title: "数算作业", status: "not_started", plans: [], subtasks: [], due: null};
  const writes = [], reads = [];
  await page.route("**/api/**", async route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    let json = {};
    if (path === "/api/auth/me") json = {user: {id: "student", name: "同学", emailVerified: true}};
    if (path === "/api/workspace") json = {tasks: {version, value: [task]}, taskWriteOwner: "student",
      preferences: {version: 0, value: {askCompletionMinutes: enabled}}};
    if (path === "/api/data/tasks") {
      const body = req.postDataJSON();
      Object.assign(task, body.value[0]);
      json = {version: ++version, operationId: body.operation.id};
    }
    if (path === "/api/completion-minutes") {
      if (req.method() === "GET") reads.push(req.url());
      else writes.push(req.postDataJSON());
      json = {taskId: task.id, owner: "student", version, feedbackVersion: 0, generation: 0, actualMinutes: null};
    }
    await route.fulfill({json});
  });
  await page.goto("/");
  await page.locator('[data-task-complete="lab"]').click();
  const card = page.locator("[data-completion-form]");
  await expect(page.locator("#toast-undo")).toBeVisible();
  await expect(card).toHaveCount(0);
  expect(reads).toHaveLength(0);
  if (!enabled) {
    await expect(page.locator("#toast-extra")).toHaveCount(0);
    await page.locator("#toast-undo").click();
    await expect(page.locator('[data-task-id="lab"]')).toBeVisible();
    return;
  }
  await page.getByRole("button", {name:"记录用时", exact:true}).click();
  await expect(card).toBeInViewport({ratio: 1});
  await card.locator("input").fill("35");
  await card.getByRole("button", {name:"记下"}).click();
  await expect(card).toHaveCount(0);
  expect(writes).toMatchObject([{taskId: "lab", actualMinutes: 35}]);
});
