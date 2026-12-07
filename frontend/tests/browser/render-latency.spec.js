import { test, expect } from '@playwright/test';

async function fixture(page, { calendar = false, holdReviews = false } = {}) {
  let releaseReviews;
  const reviewGate = new Promise(r => { releaseReviews = r; });
  let evidenceReads = 0, historyReads = 0, version = 1;
  let tasks = [{ id: 'a', title: '合成任务A', status: 'not_started', source: '文本导入', due: null, plans: [], subtasks: [] }];
  await page.route('**/api/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    let value;
    if (path === '/api/auth/me') value = { user: { id: 'render-synthetic', name: '合成检查', emailVerified: true } };
    else if (path === '/api/workspace') value = { tasks: { version, value: tasks } };
    else if (path === '/api/recognition/batches') {
      historyReads++;
      if (holdReviews) await reviewGate;
      value = [];
    }
    else if (path === '/api/recognition/text-jobs') value = { jobs: [] };
    else if (path === '/api/sources/sync-schedule') value = { contract_version: 'source-sync/0.1', enabled: false, available: false, revision: 0, interval_minutes: 60 };
    else if (path === '/api/sources/credentials') value = { configured: false };
    else if (path === '/api/data/tasks') {
      const body = req.postDataJSON(); tasks = body.value; value = { version: ++version, operationId: body.operation?.id };
    } else if (path === '/api/recognition/task-evidence') {
      evidenceReads++; value = { evidence: [{ original: '这是一段合成通知原文。', sourceLabel: '合成来源', quotes: [], sources: [] }] };
    } else if (path === '/api/sources/sync-runs') value = { contract_version: 'source-sync/0.1', runs: [], last_check: null };
    else if (path === '/api/version') value = { environment: 'test', revision: 'synthetic' };
    else if (path === '/api/usage/guest-visit') value = {};
    else if (path === '/api/usage/visit') value = { offerRating: false };
    else throw new Error('Unexpected API: ' + path);
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(value) });
  });
  await page.goto(calendar ? '/?page=tasks&scope=all&view=calendar' : '/');
  return { releaseReviews, get historyReads() { return historyReads; }, get evidenceReads() { return evidenceReads; } };
}

test('calendar is usable without fetching import history until navigation to Import', async ({ page }) => {
  const f = await fixture(page, { calendar: true, holdReviews: true });
  try {
    await expect(page.locator('.calendar-grid-wrap')).toBeVisible();
    await expect(page.locator('[data-scope="all"] .nav-count')).toHaveText('1');
    expect(f.historyReads).toBe(0);
    const menu = page.getByRole('button', { name: '展开侧栏', exact: true });
    if (await menu.isVisible()) await menu.click();
    await page.getByRole('button', { name: '导入内容', exact: true }).click();
    await expect(page.getByRole('heading', { name: '导入', exact: true })).toBeVisible();
    await expect.poll(() => f.historyReads).toBe(1);
    const historyResponse = page.waitForResponse(r => new URL(r.url()).pathname === '/api/recognition/batches');
    f.releaseReviews();
    expect((await historyResponse).ok()).toBe(true);
  } finally { f.releaseReviews(); }
});


test('a status change reuses the open evidence pane and its disclosure state', async ({ page }) => {
  const f = await fixture(page);
  await page.locator('[data-task-open="a"]').click();
  const drawer = page.locator('#task-drawer'), details = drawer.locator('.task-evidence-entry details');
  await expect(details).toBeVisible();
  await details.locator('summary').click();
  const original = await details.elementHandle();
  expect(f.evidenceReads).toBe(1);
  await drawer.locator('[data-task-complete="a"]').click();
  await expect(drawer.getByRole('button', { name: '重新打开', exact: true })).toBeEnabled();
  expect(f.evidenceReads).toBe(1);
  expect(await original.evaluate(node => node.isConnected)).toBe(true);
  await expect(details).toHaveAttribute('open', '');
  await drawer.getByRole('button', { name: '关闭任务详情' }).click();
  const menu = page.getByRole('button', { name: '展开侧栏', exact: true });
  if (await menu.isVisible()) await menu.click();
  await page.locator('[data-scope="done"]').click();
  await page.locator('[data-task-open="a"]').click();
  await expect.poll(() => f.evidenceReads).toBe(2);
});
