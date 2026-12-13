import { test as base, expect } from '@playwright/test';
import { openNav, openTrash } from "./shell.js";
import { spawn } from 'node:child_process';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { once } from 'node:events';

const plainOrigin = 'http://plain.niuma.test';
const test = base.extend({
  browser: [async ({ playwright, launchOptions, headless, channel }, use) => {
    const browser = await playwright.chromium.launch({ headless, channel, ...launchOptions,
      args: [...(launchOptions.args || []), '--host-resolver-rules=MAP plain.niuma.test 127.0.0.1'] });
    try { await use(browser); }
    finally { await browser.close(); }
  }, { scope: 'worker' }],
});

// Exercise the real task/candidate transaction and browser journal. Routes below
// forward HTTP; individual tests only delay or interrupt transport.
const harness = String.raw`
import copy,hashlib,json,sys,time
from pathlib import Path
import app
app.DB=Path(sys.argv[1])/'bulk.sqlite3'
app.initialize(recover=False)
fixture=json.loads((Path(app.__file__).parent.parent/'contracts/text-to-app/text-contract-v0.2.json').read_text())
case=0
class Handler(app.Handler):
    def route(self):
        global case
        if self.path=='/__test/reset':
            case+=1
            users=[name+'-'+str(case) for name in ('alice','bob')]
            with app.connection() as db:
                for uid in users:
                    db.execute('INSERT INTO users VALUES(?,?,?,?,?)',(uid,uid+'@bulk.test',uid,'00'*16,'unused'))
                    db.execute('INSERT INTO sessions VALUES(?,?,?)',(hashlib.sha256(uid.encode()).hexdigest(),uid,time.time()+3600))
                    def task(id,title,**fields):
                        return dict(id=id,title=title,status='not_started',description='',course='数据结构',content_type='task',due=None,plans=[],subtasks=[],source='教学网',sourceUrl='https://example.test/course',**fields)
                    tasks=[task('a','同组 任务 A'),task('b','同组 任务 B'),task('c','其他任务 C'),task('notice','既有通知')]
                    tasks[0]['due']=dict(date='2026-10-20',time='18:00',precision='datetime')
                    tasks[1]['due']=dict(date='2026-10-21',precision='date')
                    tasks[2]['course']='其他课程'
                    tasks[3]['content_type']='notice'
                    db.execute('INSERT INTO workspace VALUES(?,?,?,1)',(uid,'tasks',json.dumps(tasks)))
                    request=copy.deepcopy(fixture['request']);request['request_id']='bulk-source'
                    cards=[]
                    for suffix,title,fields in [('new','同组 导入的新任务',{}),('change','任务 A 延期建议',dict(notice_type='postpone',target_reference='a')),('notice','培训通知',dict(content_type='notice'))]:
                        candidate=copy.deepcopy(fixture['expected']['tasks'][0])
                        candidate.update(dict(candidate_id='bulk-'+suffix,title=title,description='合成说明',course_or_project='数据结构',needs_review=True,review_reasons=['请确认内容'],notice_type='create',content_type='task',deadline=dict(kind='deadline',status='explicit',precision='date',value='2026-10-21')),**fields)
                        cards.append(candidate)
                        db.execute('INSERT INTO recognition_candidates(id,user_id,request_id,candidate) VALUES(?,?,?,?)',(uid+'-'+suffix,uid,'bulk-source',json.dumps(candidate)))
                    result=copy.deepcopy(fixture['expected']);result['tasks']=cards
                    db.execute('INSERT INTO recognition_batches(user_id,request_id,fingerprint,request,result,demo) VALUES(?,?,?,?,?,0)',(uid,'bulk-source','synthetic',json.dumps(request),json.dumps(result)))
                    app.recognition.publish_results(db, uid, request, app.ApiError)
                    stored=json.loads(db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (uid,)).fetchone()[0])
                    for item in stored:
                        if item.get('recognitionHistory'): item['id']='import-'+item['recognitionHistory'][0]['storageId']
                    db.execute("UPDATE workspace SET value=?,version=1 WHERE user_id=? AND name='tasks'", (json.dumps(stored),uid))
            return self.reply(200,dict(users=users))
        if self.path=='/__test/arrival':
            uid=self.body()['owner']
            with app.connection() as db:
                original=db.execute('SELECT candidate FROM recognition_candidates WHERE id=?',(uid+'-new',)).fetchone()
                candidate=json.loads(original['candidate']);candidate.update(candidate_id='bulk-arrival',title='新导入的待核对任务')
                db.execute('INSERT INTO recognition_candidates(id,user_id,request_id,candidate) VALUES(?,?,?,?)',(uid+'-arrival',uid,'bulk-source',json.dumps(candidate)))
                import recognition
                record=json.loads(db.execute("SELECT request FROM recognition_batches WHERE user_id=? AND request_id='bulk-source'",(uid,)).fetchone()[0])
                recognition.publish_results(db, uid, record, app.ApiError)
                batches=recognition.batches(db,uid)
            return self.reply(200,dict(batches=batches))
        return super().route()
with app.ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
    print('BULK_READY '+json.dumps(dict(url='http://127.0.0.1:'+str(server.server_port),cookie=app.runtime_environment.cookie_name())),flush=True)
    server.serve_forever()
`;

