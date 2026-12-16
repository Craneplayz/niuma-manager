import { test as base, expect } from '@playwright/test';
import { addTaskButton, openNav, openTrash } from "./shell.js";

const origin = 'http://plain.niuma.test';
// Keep Chromium's configured executable and its normal secure-context rules.
const test = base.extend({
  browser: [async ({ playwright, launchOptions, headless, channel }, use) => {
    const browser = await playwright.chromium.launch({
      headless, channel, ...launchOptions,
      args: [...(launchOptions.args || []), '--host-resolver-rules=MAP plain.niuma.test 127.0.0.1'],
    });
    try { await use(browser); }
    finally { await browser.close(); }
  }, { scope: 'worker' }],
});

const clone = value => structuredClone(value);
const marker = 'HTTP-PRIVATE-CONTENT-8327';
const row = (page, id) => page.locator(`[data-task-id="${id}"]`);
function deferred() {
  let resolve;
  return { promise: new Promise(done => { resolve = done; }), resolve: () => resolve() };
}
async function fixture(page, baseURL, { taskWriteDelta = false, rapid = false, failure = null } = {}) {
  let version = 1, dropReply = false, held = null, pendingJob = null, applied = 0;
  const acceptJob = deferred();
  const createdTaskId = 'synthetic-created';
  let tasks = [{ id: 'existing', title: marker + '-existing', description: marker + '-notes',
    course: null, content_type: 'task', status: 'not_started', completedAt: '', due: null,
    source: '手动添加', plans: [], subtasks: [] }];
  if (rapid) tasks = ['a', 'b', 'c', 'existing'].map(id => ({ ...clone(tasks[0]), id,
    subtasks: id === 'existing' ? [{ id: 'one', title: '阅读', status: 'pending' }, { id: 'two', title: '练习', status: 'pending', dependsOn: ['one'] }] : [] }));
  const receipts = new Map(), mutations = [], reconciliations = [];
  await page.addInitScript(() => {
    window.__insecurePersistence = { journalOpWrites: 0, storageValues: [] };
    const setItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      window.__insecurePersistence.storageValues.push(String(value));
      return setItem.call(this, key, value);
    };
    for (const name of ['put', 'add']) {
      const write = IDBObjectStore.prototype[name];
      IDBObjectStore.prototype[name] = function (...args) {
        if (this.transaction.db.name === 'niuma-task-journal-v1') window.__insecurePersistence.journalOpWrites++;
        return write.apply(this, args);
      };
    }
  });
  await page.route(origin + '/**', async route => {
    const request = route.request(), url = new URL(request.url());
    if (!url.pathname.startsWith('/api/')) {
      // The browser loads the real Vite app at the unsafe origin, not an iframe or a mocked app.
      const target = new URL(url.pathname + url.search, baseURL).href;
      return route.fulfill({ response: await route.fetch({ url: target,
        headers: { ...request.headers(), host: new URL(target).host } }) });
    }
    const path = url.pathname, body = request.postDataJSON();
    let value;
    if (path === '/api/auth/me') value = { user: { id: 'insecure-synthetic', name: '合成 HTTP 账号', emailVerified: true } };
    else if (path === '/api/workspace') value = { taskWriteOwner: 'insecure-synthetic',
      taskWriteGeneration: 0, taskWriteDelta, tasks: { value: tasks, version } };
    else if (path === '/api/recognition/batches') value = [];
    else if (path === '/api/tasks/reconcile') {
      reconciliations.push(clone(body));
      value = { applied: body.operations.filter(operation => receipts.has(operation.id)).map(operation => operation.id),
        tasks: { value: tasks, version }, generation: 0,
        candidates: [] };
    } else if (path === (taskWriteDelta ? '/api/tasks/delta' : '/api/data/tasks')) {
      const operation = body.operation, identity = JSON.stringify(operation);
      mutations.push({ path, body: clone(body) });
      const replayed = receipts.has(operation.id);
      if (replayed) expect(receipts.get(operation.id)).toBe(identity);
      else {
        expect(operation.owner).toBe('insecure-synthetic');
        expect(body.version).toBe(version);
        if (taskWriteDelta) {
          const changed = new Map(body.changes.map(task => [task.id, task]));
          expect([...changed.keys()]).toEqual([rapid ? operation.intent.id : createdTaskId]);
          tasks = tasks.map(task => clone(changed.get(task.id) ?? task));
        } else tasks = clone(body.value);
        version++;
        receipts.set(operation.id, identity); applied++;
      }
      value = { operationId: operation.id, version, replayed, ...(replayed ? { value: tasks } : {}) };
      const waiting = held; held = null;
      if (waiting) { waiting.entered.resolve(); await waiting.gate.promise; }
      if (dropReply) { dropReply = false; return route.abort('failed'); }
    } else if (path === '/api/recognition/task-evidence') value = { evidence: [] };
    else if (path === '/api/recognition/text-jobs') {
      if (request.method() === 'POST') {
        expect(pendingJob).toBeNull();
        expect(body.records[0].text).toBe(marker + '-new');
        pendingJob = { request_id: body.request_id, state: 'queued' };
        await acceptJob.promise;
      }
      value = { jobs: pendingJob ? [pendingJob] : [] };
    }
    else if (path === '/api/sources/credentials') value = { configured: Boolean(failure) };
    else if (path === '/api/sources/sync-runs') value = { contract_version: 'source-sync/0.1', runs: [], last_check: failure };
    else if (path === '/api/version') value = { environment: 'production', revision: 'synthetic-http' };
    else if (path === '/api/usage/visit') value = { offerRating: false };
    else if (path === '/api/usage/guest-visit') value = {};
    else if (path === '/api/mail/accounts') value = { accounts: [], limit: 5 };
    else if (path === "/api/tasks/duplicates/summary") value = { items: [] };
    else if (/^\/api\/tasks\/[^/]+\/duplicates$/.test(path)) value = { task_id: decodeURIComponent(path.split("/")[3]), items: [], sources: [], decisions: [] };
    else if (path === '/api/sources/public/imports') value = { contract_version: 'import-history/0.1', imports: [] };
    else throw new Error('Unexpected API: ' + path);
    return route.fulfill({ json: clone(value) });
  });
  await page.goto(origin + '/?page=tasks&scope=all&view=list');
  await expect(row(page, 'existing')).toBeVisible();
  expect(await page.evaluate(() => ({ origin: location.origin, secure: isSecureContext, subtle: Boolean(crypto.subtle) })))
    .toEqual({ origin, secure: false, subtle: false });
  return {
    mutations, reconciliations, receipts, createdTaskId, get jobArrived() { return pendingJob !== null; },
    acceptJob: acceptJob.resolve,
    finishJob() {
      expect(pendingJob.state).toBe('queued');
      pendingJob = { ...pendingJob, state: 'success' };
      tasks.push({ ...clone(tasks[0]), id: createdTaskId, title: marker + '-new', description: '',
        recognitionHistory: [{ requestId: pendingJob.request_id }] });
      version++;
    },
    get tasks() { return tasks; }, get version() { return version; }, get applied() { return applied; },
    dropNextReply() { dropReply = true; },
    holdNextReply() {
      const gate = deferred(), entered = deferred(); held = { gate, entered };
      return { entered: entered.promise, release: gate.resolve };
    },
  };
}
async function noLocalOperationContent(page) {
  const saved = await page.evaluate(async () => ({
    databases: (await indexedDB.databases()).map(database => database.name),
    journalOpWrites: window.__insecurePersistence.journalOpWrites,
    storage: JSON.stringify({ local: { ...localStorage }, session: { ...sessionStorage }, writes: window.__insecurePersistence.storageValues }),
  }));
  expect(saved.databases).not.toContain('niuma-task-journal-v1');
  expect(saved.journalOpWrites).toBe(0);
  expect(saved.storage).not.toContain(marker);
}
async function edit(page, id, title) {
  await row(page, id).locator('.task-open').click();
  const drawer = page.locator('#task-drawer');
  await drawer.getByRole('button', { name: '编辑', exact: true }).click();
  await drawer.getByLabel('任务名称', { exact: true }).fill(title);
  await drawer.getByRole('button', { name: '保存任务', exact: true }).click();
  await expect(drawer).not.toBeVisible();
}

