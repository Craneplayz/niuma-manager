import { test, expect } from '@playwright/test';

test('步骤立即更新，保存失败时恢复依赖，连续保存用最新版本', async ({page}) => {
  const task = {id: 'lab', title: '数据结构实验 · 最短路径', course: '数据结构与算法', status: 'not_started', due: null, plans: [],
    subtasks: ['阅读实验要求', '实现最短路径算法', '补充测试并提交报告'].map((title,i) => ({
      id: String(i+1), title, status: 'pending', estimatedMinutes: [15,60,25][i], dependsOn: i ? [String(i)] : []
    }))};
  let version = 1, reads = 0;
  const writes = [];
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    let json = {};
    if (path === '/api/auth/me') json = { user: { id: 'student', name: '同学', emailVerified: true } };
    if (path === '/api/workspace') { reads++; json = {tasks: {value: [task], version}}; }
    if (path === '/api/decomposition/steps/status') {
      const body = route.request().postDataJSON();
      writes.push(body.version);
      await new Promise(done => setTimeout(done, writes.length === 1 ? 550 : 200));
      if (writes.length === 1) return route.fulfill({status:503, json:{error:'模拟失败'}});
      task.subtasks.find(s => s.id === body.stepId).status = body.status;
      json = {value: [task], version: ++version};
    }
    await route.fulfill({json});
  });
  await page.goto('/');
  await page.locator('[data-task-id="lab"] .task-open').click();
  const first = page.locator('[data-step-toggle="1"]'), second = page.locator('[data-step-toggle="2"]');
  await expect(second).toBeDisabled();
  await first.click();
  await expect(second).toBeEnabled({timeout:200});
  await expect(first).not.toBeChecked();
  await expect(second).toBeDisabled();
  const initialReads = reads;
  await first.click();
  await second.click();
  await expect(page.locator('.steps-summary')).toContainText('2/3', {timeout:200});
  await expect.poll(() => version).toBe(3);
  expect(writes).toEqual([1, 1, 2]);
  expect(reads).toBe(initialReads);
  await expect(page.locator('.steps-summary')).toContainText('2/3');
});