test.use({ timezoneId: 'Asia/Shanghai' });
test.describe.configure({ mode: 'serial' });
let folder, backend, api, cookie, users;
test.beforeAll(async () => {
  test.setTimeout(60000);
  folder = await mkdtemp(join(tmpdir(), 'niuma-task-bulk-'));
  const script = join(folder, 'harness.py'), root = resolve('..');
  await writeFile(script, harness);
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^(NIUMA_|DDL_|VITE_|WECHAT_|TEXT_HARNESS)/.test(key)));
  env.PYTHONPATH = root + ':' + join(root, 'server');
  env.NIUMA_ALLOWED_ORIGINS = 'http://127.0.0.1:' + (process.env.NIUMA_BROWSER_TEST_PORT || 18763) + ' ' + plainOrigin;
  backend = spawn(process.env.NIUMA_TEST_PYTHON || 'python3', ['-u', script, folder], { cwd: root, env, stdio: ['ignore', 'pipe', 'pipe'] });
  await new Promise((done, reject) => {
    let output = '', errors = '';
    const timer = setTimeout(() => reject(new Error('Bulk API startup: ' + errors + '; output: ' + output)), 40000);
    backend.on('error', error => { clearTimeout(timer); reject(error); });
    backend.stderr.on('data', bytes => { errors += bytes; });
    backend.on('exit', code => { clearTimeout(timer); reject(new Error('Bulk API exit ' + code + ': ' + errors)); });
    backend.stdout.on('data', bytes => {
      output += bytes;
      const line = output.split('\n').find(line => line.startsWith('BULK_READY '));
      if (line) { ({ url: api, cookie } = JSON.parse(line.slice(11))); clearTimeout(timer); done(); }
    });
  });
});
test.afterAll(async () => {
  if (backend && backend.exitCode === null) { backend.kill(); await once(backend, 'exit'); }
  if (folder) await rm(folder, { recursive: true, force: true });
});
test.beforeEach(async ({ request }) => {
  const response = await request.post(api + '/__test/reset');
  expect(response.ok()).toBeTruthy();
  ({ users } = await response.json());
});

test.afterEach(async ({ page }) => {
  // The real shell may still be refreshing the account when the final
  // assertion passes. Finish the plain-origin proxy requests before teardown.
  if (page.url().startsWith(plainOrigin + '/')) await page.unrouteAll({ behavior: 'wait' });
});

const row = (page, id) => page.locator(`[data-task-id="${id}"]`);
const importedRow = (page, suffix = 'new') => row(page, 'import-' + users[0] + '-' + suffix);
const action = (page, name) => page.locator(`[data-bulk-action="${name}"]:visible`);
const select = (page, id) => page.locator(`input[data-bulk-select="${id}"]`);
async function open(page, context) {
  await page.clock.setFixedTime(new Date('2026-10-20T04:00:00Z'));
  await context.addCookies([{ name: cookie, value: users[0], domain: '127.0.0.1', path: '/' }]);
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    return route.continue({ url: api + url.pathname + url.search });
  });
  await page.goto('/');
  await expect(row(page, 'a')).toBeVisible();
  await expect(importedRow(page)).toBeVisible();
}
async function navigate(page, name) {
  await openNav(page, { 全部任务: 'all', 通知: 'notices', 已完成: 'done', 临近截止: 'near', 日历: 'calendar' }[name] || name);
}
async function choose(page, ...ids) {
  if (!await action(page, 'select-all').count()) await action(page, 'enter').click();
  for (const id of ids) await select(page, id).check();
}
const snapshot = page => page.evaluate(async () => {
  const workspace = await (await fetch('/api/workspace')).json();
  const batches = await (await fetch('/api/recognition/batches')).json();
  return { ...workspace, items: batches.flatMap(batch => batch.items) };
});
// Visible rows may already reflect a pending operation. Check durability
// independently instead of using those rows as an acknowledgement.
async function savedSnapshot(page, version) {
  let result;
  await expect.poll(async () => (result = await snapshot(page)).tasks.version).toBe(version);
  return result;
}
const journal = page => page.evaluate(async owner => {
  const { readOperations } = await import('/src/task-journal.js');
  return readOperations(owner);
}, users[0]);
const confirmedTask = (state, suffix = 'new') => state.tasks.value.find(task => task.recognitionHistory?.some(event => event.storageId === users[0] + '-' + suffix));
async function changeDate(page, date) {
  await action(page, 'deadline').click();
  const form = page.locator('#bulk-deadline-form');
  await form.locator('input[name="date"]').fill(date);
  await form.getByRole('button', { name: '应用日期', exact: true }).click();
  await expect(form).not.toBeVisible();
}