test('ordinary HTTP supports task CRUD and restoration without local plaintext or early UI success', async ({ page, baseURL }, info) => {
  const f = await fixture(page, baseURL, { taskWriteDelta: true });
  const id = f.createdTaskId;
  try {
    await addTaskButton(page).click();
    const drawer = page.locator('#task-drawer');
    await drawer.locator('#quick-text').fill(marker + '-new');
    await drawer.getByRole('button', { name: '加入', exact: true }).click();
    // The drawer only leaves the pending submission state once it gets a receipt.
    await expect.poll(() => f.jobArrived).toBe(true);
    await expect(drawer).toBeVisible();
    await expect(row(page, id)).toHaveCount(0);
    await noLocalOperationContent(page);
    await page.screenshot({ path: info.outputPath('http-online-saving.png'), fullPage: true });
    f.acceptJob();
    await expect(drawer).not.toBeVisible();
    await expect(page.getByText('已收到，正在排队等待识别…')).toBeVisible();
    await expect(row(page, id)).toHaveCount(0);
    expect(f.mutations).toHaveLength(0);
    await noLocalOperationContent(page);
    f.finishJob();
    await expect(row(page, id)).toContainText(marker + '-new');
    await edit(page, id, marker + '-edited');
    await expect(row(page, id)).toContainText(marker + '-edited');
    await row(page, id).locator('[data-task-complete]').click();
    await expect(row(page, id)).toHaveCount(0);
    await page.getByRole('button', { name: '撤销', exact: true }).click();
    await expect(row(page, id)).toBeVisible();
    await expect.poll(() => f.applied).toBe(3);
    const slowDelete = f.holdNextReply();
    try {
      await row(page, id).locator('.task-open').click();
      await drawer.getByRole('button', { name: '移入回收站', exact: true }).click();
      await slowDelete.entered;
      await expect(drawer).toBeVisible();
      await expect(row(page, id)).toBeVisible();
      await noLocalOperationContent(page);
      slowDelete.release();
      await expect(drawer).not.toBeVisible();
      await expect(row(page, id)).toHaveCount(0);
    } finally { slowDelete.release(); }
    // Trash belongs to the main page footer; the mobile navigation would cover it.
    await expect(page.locator('#main')).not.toHaveAttribute('inert', '');
    await openTrash(page);
    await page.locator(`[data-restore-task="${id}"]`).click();
    await expect(page.locator(`[data-restore-task="${id}"]`)).toHaveCount(0);
    await openNav(page, 'all');
    await expect(row(page, id)).toBeVisible();
    expect(f.tasks.find(task => task.id === id).recycleBin).toBeUndefined();
    expect(f.tasks.find(task => task.id === id).status).toBe('not_started');
    expect(f.tasks.find(task => task.id === id).title).toBe(marker + '-edited');
    expect(f.version).toBe(7);
    expect(f.applied).toBe(5);
    expect(f.mutations.map(write => write.path)).toEqual(Array(5).fill('/api/tasks/delta'));
    await noLocalOperationContent(page);
  } finally { f.acceptJob(); }
});

