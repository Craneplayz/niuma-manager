import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';

const example = JSON.parse(readFileSync(new URL('../../../contracts/examples/system-push.json', import.meta.url)));
const user = { id: example.owner, name: '合成账号', email: 'reminders@example.test' };
const defaults = { version: 0, timedMinutes: [60], dateDays: [0], dateTime: '09:00' };

async function openSettings(page) {
  const state = { rules: structuredClone(defaults), status: 200, reads: 0 };
  await page.addInitScript(() => {
    // Use the browser's real worker registration without an OS permission prompt.
    Object.defineProperty(Notification, 'permission', { get: () => 'default' });
    window.subscriptionReads = 0;
    PushManager.prototype.getSubscription = async () => { window.subscriptionReads++; return null; };
  });
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url());
    let json = {}, status = 200;
    if (url.pathname === '/api/auth/me') json = { user };
    if (url.pathname === '/api/recognition/batches') json = [];
    if (url.pathname === '/api/recognition/task-evidence') json = { evidence: [] };
    if (url.pathname === '/api/push/settings') {
      expect(url.searchParams.get('owner')).toBe(user.id);
      state.reads++;
      json = { ...example, devices: [], test: null, reminderSchedule: state.rules };
    }
    if (url.pathname === '/api/push/schedule') {
      const { owner, version, ...values } = route.request().postDataJSON();
      expect(owner).toBe(user.id);
      status = state.status;
      if (version !== state.rules.version) status = 412;
      if (status === 200) state.rules = json = { ...values, version: version + 1 };
      else json = { error: status === 412 ? '另一台设备已修改提醒时间' : '保存失败，请重试' };
    }
    return route.fulfill({ status, json });
  });
  await page.goto('/');
  await page.getByRole('button', { name: '作业提醒', exact: true }).click();
  await expect(page.getByRole('button', { name: '开启本机提醒' })).toBeEnabled();
  return state;
}

test('configure multiple reminders from the task header and keep the draft through a device refresh', async ({ page }) => {
  const state = await openSettings(page);
  const dialog = page.getByRole('dialog', { name: '作业提醒' });
  const timed = dialog.getByRole('tabpanel', { name: '有截止时刻' });
  const save = dialog.getByRole('button', { name: '保存提醒时间' });
  await expect(save).toBeDisabled();
  await timed.getByLabel('提前 1 小时', { exact: true }).uncheck();
  await timed.getByLabel('提前 3 天').check();
  await timed.getByLabel('提前 5 小时').check();
  await expect(timed.getByRole('listitem')).toHaveCount(2);
  await expect(timed.getByRole('listitem').last()).toContainText('13:00');
  await dialog.locator('summary').click();
  await expect(dialog.getByText('此账号尚未连接设备。')).toBeVisible();
  const initial = state.reads;
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect.poll(() => state.reads).toBeGreaterThan(initial);
  await expect(timed.getByLabel('提前 5 小时')).toBeChecked();
  await expect(dialog.getByText('此账号尚未连接设备。')).toBeVisible();
  expect(await page.evaluate(() => window.subscriptionReads)).toBe(0);
  await dialog.getByRole('tab', { name: '只有截止日期' }).click();
  const dates = dialog.getByRole('tabpanel', { name: '只有截止日期' });
  await dates.getByLabel('提醒时刻（北京时间）', { exact: true }).fill('');
  await dates.getByLabel('截止当天').uncheck();
  await save.click();
  await expect(dialog.locator('[data-save-note]')).toHaveText('已保存');
  expect(state.rules).toEqual({ version: 1, timedMinutes: [4320,300], dateDays: [], dateTime: '09:00' });
  await page.keyboard.press('Escape');
  await expect(page.getByRole('button', { name: '作业提醒', exact: true })).toBeFocused();
  await page.getByRole('button', { name: '作业提醒', exact: true }).click();
  await expect(timed.getByLabel('提前 3 天')).toBeChecked();
});

test('custom input validates duplicates, survives network errors and submits unfinished additions', async ({ page }) => {
  const state = await openSettings(page);
  const dialog = page.getByRole('dialog');
  const timed = dialog.getByRole('tabpanel');
  const save = dialog.getByRole('button', { name: '保存提醒时间' });
  await timed.getByRole('button', { name: '自定义时间' }).click();
  await timed.getByRole('spinbutton').fill('1');
  await timed.getByRole('button', { name: '添加', exact: true }).click();
  await expect(dialog.getByRole('alert')).toHaveText('这个时间已经选中。');
  await timed.getByRole('combobox').selectOption({ label: '分钟' });
  await timed.getByRole('spinbutton').fill('37');
  state.status = 503;
  await save.click();
  await expect(dialog.getByRole('alert')).toContainText('保存失败');
  await expect(timed.getByLabel('提前 37 分钟')).toBeChecked();
  state.status = 200;
  await save.click();
  await expect(dialog.locator('[data-save-note]')).toHaveText('已保存');
  expect(state.rules.timedMinutes).toEqual([60,37]);
});

test('a concurrent change can be read back without overwriting it', async ({ page }) => {
  const state = await openSettings(page);
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('checkbox', { name: '提前 3 天' }).check();
  state.rules = structuredClone(example.reminderSchedule);
  await dialog.getByRole('button', { name: '保存提醒时间' }).click();
  await expect(dialog.getByRole('alert')).toContainText('另一台设备');
  await dialog.getByRole('button', { name: '载入最新设置' }).click();
  await expect(dialog.getByLabel('提前 5 小时')).toBeChecked();
  await expect(dialog.getByLabel('提前 1 小时', { exact: true })).not.toBeChecked();
  const tab = dialog.getByRole('tab', { name: '有截止时刻' });
  await tab.focus();
  await page.keyboard.press('ArrowRight');
  await expect(dialog.getByRole('tab', { name: '只有截止日期' })).toBeFocused();
  await expect(dialog.getByLabel('截止当天')).toBeChecked();
  expect(state.rules).toEqual(example.reminderSchedule);
});
