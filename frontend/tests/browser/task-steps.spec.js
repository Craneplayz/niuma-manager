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

async function openProposal(page, { loseReceipt = false } = {}) {
  const task = { id: 'essay', title: '课程报告', status: 'not_started', due: null, plans: [], subtasks: [] };
  const reads = { account: 0, workspace: 0, apply: 0 };
  let version = 1;
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    let json = {};
    if (path === '/api/auth/me') { reads.account++; json = { user: { id: 'student', name: '同学', emailVerified: true } }; }
    if (path === '/api/workspace') { reads.workspace++; json = { taskUpdates: true, tasks: { value: [task], version } }; }
    if (path === '/api/workspace/task-updates') json = { owner: 'student', version, generation: 0, tasks: [task] };
    if (path === '/api/decomposition/proposals') json = {
      taskId: task.id, requestId: 'preview', status: 'ready_to_plan',
      plan: { subtasks: [{ id: 's1', title: '写摘要', duration_minutes: 10 }, { id: 's2', title: '检查引用', duration_minutes: 20 }] },
    };
    if (path === '/api/decomposition/apply') {
      reads.apply++;
      task.subtasks = ['写摘要', '检查引用'].map((title, i) => ({ id: String(i), title, status: 'pending', estimatedMinutes: 10 * (i + 1) }));
      json = { value: [task], version: ++version };
      if (loseReceipt) return route.abort('failed');
    }
    await route.fulfill({ json });
  });
  await page.goto('/');
  await page.locator('[data-task-id="essay"] .task-open').click();
  await page.locator('[data-steps-start]').click();
  await expect(page.locator('[data-steps-apply]')).toBeVisible();
  return { reads, async changeTitle() {
    task.title = '课程报告（新要求）';
    version++;
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('niuma:task-revision')));
    await expect(page.locator('#drawer-heading')).toHaveText(task.title);
  } };
}

test('a real drawer redraw preserves the pending refinement, focus and selection', async ({ page }) => {
  const { changeTitle } = await openProposal(page);
  const draft = page.locator('[name="steps-extra"]');
  await draft.fill('已经写完摘要');
  await draft.evaluate(input => input.setSelectionRange(2, 4));
  await changeTitle();
  await expect(draft).toHaveValue('已经写完摘要', { timeout: 600 });
  await expect(draft).toBeFocused();
  expect(await draft.evaluate(input => [input.selectionStart, input.selectionEnd])).toEqual([2, 4]);
});

test('applying an AI plan uses the task receipt without reloading the workspace', async ({ page }) => {
  const { reads } = await openProposal(page);
  const before = { ...reads };
  await page.locator('[data-steps-apply]').click();
  await expect(page.locator('.steps-summary')).toContainText('0/2');
  expect(reads).toEqual({ ...before, apply: 1 });
});

test('a lost response after saving reloads the steps without replaying the write', async ({ page }) => {
  const { reads } = await openProposal(page, { loseReceipt: true });
  const before = reads.workspace;
  await page.locator('[data-steps-apply]').click();
  await expect(page.locator('.steps-summary')).toContainText('0/2', { timeout: 3000 });
  await expect(page.locator('#task-steps')).toContainText('已重新读取');
  await expect(page.locator('[data-steps-apply]')).toHaveCount(0);
  expect(reads.apply).toBe(1);
  expect(reads.workspace).toBe(before + 1);
});

test('demo tasks do not offer a live AI request', async ({ page }) => {
  const requests = [];
  await page.route('**/api/**', route => { requests.push(route.request().url()); return route.fulfill({json:{}}); });
  await page.goto('/?demo=1');
  await page.locator('[data-task-id] .task-open').first().click();
  await expect(page.locator('#drawer-heading')).toBeVisible();
  await expect(page.locator('[data-steps-start]')).toHaveCount(0, { timeout: 500 });
  expect(requests.filter(path => path.includes('/decomposition/'))).toEqual([]);
});