test('a postponement opens as a notice and leaves the original task intact until the user edits it', async ({page, context}) => {
  await open(page, context);
  const before = (await snapshot(page)).tasks.value.find(t => t.id === 'a');
  await navigate(page, '通知');
  await importedRow(page, 'change').locator('.task-open').click();
  const drawer = page.locator('#task-drawer');
  await expect(drawer.getByLabel('修改已有任务')).toHaveValue('');
  await drawer.getByLabel('修改已有任务').selectOption('a');
  await drawer.getByRole('button', {name:'打开编辑'}).click();
  await expect(drawer.locator('#task-edit-form')).toHaveAttribute('data-id','a');
  expect((await snapshot(page)).tasks.value.find(t => t.id === 'a')).toEqual(before);
  await drawer.getByLabel('任务名称').fill('课后补交实验报告');
  await drawer.getByRole('button', {name:'保存任务'}).click();
  await expect.poll(async () => (await snapshot(page)).tasks.value.find(t => t.id === 'a').title).toBe('课后补交实验报告');
});

test('filter fields align and the bulk toggle stays in place', async ({ page, context }, info) => {
  await open(page, context);
  const toggle = page.getByRole('button', { name: '筛选', exact: true });
  const firstRow = page.locator('.task-row').first();
  const initialBox = await firstRow.boundingBox();
  await toggle.click();
  expect(await firstRow.boundingBox()).toEqual(initialBox);
  // 全部任务 mixes tasks and notices, so the date filter is labelled as a plain range.
  const source = page.getByLabel('来源', { exact: true });
  const from = page.getByLabel('日期范围起始日期');
  const to = page.getByLabel('日期范围结束日期');
  const [sourceBox, fromBox, toBox] = await Promise.all([source, from, to].map(field => field.boundingBox()));
  expect(sourceBox.height).toBe(fromBox.height);
  if (info.project.name === 'compact') expect(toBox.y).toBeGreaterThan(fromBox.y);
  else expect(toBox.y).toBe(fromBox.y);
  expect(toBox.height).toBe(fromBox.height);
  await source.selectOption({ label: '教学网' });
  await from.fill('2026-10-20');
  await to.fill('2026-10-20');
  await expect(row(page, 'a')).toBeVisible();
  await expect(row(page, 'b')).toHaveCount(0);
  await page.screenshot({ path: info.outputPath('filter-range.png') });

  await page.keyboard.press('Escape');
  await expect(toggle).toBeFocused();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await toggle.click();
  await expect(from).toHaveValue('2026-10-20');
  await page.locator('#task-search').click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(row(page, 'b')).toHaveCount(0);
  const enterBox = await action(page, 'enter').boundingBox();
  await action(page, 'enter').click();
  await expect(action(page, 'exit')).toBeVisible();
  expect(await action(page, 'exit').boundingBox()).toEqual(enterBox);
  await expect(page.locator('#bulk-controls .bulk-toolbar')).toHaveCSS('border-top-width', '0px');
  await action(page, 'exit').click();
  expect(await action(page, 'enter').boundingBox()).toEqual(enterBox);
  await expect(select(page, 'a')).toHaveCount(0);
  await page.getByRole('button', { name: '清除', exact: true }).click();
  await expect(row(page, 'b')).toBeVisible();
});

test('selection follows current filters and viewing a result preserves its saved state', async ({ page, context }, info) => {
  await open(page, context);
  await page.locator('#task-search').fill('同组');
  await action(page, 'enter').click();
  await action(page, 'select-all').click();
  await expect(page.locator('input[data-bulk-select]:checked')).toHaveCount(3);
  await expect(select(page, 'c')).toHaveCount(0);
  await expect(select(page, 'import-' + users[0] + '-change')).toHaveCount(0);
  await expect(row(page, 'a')).not.toContainText('待核对变更');
  await page.screenshot({ path: info.outputPath('bulk-mixed-selection.png'), fullPage: true });
  if (info.project.name !== 'desktop') {
    await importedRow(page).scrollIntoViewIfNeeded();
    await page.evaluate(() => window.scrollTo(0, document.scrollingElement.scrollHeight));
    await expect.poll(async () => {
      const last = await importedRow(page).boundingBox();
      const toolbar = await page.locator('#bulk-controls .bulk-toolbar').boundingBox();
      return last && toolbar ? last.y + last.height <= toolbar.y + 1 : false;
    }, { message: 'The last candidate must scroll completely above the fixed bulk toolbar' }).toBe(true);
    for (const button of await page.locator('#bulk-controls .bulk-toolbar button').all()) {
      const box = await button.boundingBox();
      expect(box.height).toBeGreaterThanOrEqual(44);
    }
  }
  await importedRow(page).locator('.task-open').click();
  await expect(page.locator('#task-drawer')).not.toContainText('待核对');
  await page.locator('#task-drawer [data-action="drawer-close"]').click();
  await action(page, 'deadline').click();
  await page.locator('#dialog').getByRole('button', { name: '取消', exact: true }).click();
  expect((await snapshot(page)).items.every(item => item.state === 'applied')).toBe(true);
  await page.locator('#task-search').fill('其他任务');
  await expect(page.locator('input[data-bulk-select]:checked')).toHaveCount(0);
  await expect(row(page, 'c')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath('bulk-filter-selection.png'), fullPage: true });
});