test('ordinary HTTP retries a lost reply with the original operation identity and no duplicate mutation', async ({ page, baseURL }) => {
    const f = await fixture(page, baseURL); f.dropNextReply();
    const selected = row(page, 'existing');
    await selected.locator('[data-task-complete]').click();
    await expect(page.getByRole('button', { name: '重试保存', exact: true })).toBeVisible();
    await expect(selected).toBeVisible();
    expect(f.applied).toBe(1);
    const identity = f.mutations[0].body.operation.id;
    await noLocalOperationContent(page);
    await page.getByRole('button', { name: '重试保存', exact: true }).click();
    await expect(selected).toHaveCount(0);
    await expect(page.getByRole('button', { name: '重试保存', exact: true })).toHaveCount(0);
    expect(f.reconciliations.flatMap(body => body.operations.map(operation => operation.id))).toContain(identity);
    expect(f.mutations.map(write => write.body.operation.id)).toEqual([identity]);
    expect(f.receipts.size).toBe(1);
    expect(f.applied).toBe(1);
    expect(f.version).toBe(2);
    expect(f.tasks[0].status).toBe('completed');
    await noLocalOperationContent(page);
  });

test('three checks and undo update within 200 ms while delta takes 1.5 seconds', async ({ page, baseURL }) => {
  const f = await fixture(page, baseURL, { taskWriteDelta: true, rapid: true });
  let preferences = 0;
  await page.route('**/api/workspace?panel=preferences', route => { preferences++; return route.fallback(); });
  await page.route('**/api/tasks/delta', async route => {
    await new Promise(resolve => setTimeout(resolve, 1500));
    await route.fallback();
  });
  for (const id of ['a', 'b', 'c']) {
    const elapsed = await row(page, id).locator('[data-task-complete]').evaluate(button => {
      const row = button.closest('.task-row'), start = performance.now();
      button.click();
      return new Promise(resolve => {
        function check() {
          const ms = performance.now() - start;
          if (!row.isConnected || ms > 200) resolve(ms);
          else requestAnimationFrame(check);
        }
        check();
      });
    });
    expect(elapsed).toBeLessThan(200);
    await expect(row(page, id)).toHaveCount(0);
  }
  expect(f.mutations).toHaveLength(0);
  await page.locator('#toast-undo').click();
  await expect(row(page, 'c')).toBeVisible({ timeout: 200 });
  await expect.poll(() => f.applied, { timeout: 10000 }).toBe(4);
  expect(f.tasks.map(task => task.status)).toEqual(['completed', 'completed', 'not_started', 'not_started']);
  expect(preferences).toBe(0);
  await noLocalOperationContent(page);
});

