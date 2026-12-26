import { test, expect } from '@playwright/test';
import { openNav } from './shell.js';
import { syncRun } from '../sync-fixtures.js';

async function mockTeaching(page) {
  const requests = [];
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    requests.push(path);
    const data = {
      '/api/auth/me': { user: { id: 'student', name: '学生', emailVerified: true } },
      '/api/workspace': { tasks: { version: 1, value: [] } },
      '/api/recognition/batches': [],
      '/api/recognition/text-jobs': { jobs: [] },
      '/api/sources/credentials': { configured: true, username: 'synthetic-campus' },
      '/api/sources/sync-runs': { contract_version: 'source-sync/0.1', runs: [] },
      '/api/mail/accounts': { accounts: [], limit: 5 },
      '/api/sources/public/imports': { contract_version: 'import-history/0.1', imports: [] },
      '/api/sources/sync-schedule': { contract_version: 'source-sync/0.1', enabled: false, available: true, revision: 0, interval_minutes: 60 },
    };
    await route.fulfill({ json: data[path] || {} });
  });
  return requests;
}

for (const source of ['text', 'files']) {
  test(`legacy ${source} bookmark opens teaching settings and defers independent history until visited`, async ({ page }) => {
    const requests = await mockTeaching(page);
    await page.goto('/?page=import&importSource=' + source);
    await expect(page.locator('.teaching-connection')).toContainText('synthetic-campus');
    await expect(page.locator('#import-text, #material-files')).toHaveCount(0);
    expect(requests.filter(p => p.startsWith('/api/materials/'))).toEqual([]);
    await expect(page).not.toHaveURL(/importSource=/);
    const historyRequests = () => requests.filter(path => path.endsWith('/text-jobs') || path.endsWith('/batches'));
    expect(historyRequests()).toEqual([]);
    await openNav(page, 'history');
    const groups = page.locator(".import-history-sources > .history-section");
    await expect(groups).toHaveCount(4);
    const text = page.locator('[data-history-group="text"]');
    await expect(text.locator("summary")).toContainText("暂无记录");
    await text.locator("summary").click();
    await expect(text.getByText("还没有粘贴识别或文件导入记录。")).toBeVisible();
    expect(requests.filter(p => p.endsWith("/ignored-items"))).toEqual([]);
    expect(historyRequests().sort()).toEqual(['/api/recognition/batches', '/api/recognition/text-jobs']);
  });
}

test('teaching recognition keeps its primary colors when the button becomes Stop', async ({ page }) => {
  await mockTeaching(page);
  let active = false;
  const run = syncRun({ id: 'color-test', state: 'crawling', states: [] });
  await page.route('**/api/sources/sync-runs', async route => {
    if (route.request().method() === 'POST') {
      active = true;
      await route.fulfill({ json: run });
    } else {
      await route.fulfill({ json: { contract_version: 'source-sync/0.1', runs: active ? [run] : [] } });
    }
  });
  await page.goto('/?page=import');
  const start = page.getByRole('button', { name: '开始识别' });
  await expect(start).toBeEnabled();
  await page.mouse.move(0, 0);
  const colors = await start.evaluate(el => {
    const style = getComputedStyle(el);
    return [style.backgroundColor, style.color, style.borderTopColor];
  });
  await start.click();
  await page.mouse.move(0, 0);
  const stop = page.getByRole('button', { name: '停止导入' });
  await expect(stop).toBeEnabled();
  await expect(stop.locator('.teaching-stop-icon')).toBeVisible();
  await expect(stop).toHaveCSS('background-color', colors[0]);
  await expect(stop).toHaveCSS('color', colors[1]);
  await expect(stop).toHaveCSS('border-top-color', colors[2]);
});