test('a commit in another tab refreshes an idle list without replacing its open editor', async ({ page, context }) => {
  await open(page, context);
  const other = await context.newPage();
  await open(other, context);
  await row(page, 'b').locator('.task-open').click();
  const drawer = page.locator('#task-drawer');
  await drawer.getByRole('button', { name: '编辑', exact: true }).click();
  const draft = drawer.getByLabel('任务名称', { exact: true });
  await draft.fill('尚未提交的编辑');
  const confirmed = other.waitForResponse(r => r.url().endsWith('/api/tasks/delta') && r.ok());
  await row(other, 'a').locator('[data-task-complete]').click();
  await confirmed;
  await expect(row(page, 'a')).toHaveCount(0, { timeout: 4000 });
  await expect(draft).toHaveValue('尚未提交的编辑');
});

test('newly arriving tasks stay unselected while existing selections survive the refresh', async ({ page, context, request }) => {
  await open(page, context);
  await choose(page, 'a', 'import-' + users[0] + '-new');
  const response = await request.post(api + '/__test/arrival', { data: { owner: users[0] } });
  expect(response.ok()).toBeTruthy();
  await page.evaluate(async () => {
    const { refreshStore } = await import('/src/team-store.js');
    const state = await refreshStore();
    window.dispatchEvent(new CustomEvent('niuma:bulk-saved', {detail:{state}}));
  });
  const arrival = page.locator('.task-row').filter({hasText:'新导入的待核对任务'});
  await expect(arrival.locator('input[data-bulk-select]')).not.toBeChecked();
  await expect(select(page, 'a')).toBeChecked();
  await expect(select(page, 'import-' + users[0] + '-new')).toBeChecked();
  await expect(page.locator('input[data-bulk-select]:checked')).toHaveCount(2);
});

test('bulk completion and undo leave a separate change notice untouched', async ({ page, context }, info) => {
  await open(page, context);
  await choose(page, 'a', 'import-' + users[0] + '-new');
  await action(page, 'complete').click();
  await expect(importedRow(page)).toHaveCount(0);
  await expect(row(page, 'a')).toHaveCount(0);
  const saved = await savedSnapshot(page, 2), created = confirmedTask(saved);
  expect(saved.tasks.version).toBe(2);
  expect(created.status).toBe('completed');
  expect(saved.tasks.value.find(task => task.id === 'a').status).toBe('completed');
  expect(saved.items.find(item => item.id === users[0] + '-new').state).toBe('applied');
  expect(saved.items.find(item => item.id === users[0] + '-change').state).toBe('applied');
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await expect(row(page, 'a')).toBeVisible();
  await expect(row(page, created.id)).toBeVisible();
  await expect(row(page, created.id).locator('.review-label')).toHaveCount(0);
  const undone = await savedSnapshot(page, 3);
  expect(confirmedTask(undone).status).toBe('not_started');
  expect(undone.items.find(item => item.id === users[0] + '-new').state).toBe('applied');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath('bulk-confirmed-and-undone.png'), fullPage: true });
});

test('mixed batch receipts and undo retain course colors and update calendar activity', async ({ page, context }) => {
  await open(page, context);
  const tone = await row(page, 'a').locator('.course-badge').getAttribute('data-course-tone');
  await expect(importedRow(page).locator('.course-badge')).toHaveAttribute('data-course-tone', tone);
  await choose(page, 'a', 'import-' + users[0] + '-new');
  await expect(row(page, 'a')).toHaveClass(/is-bulk-selected/);
  await expect(row(page, 'a').locator('.course-badge')).toHaveAttribute('data-course-tone', tone);
  await action(page, 'complete').click();
  await expect(importedRow(page)).toHaveCount(0);
  const created = confirmedTask(await savedSnapshot(page, 2));
  await openNav(page, "calendar");
  const today = page.locator('[data-calendar-drop-date="2026-10-20"]');
  // Completed work leaves the grid and is listed in the day panel instead.
  await expect(today).not.toHaveAttribute('data-activity-kind');
  await today.locator('.calendar-date-button').click();
  for (const id of ['a', created.id]) {
    await expect(page.locator(`.day-panel-completed [data-task-id="${id}"] .course-badge`)).toHaveAttribute('data-course-tone', tone);
  }
  await page.locator('#toast-undo').click();
  await expect(today).toHaveAttribute('data-activity-kind', 'pending');
  await expect(today).toHaveAttribute('data-activity-count', '1');
  await expect(page.locator('.day-panel-completed .task-row')).toHaveCount(0);
  await openNav(page, "all");
  for (const id of ['a', created.id]) {
    await expect(row(page, id).locator('.course-badge')).toHaveAttribute('data-course-tone', tone);
  }
  await savedSnapshot(page, 3);
});