test('failed delta rolls back and offers retry, and step previews respect dependencies', async ({ page, baseURL }) => {
  await fixture(page, baseURL, { taskWriteDelta: true, rapid: true });
  const gate = deferred();
  await page.route('**/api/tasks/delta', async route => {
    await gate.promise;
    await route.fulfill({ status: 503, json: { error: '合成故障' } });
  });
  await page.route('**/api/decomposition/steps/status', async route => {
    await new Promise(resolve => setTimeout(resolve, 400));
    await route.fulfill({ status: 503, json: { error: '合成故障' } });
  });
  await row(page, 'existing').locator('.task-open').click();
  const first = page.locator('[data-step-toggle="one"]'), second = page.locator('[data-step-toggle="two"]');
  await expect(second).toBeDisabled();
  await first.click();
  await expect(first).toBeChecked({ timeout: 200 });
  await expect(second).toBeEnabled();
  await expect(first).not.toBeChecked();
  await expect(second).toBeDisabled();
  await page.getByRole('button', { name: '关闭任务详情' }).click();
  try {
    await row(page, 'a').locator('[data-task-complete]').click();
    await expect(row(page, 'a')).toHaveCount(0, { timeout: 200 });
  } finally { gate.resolve(); }
  await expect(row(page, 'a')).toBeVisible();
  await expect(page.locator('.task-save-alert')).toContainText('修改未能确认');
  await expect(page.locator('[data-action="retry-save"]')).toBeVisible();
});

test('online-only save advice coexists with a dismissible teaching failure', async ({ page, baseURL }) => {
  await fixture(page, baseURL, { failure: { run_id: 'failed-sync', state: 'failed', updated_at: '2026-12-10T10:00:00Z' } });
  const status = page.locator('#sync-alert');
  await expect(status).toContainText('在线保存');
  await expect(status.locator('.teaching-sync-alert')).toBeVisible();
  await status.getByRole('button', { name: '忽略' }).click();
  await expect(status.locator('.teaching-sync-alert')).toHaveCount(0);
  await expect(status).toContainText('在线保存');
  await page.reload();
  await expect(row(page, 'existing')).toBeVisible();
  await expect(status.locator('.teaching-sync-alert')).toHaveCount(0);
});