test('starting another recognition clears the previous completion until the new run finishes', async ({ page }, info) => {
  await mockTeaching(page);
  let sequence = 0, running = null, lastCheck = null;
  const finish = () => {
    lastCheck = { run_id: running.run_id, state: 'succeeded', updated_at: '2026-10-16T01:30:00Z', trigger: 'manual', changed: false };
    running = null;
  };
  await page.route('**/api/sources/sync-runs', async route => {
    if (route.request().method() === 'POST') {
      running = syncRun({ id: 'manual-' + ++sequence, state: 'crawling', states: [] });
      await route.fulfill({ status: 202, json: running });
    } else {
      await route.fulfill({ json: { contract_version: 'source-sync/0.1', runs: running ? [running] : [], last_check: lastCheck } });
    }
  });
  let releaseSchedule;
  const saving = new Promise(resolve => { releaseSchedule = resolve; });
  await page.route('**/api/sources/sync-schedule', async route => {
    if (route.request().method() === 'GET') return route.fallback();
    await saving;
    await route.fulfill({ json: { ...route.request().postDataJSON(), available: true, revision: 1 } });
  });
  await page.clock.install({ time: new Date('2026-10-16T01:30:00Z') });
  await page.clock.pauseAt(new Date('2026-10-16T01:30:01Z'));
  await page.goto('/?page=import');
  await page.getByRole('button', { name: '开始识别' }).click();
  await expect(page.getByRole('button', { name: '停止导入' })).toBeEnabled();
  finish();
  await page.clock.fastForward(2100);
  const toast = page.locator('#toast');
  await expect(toast).toHaveClass(/visible/);
  await expect(toast).toHaveText('已检查，没有新内容');

  await page.getByLabel('执行频率').selectOption('15');
  await page.getByRole('checkbox', { name: /允许定期读取/ }).check();
  await page.getByRole('button', { name: '启动并识别' }).click();
  try {
    await expect(page.getByRole('button', { name: '正在启动…' })).toBeDisabled();
    await expect(toast).not.toHaveClass(/visible/);
    await expect(page.locator('[data-source-sync-last-check]')).toHaveCount(0);
  } finally {
    releaseSchedule();
  }
  const stop = page.getByRole('button', { name: '停止同步' });
  await expect(stop).toBeEnabled();
  await expect(stop).toHaveAttribute('title', '正在采集');
  await page.clock.fastForward(2100);
  await expect(stop).toBeEnabled();
  await expect(toast).not.toHaveClass(/visible/);
  await page.screenshot({ path: info.outputPath('second-run-in-progress.png') });
  finish();
  await page.clock.fastForward(2100);
  await expect(toast).toHaveClass(/visible/);
  await expect(toast).toHaveText('已检查，没有新内容');
  expect(sequence).toBe(2);
});

test('teaching tasks use their saved title even with a stale title preference', async ({ page }) => {
  const requests = await mockTeaching(page);
  const title = '设计评图第一阶段材料要求';
  const legacy = '过时的标题建议';
  const task = {
    id: 'design-crit', title, course: '设计基础', description: '带一份线稿。', source: '教学网',
    status: 'not_started', due: { date: '2026-10-16', time: '18:30', precision: 'datetime' },
  };
  let reads = 0;
  await page.route('**/api/workspace', async route => {
    reads++;
    await route.fulfill({ json: {
      tasks: { version: 1, value: [task] },
      teachingTitlesPending: true,
      teachingTitleView: { account: 'campus', short: true, titles: { [task.id]: { original: title, title: legacy } } },
    } });
  });
  await page.clock.install({ time: new Date('2026-10-16T01:30:00Z') });
  await page.clock.pauseAt(new Date('2026-10-16T01:30:01Z'));
  await page.goto('/?page=tasks&scope=all&view=list');
  await expect(page.getByText(title, { exact: true }).first()).toBeVisible();
  await expect(page.getByRole('button', { name: /短标题|切回教学网原题/ })).toHaveCount(0);
  await page.locator('#task-search').fill(title);
  await expect(page.getByText(title, { exact: true }).first()).toBeVisible();
  await page.locator('[data-task-view="calendar"]').click();
  await expect(page.locator('.calendar-view [data-task-open="design-crit"]').first()).toContainText(title);
  await expect(page.getByText(legacy, { exact: true })).toHaveCount(0);
  const settled = reads;
  await page.clock.fastForward(20000);
  expect(reads).toBe(settled);
  expect(requests).not.toContain('/api/teaching/title-display');
});