test('mixed date changes preserve per-task times and can clear dates with an exact batch undo', async ({ page, context }) => {
  await open(page, context);
  await choose(page, 'a', 'import-' + users[0] + '-new');
  await changeDate(page, '2026-10-28');
  await expect(importedRow(page)).toBeVisible();
  const saved = await savedSnapshot(page, 2), created = confirmedTask(saved);
  expect(saved.tasks.value.find(task => task.id === 'a').due).toEqual({ date: '2026-10-28', time: '18:00', precision: 'datetime' });
  expect(created.due).toEqual({ date: '2026-10-28', precision: 'date' });
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await expect(row(page, 'a').locator('.task-deadline')).toContainText('18:00');
  await expect.poll(async () => (await snapshot(page)).tasks.value.find(task => task.id === 'a').due.date).toBe('2026-10-20');
  await choose(page, 'a', created.id);
  await changeDate(page, '');
  await expect.poll(async () => (await snapshot(page)).tasks.value.filter(task => ['a', created.id].includes(task.id)).every(task => task.due === null)).toBe(true);
  expect((await snapshot(page)).tasks.value.find(task => task.id === 'b').due.date).toBe('2026-10-21');
});

test('bulk trash hides the journaled rows before the reply, and a rejected write restores them', async ({ page, context }) => {
  await open(page, context);
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await page.route('**/api/tasks/bulk', async route => {
    await gate;
    await route.fulfill({ status: 503, json: { error: '合成保存失败' } });
  });
  try {
    await choose(page, 'a', 'b');
    await action(page, 'trash').click();
    await expect(row(page, 'a')).toHaveCount(0);
    await expect(row(page, 'b')).toHaveCount(0);
    await expect(page.locator('#bulk-controls')).toContainText('正在保存 2 项');
    expect(await journal(page)).toHaveLength(1);
    expect((await snapshot(page)).tasks.version).toBe(1);
    await expect(page.getByRole('button', { name: '撤销', exact: true })).toHaveCount(0);
  } finally {
    release();
  }
  await expect(row(page, 'a')).toBeVisible();
  await expect(row(page, 'b')).toBeVisible();
  await page.unroute('**/api/tasks/bulk');
  await page.getByRole('button', { name: '重试保存', exact: true }).click();
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await expect(row(page, 'a')).toBeVisible();
  await expect(row(page, 'b')).toBeVisible();
  await savedSnapshot(page, 3);
});

test('bulk deletion and undo restore both tasks with their original identities', async ({ page, context }) => {
  await open(page, context);
  await choose(page, 'a', 'import-' + users[0] + '-new');
  await action(page, 'trash').click();
  await expect(importedRow(page)).toHaveCount(0);
  await expect(row(page, 'a')).toHaveCount(0);
  await expect(page.getByRole('button', { name: '撤销', exact: true })).toBeVisible();
  const deleted = await snapshot(page);
  expect(deleted.tasks.value.find(task => task.id === 'a').recycleBin).toBeTruthy();
  expect(deleted.items.find(item => item.id === users[0] + '-new').state).toBe('applied');
  expect(confirmedTask(deleted).recycleBin).toBeTruthy();
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await expect(row(page, 'a')).toBeVisible();
  await expect(importedRow(page)).toBeVisible();
  const restored = await savedSnapshot(page, 3);
  expect(restored.tasks.value.find(task => task.id === 'a').recycleBin).toBeUndefined();
  expect(restored.items.find(item => item.id === users[0] + '-new')).toMatchObject({ state: 'applied', version: 2 });
  expect(confirmedTask(restored).recycleBin).toBeUndefined();
});

test('notifications use explicit read/unread states and completed tasks reopen together', async ({ page, context }) => {
  await open(page, context);
  await navigate(page, '通知');
  await choose(page, 'notice', 'import-' + users[0] + '-notice');
  await action(page, 'complete').click();
  // Read notices leave the open list and join 已完成, like completed tasks.
  await expect(importedRow(page, 'notice')).toHaveCount(0);
  const read = await savedSnapshot(page, 2), created = confirmedTask(read, 'notice');
  expect(read.tasks.value.find(task => task.id === 'notice').status).toBe('completed');
  expect(created.status).toBe('completed');
  await navigate(page, '已完成');
  await expect(importedRow(page, 'notice')).toHaveClass(/is-read/);
  await choose(page, 'notice', created.id);
  await action(page, 'reopen').click();
  await expect.poll(async () => (await snapshot(page)).tasks.value.filter(task => task.content_type === 'notice').every(task => task.status === 'not_started')).toBe(true);
  await navigate(page, '全部任务');
  // The 只看通知 filter persists across views; show tasks again.
  await page.locator('[data-action="filter-toggle"]').click();
  await page.locator('#kind-filter').selectOption('');
  await choose(page, 'a', 'b');
  await action(page, 'complete').click();
  await expect(row(page, 'a')).toHaveCount(0);
  await navigate(page, '已完成');
  await choose(page, 'a', 'b');
  await action(page, 'reopen').click();
  await expect(row(page, 'a')).toHaveCount(0);
  await expect.poll(async () => (await snapshot(page)).tasks.value.filter(task => ['a', 'b'].includes(task.id)).every(task => task.status === 'not_started')).toBe(true);
});

