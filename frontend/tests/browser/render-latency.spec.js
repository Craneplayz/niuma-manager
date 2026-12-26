import { test, expect } from '@playwright/test';
import { openNav } from "./shell.js";

async function fixture(page, { calendar = false, holdReviews = false, updates = false, quickJobs = [], source = '文本导入' } = {}) {
  let releaseReviews;
  const reviewGate = new Promise(r => { releaseReviews = r; });
  let evidenceReads = 0, historyReads = 0, version = 1;
  const reads = { workspace: 0, updates: 0, jobs: 0 };
  let completed = false;
  let tasks = [{ id: 'a', title: '合成任务A', status: 'not_started', source, due: null, plans: [], subtasks: [] }];
  await page.route('**/api/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    let value;
    if (path === '/api/auth/me') value = { user: { id: 'render-synthetic', name: '合成检查', emailVerified: true } };
    else if (path === '/api/workspace') {
      reads.workspace++;
      value = { taskUpdates: updates, tasks: { version, value: tasks } };
    } else if (path === '/api/workspace/task-updates') {
      reads.updates++;
      value = { owner: 'render-synthetic', generation: 0, version, active: !completed };
      if (Number(new URL(req.url()).searchParams.get('version')) !== version) value.tasks = tasks;
    }
    else if (path === '/api/recognition/batches') {
      historyReads++;
      if (holdReviews) await reviewGate;
      value = [];
    }
    else if (path === '/api/recognition/text-jobs') {
      reads.jobs++;
      value = { jobs: quickJobs.map(id => ({ request_id: id, state: completed ? 'success' : 'recognizing' })) };
    }
    else if (path === '/api/sources/sync-schedule') value = { contract_version: 'source-sync/0.1', enabled: false, available: false, revision: 0, interval_minutes: 60 };
    else if (path === '/api/sources/credentials') value = req.method() === 'POST'
      ? { configured: true, username: req.postDataJSON().username } : { configured: false };
    else if (path === '/api/data/tasks') {
      const body = req.postDataJSON(); tasks = body.value; value = { version: ++version, operationId: body.operation?.id };
    } else if (path === '/api/recognition/task-evidence') {
      evidenceReads++;
      value = { evidence: [{
        original: '这是一段合成通知原文。', sourceLabel: '合成来源', quotes: [], sources: [],
        sourceEvidence: {
          course_context: { documents: [{ ref_id: 'ctx', source_label: '合成课程大纲' }], omitted_documents: 0 },
          references: [
            { ref_id: 'ctx', kind: 'course_context', read_state: 'complete', text: '请在期末前提交报告。' },
            { ref_id: 'pdf', kind: 'attachment', read_state: 'unread', label: '合成题目.pdf' },
          ],
        },
      }] };
    } else if (path === '/api/sources/sync-runs') value = { contract_version: 'source-sync/0.1', runs: [], last_check: null };
    else if (path === '/api/version') value = { environment: 'test', revision: 'synthetic' };
    else if (path === '/api/usage/guest-visit') value = {};
    else if (path === '/api/usage/visit') value = { offerRating: false };
    else if (path === '/api/mail/accounts') value = { accounts: [], limit: 5 };
    else if (path === "/api/tasks/duplicates/summary") value = { items: [] };
    else if (/^\/api\/tasks\/[^/]+\/duplicates$/.test(path)) value = { task_id: decodeURIComponent(path.split("/")[3]), items: [], sources: [], decisions: [] };
    else if (path === '/api/sources/public/imports') value = { contract_version: 'import-history/0.1', imports: [] };
    else throw new Error('Unexpected API: ' + path);
    await route.fulfill({ contentType: 'application/json', body: JSON.stringify(value) });
  });
  await page.goto(calendar ? '/?page=tasks&scope=all&view=calendar' : '/');
  return { releaseReviews, reads, finish(ids) {
    tasks = [...tasks, ...ids.map(id => ({ ...tasks[0], id, title: '新增 ' + id, recognitionHistory: [{ requestId: id }] }))];
    version++;
    completed = true;
  }, get historyReads() { return historyReads; }, get evidenceReads() { return evidenceReads; } };
}