test('trash supports selecting and restoring an entire deleted group', async ({ page, context }) => {
  await open(page, context);
  await choose(page, 'a', 'b');
  await action(page, 'trash').click();
  await expect(row(page, 'a')).toHaveCount(0);
  await openTrash(page);
  const dialog = page.locator('.task-page.is-trash');
  await dialog.locator('[data-bulk-action="enter"]').click();
  await dialog.locator('[data-bulk-action="select-all"]').click();
  await expect(dialog.locator('input[data-bulk-trash-select]:checked')).toHaveCount(2);
  await dialog.locator('[data-bulk-action="restore"]').click();
  await expect.poll(async () => (await snapshot(page)).tasks.value.every(task => !task.recycleBin)).toBe(true);
  await navigate(page, '全部任务');
  await expect(row(page, 'a')).toBeVisible();
  await expect(row(page, 'b')).toBeVisible();
});

test('a rejected mixed batch keeps the task state and retries the original journaled operation', async ({ page, context }) => {
  await open(page, context);
  let attempts = 0;
  await page.route('**/api/tasks/bulk', async route => {
    attempts++;
    if (attempts === 1) await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: '合成暂时保存失败' }) });
    else await route.continue({ url: api + '/api/tasks/bulk' });
  });
  await choose(page, 'a', 'import-' + users[0] + '-new');
  await action(page, 'complete').click();
  await expect(page.getByRole('button', { name: '重试保存', exact: true })).toBeVisible();
  await expect(importedRow(page)).toBeVisible();
  await expect(row(page, 'a')).toBeVisible();
  expect((await snapshot(page)).tasks.version).toBe(1);
  expect((await snapshot(page)).items.find(item => item.id === users[0] + '-new').state).toBe('applied');
  expect(await journal(page)).toHaveLength(1);
  await expect(page.locator('#toast')).not.toContainText('已完成 2');
  await page.getByRole('button', { name: '重试保存', exact: true }).click();
  await expect(importedRow(page)).toHaveCount(0);
  await expect(row(page, 'a')).toHaveCount(0);
  await savedSnapshot(page, 2);
  await expect.poll(() => journal(page)).toHaveLength(0);
});

test('lost mixed response reconciles on reload without duplicating a confirmed candidate or increasing the version twice', async ({ page, context }) => {
  await open(page, context);
  let committed = false;
  await page.route('**/api/tasks/bulk', async route => {
    const response = await route.fetch({ url: api + '/api/tasks/bulk' });
    expect(response.ok()).toBeTruthy(); committed = true;
    await route.abort('failed');
  });
  await choose(page, 'a', 'import-' + users[0] + '-new');
  await action(page, 'complete').click();
  await expect.poll(() => committed).toBe(true);
  await expect(page.getByRole('button', { name: '重试保存', exact: true })).toBeVisible();
  expect(await journal(page)).toHaveLength(1);
  await page.unroute('**/api/tasks/bulk');
  await page.reload();
  await expect.poll(async () => (await journal(page)).length).toBe(0);
  await expect(importedRow(page)).toHaveCount(0);
  const saved = await snapshot(page);
  expect(saved.tasks.version).toBe(2);
  expect(saved.tasks.value.filter(task => task.recognitionHistory?.some(event => event.storageId === users[0] + '-new'))).toHaveLength(1);
  expect(saved.items.find(item => item.id === users[0] + '-new')).toMatchObject({ state: 'applied', version: 2 });
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await expect(row(page, 'a')).toBeVisible();
  await expect(row(page, confirmedTask(saved).id)).toBeVisible();
  const undone = await savedSnapshot(page, 3);
  expect(undone.tasks.version).toBe(3);
  expect(undone.tasks.value.find(task => task.id === 'a').status).toBe('not_started');
  expect(confirmedTask(undone).status).toBe('not_started');
  expect(undone.items.find(item => item.id === users[0] + '-new')).toMatchObject({ state: 'applied', version: 2 });
  await expect(row(page, confirmedTask(saved).id).locator('.review-label')).toHaveCount(0);
});

test('same-page retry recovers the receipt after a lost response and exposes a working whole-batch undo', async ({ page, context }) => {
  await open(page, context);
  let committed = false;
  await page.route('**/api/tasks/bulk', async route => {
    const response = await route.fetch({ url: api + '/api/tasks/bulk' });
    expect(response.ok()).toBeTruthy(); committed = true;
    await route.abort('failed');
  });
  await choose(page, 'a', 'import-' + users[0] + '-new');
  await action(page, 'complete').click();
  await expect.poll(() => committed).toBe(true);
  await expect(page.getByRole('button', { name: '重试保存', exact: true })).toBeVisible();
  expect(await journal(page)).toHaveLength(1);
  expect((await snapshot(page)).tasks.version).toBe(2);
  await page.unroute('**/api/tasks/bulk');
  await page.getByRole('button', { name: '重试保存', exact: true }).click();
  await expect(importedRow(page)).toHaveCount(0);
  await expect(row(page, 'a')).toHaveCount(0);
  await expect(page.locator('#toast')).toContainText(/已保存|已完成/);
  const saved = await savedSnapshot(page, 2), created = confirmedTask(saved);
  expect(saved.tasks.version).toBe(2);
  expect(created.status).toBe('completed');
  expect(await journal(page)).toHaveLength(0);
  await expect(page.getByRole('button', { name: '撤销', exact: true })).toBeVisible();
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await expect(row(page, 'a')).toBeVisible();
  await expect(row(page, created.id)).toBeVisible();
  await expect(row(page, created.id).locator('.review-label')).toHaveCount(0);
  const undone = await savedSnapshot(page, 3);
  expect(undone.tasks.version).toBe(3);
  expect(undone.tasks.value.find(task => task.id === 'a').status).toBe('not_started');
  expect(confirmedTask(undone).status).toBe('not_started');
  expect(undone.items.find(item => item.id === users[0] + '-new')).toMatchObject({ state: 'applied', version: 2 });
  expect(await journal(page)).toHaveLength(0);
});

test('an unrelated ordinary edit can queue behind a slow mixed batch and is preserved after both writes', async ({ page, context }) => {
  await open(page, context);
  let release, entered = false;
  const gate = new Promise(resolve => { release = resolve; });
  await page.route('**/api/tasks/bulk', async route => {
    entered = true; await gate;
    await route.continue({ url: api + '/api/tasks/bulk' });
  });
  try {
    await choose(page, 'a', 'import-' + users[0] + '-new');
    await action(page, 'complete').click();
    await expect.poll(() => entered).toBe(true);
    await row(page, 'c').locator('.task-open').click();
    const drawer = page.locator('#task-drawer');
    await drawer.getByRole('button', { name: '编辑', exact: true }).click();
    await drawer.getByLabel('任务名称', { exact: true }).fill('其他任务 C 保存期间编辑');
    await drawer.getByRole('button', { name: '保存任务', exact: true }).click();
    await expect(drawer).not.toBeVisible();
    release();
    await expect(importedRow(page)).toHaveCount(0);
    await expect(row(page, 'c')).toContainText('保存期间编辑');
    await expect.poll(async () => (await journal(page)).length).toBe(0);
    const saved = await snapshot(page);
    expect(saved.tasks.version).toBe(3);
    expect(saved.tasks.value.find(task => task.id === 'a').status).toBe('completed');
    expect(confirmedTask(saved).status).toBe('completed');
    expect(saved.tasks.value.find(task => task.id === 'c').title).toBe('其他任务 C 保存期间编辑');
  } finally { release(); }
});

test('account reset clears bulk selection and another account receives no previous selection or writes', async ({ page, context }) => {
  await open(page, context);
  await choose(page, 'a', 'import-' + users[0] + '-new');
  await page.evaluate(async () => (await import('/src/team-store.js')).logout());
  await expect(page.locator('input[data-bulk-select]:checked')).toHaveCount(0);
  await context.addCookies([{ name: cookie, value: users[1], domain: '127.0.0.1', path: '/' }]);
  await page.reload();
  await expect(row(page, 'a')).toBeVisible();
  await expect(action(page, 'enter')).toBeVisible();
  await expect(page.locator('input[data-bulk-select]')).toHaveCount(0);
  const saved = await snapshot(page);
  expect(saved.taskWriteOwner).toBe(users[1]);
  expect(saved.tasks.version).toBe(1);
  expect(saved.items.every(item => item.state === 'applied')).toBe(true);
});

async function openPlain(page, context, baseURL) {
  await page.clock.setFixedTime(new Date('2026-10-20T04:00:00Z'));
  await context.addCookies([{ name: cookie, value: users[0], domain: 'plain.niuma.test', path: '/' }]);
  await page.route(plainOrigin + '/**', async route => {
    const url = new URL(route.request().url());
    const target = url.pathname.startsWith('/api/') ? api + url.pathname + url.search
      : new URL(url.pathname + url.search, baseURL).href;
    // Forward the actual application and API; Chromium retains the unsafe origin.
    await route.fulfill({ response: await route.fetch({ url: target,
      headers: { ...route.request().headers(), host: new URL(target).host } }) });
  });
  await page.goto(plainOrigin + '/');
  await expect(row(page, 'a')).toBeVisible();
  await expect(importedRow(page)).toBeVisible();
  expect(await page.evaluate(() => ({ secure: isSecureContext, subtle: Boolean(crypto.subtle) })))
    .toEqual({ secure: false, subtle: false });
}
async function noPlainJournal(page) {
  expect(await page.evaluate(async () => (await indexedDB.databases()).map(db => db.name)))
    .not.toContain('niuma-task-journal-v1');
  expect(await page.evaluate(() => JSON.stringify({ ...localStorage, ...sessionStorage })))
    .not.toMatch(/同组|其他任务|合成说明/);
}