test('a slow import history leaves the calendar and teaching settings usable', async ({ page }) => {
  const f = await fixture(page, { calendar: true, holdReviews: true });
  try {
    await expect(page.locator('.calendar-grid-wrap')).toBeVisible();
    await expect(page.locator('.sidebar [data-nav="all"] .nav-count')).toHaveText('1');
    expect(f.historyReads).toBe(0);
    const menu = page.getByRole('button', { name: '展开侧栏', exact: true });
    if (await menu.isVisible()) await menu.click();
    await openNav(page, "teaching");
    await expect(page.getByRole('heading', { name: '教学网', exact: true })).toBeVisible();
    expect(f.historyReads).toBe(0);
    await openNav(page, "history");
    await expect.poll(() => f.historyReads).toBe(1);
    await openNav(page, "teaching");
    await page.getByRole("button", { name: "连接教学网", exact: true }).click();
    const form = page.locator('[data-import-form="credentials"]');
    await form.getByLabel('教学网账号').fill('synthetic-campus');
    await form.getByLabel('教学网密码').fill('fixture-password');
    await form.getByRole('button', { name: '保存连接' }).click();
    await expect(form).not.toBeVisible();
    await expect(page.locator('.teaching-connection')).toContainText('已连接 synthetic-campus');
    const historyResponse = page.waitForResponse(r => new URL(r.url()).pathname === '/api/recognition/batches');
    f.releaseReviews();
    expect((await historyResponse).ok()).toBe(true);
  } finally { f.releaseReviews(); }
});


test('a status change reuses the open evidence pane and its disclosure state', async ({ page }, info) => {
  const f = await fixture(page, { source: '教学网' });
  await page.locator('[data-task-open="a"]').click();
  const drawer = page.locator('#task-drawer');
  const details = drawer.locator('.task-evidence-entry details').filter({ has: page.getByText('课程旁证', { exact: true }) });
  await expect(details).toBeVisible();
  await details.locator('summary').click();
  await expect(details.getByText('请在期末前提交报告。')).toBeVisible();
  await drawer.getByText('附件读取状态', { exact: true }).click();
  await expect(drawer.getByText('合成题目.pdf · 未读取')).toBeVisible();
  if (process.env.NIUMA_COURSE_EVIDENCE_SCREENSHOTS)
    await drawer.screenshot({ path: process.env.NIUMA_COURSE_EVIDENCE_SCREENSHOTS + '/course-evidence-' + info.project.name + '.png' });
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
  await openNav(page, "done");
  await page.locator('[data-task-open="a"]').click();
  await expect.poll(() => f.evidenceReads).toBe(2);
});

test('returning from teaching sync discovers saved tasks while the page stays open', async ({ page }) => {
  const f = await fixture(page, { updates: true });
  await openNav(page, "teaching");
  await openNav(page, "all");
  await expect(page.locator('[data-task-open="a"]')).toBeVisible();
  await expect.poll(() => f.reads.updates).toBeGreaterThanOrEqual(2);
  const fullReads = f.reads.workspace;
  f.finish(["teaching-result"]);
  await expect(page.locator('[data-task-open="teaching-result"]')).toBeVisible();
  expect(f.reads.workspace).toBe(fullReads);
});

test('three finished text jobs share their task read and idle polls keep task nodes', async ({ page }) => {
  const ids = ["one", "two", "three"];
  await page.addInitScript(ids => sessionStorage.setItem("quick-add:render-synthetic",
    JSON.stringify(ids.map(id => ({ kind: "text", id, requestId: id })))), ids);
  // Use the legacy backend to count receipt-driven workspace reads independently of the watcher.
  const f = await fixture(page, { quickJobs: ids });
  const row = page.locator('[data-task-id="a"]');
  await expect(row).toBeVisible();
  await expect.poll(() => f.reads.jobs).toBeGreaterThan(0);
  const node = await row.elementHandle(), before = f.reads.workspace;
  await expect.poll(() => f.reads.jobs).toBeGreaterThan(1);
  expect(await node.evaluate(el => el.isConnected)).toBe(true);
  f.finish(ids);
  for (const id of ids) await expect(page.locator('[data-task-open="' + id + '"]')).toBeVisible();
  expect(f.reads.workspace - before).toBe(1);
});