test('plain HTTP previews completion before receipt, queues an ordinary edit, and retains batch undo', async ({ page, context, baseURL }, info) => {
  await openPlain(page, context, baseURL);
  let release, committed = false;
  const gate = new Promise(resolve => { release = resolve; });
  await page.route('**/api/tasks/bulk', async route => {
    const response = await route.fetch({ url: api + '/api/tasks/bulk' });
    expect(response.ok()).toBeTruthy(); committed = true;
    await gate; await route.fulfill({ response });
  });
  try {
    await choose(page, 'a', 'import-' + users[0] + '-new');
    await action(page, 'complete').click();
    await expect.poll(() => committed).toBe(true);
    await expect(row(page, 'a')).toHaveCount(0);
    await expect(importedRow(page)).toHaveCount(0);
    await expect(page.locator('#toast')).not.toContainText('已完成 2');
    await row(page, 'c').locator('.task-open').click();
    const drawer = page.locator('#task-drawer');
    await drawer.getByRole('button', { name: '编辑', exact: true }).click();
    await drawer.getByLabel('任务名称', { exact: true }).fill('其他任务 C HTTP 排队编辑');
    await drawer.getByRole('button', { name: '保存任务', exact: true }).click();
    await expect(drawer).toBeVisible();
    await noPlainJournal(page);
    release();
    await expect(drawer).not.toBeVisible();
    await expect(importedRow(page)).toHaveCount(0);
    await expect(row(page, 'c')).toContainText('HTTP 排队编辑');
    const saved = await snapshot(page);
    expect(saved.tasks.version).toBe(3);
    expect(confirmedTask(saved).status).toBe('completed');
    await page.getByRole('button', { name: '撤销', exact: true }).click();
    await expect(row(page, 'a')).toBeVisible();
    await expect(row(page, confirmedTask(saved).id)).toBeVisible();
    const undone = await savedSnapshot(page, 4);
    expect(undone.tasks.version).toBe(4);
    expect(undone.tasks.value.find(task => task.id === 'c').title).toBe('其他任务 C HTTP 排队编辑');
    await noPlainJournal(page);
    await page.screenshot({ path: info.outputPath('http-bulk-and-ordinary-undone.png'), fullPage: true });
  } finally { release(); }
});

for (const failure of ['before commit', 'lost receipt']) {
  test(`plain HTTP mixed batch retries after ${failure} once and recovers whole-batch undo`, async ({ page, context, baseURL }) => {
    await openPlain(page, context, baseURL);
    let attempts = 0, original;
    await page.route('**/api/tasks/bulk', async route => {
      attempts++;
      const body = route.request().postDataJSON();
      if (!original) original = body.operation;
      else expect(body.operation).toEqual(original);
      if (attempts === 1 && failure === 'before commit') return route.fulfill({ status: 503, json: { error: '合成暂时保存失败' } });
      const response = await route.fetch({ url: api + '/api/tasks/bulk' });
      expect(response.ok()).toBeTruthy();
      if (attempts === 1) return route.abort('failed');
      await route.fulfill({ response });
    });
    await choose(page, 'a', 'import-' + users[0] + '-new');
    await action(page, 'complete').click();
    await expect(page.getByRole('button', { name: '重试保存', exact: true })).toBeVisible();
    await expect(row(page, 'a')).toBeVisible();
    await expect(importedRow(page)).toBeVisible();
    await noPlainJournal(page);
    await page.getByRole('button', { name: '重试保存', exact: true }).click();
    await expect(importedRow(page)).toHaveCount(0);
    await expect(row(page, 'a')).toHaveCount(0);
    const saved = await savedSnapshot(page, 2), created = confirmedTask(saved);
    expect(saved.tasks.version).toBe(2);
    expect(saved.tasks.value.filter(task => task.id === created.id)).toHaveLength(1);
    expect(attempts).toBe(failure === 'before commit' ? 2 : 1);
    await page.unroute('**/api/tasks/bulk');
    await page.getByRole('button', { name: '撤销', exact: true }).click();
    await expect(row(page, 'a')).toBeVisible();
    await expect(row(page, created.id)).toBeVisible();
    await savedSnapshot(page, 3);
    await noPlainJournal(page);
  });
}

test('plain HTTP mixed dates, deletion, undo, and trash restoration use their proper routes', async ({ page, context, baseURL }) => {
  await openPlain(page, context, baseURL);
  await choose(page, 'a', 'import-' + users[0] + '-new');
  await action(page, 'trash').click();
  await expect(row(page, 'a')).toHaveCount(0);
  expect((await snapshot(page)).items.find(item => item.id === users[0] + '-new').state).toBe('applied');
  await page.getByRole('button', { name: '撤销', exact: true }).click();
  await expect(row(page, 'a')).toBeVisible();
  await expect(importedRow(page)).toBeVisible();
  expect((await snapshot(page)).items.find(item => item.id === users[0] + '-new').state).toBe('applied');
  await choose(page, 'a', 'import-' + users[0] + '-new');
  await changeDate(page, '2026-10-28');
  await expect(importedRow(page)).toBeVisible();
  const dated = await snapshot(page), created = confirmedTask(dated);
  expect(dated.tasks.value.find(task => task.id === 'a').due).toEqual({ date: '2026-10-28', time: '18:00', precision: 'datetime' });
  expect(created.due).toEqual({ date: '2026-10-28', precision: 'date' });
  await choose(page, 'a', created.id);
  await action(page, 'trash').click();
  await expect(row(page, 'a')).toHaveCount(0);
  await openTrash(page);
  const dialog = page.locator('.task-page.is-trash');
  await dialog.locator('[data-bulk-action="enter"]').click();
  await dialog.locator('[data-bulk-action="select-all"]').click();
  await dialog.locator('[data-bulk-action="restore"]').click();
  await expect.poll(async () => (await snapshot(page)).tasks.value.every(task => !task.recycleBin)).toBe(true);
  await noPlainJournal(page);
});
