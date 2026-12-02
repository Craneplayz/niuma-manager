import { test, expect } from '@playwright/test';

test('save two offsets and turn off date reminders after clearing their clock', async ({ page }) => {
  // Exercise the settings repaint after worker registration without a platform permission prompt.
  await page.addInitScript(() => Object.defineProperty(Notification, 'permission', { get: () => 'default' }));
  const user = { id: 'reminder-account', name: '合成账号', email: 'reminders@example.test' };
  let rules = { version: 0, timedMinutes: [60], dateDays: [0], dateTime: '09:00' };
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    let json = {};
    if (path === '/api/auth/me') json = { user };
    if (path === '/api/recognition/batches') json = [];
    if (path === '/api/recognition/task-evidence') json = { evidence: [] };
    if (path === '/api/push/settings') json = { owner: user.id, service: 'ready', devices: [], test: null, reminderSchedule: rules };
    if (path === '/api/push/schedule') {
      const { owner, version, ...values } = route.request().postDataJSON();
      expect(owner).toBe(user.id);
      expect(version).toBe(rules.version);
      rules = { ...values, version: version+1 };
      json = rules;
    }
    return route.fulfill({ json });
  });
  await page.goto('/');
  await expect(page.locator('.account-entry #save-status')).toHaveText('已保存');
  const menu = page.locator('#sidebar-show');
  if (await menu.isVisible()) await menu.click();
  await page.getByRole('button', { name: '账号与数据' }).click();
  await page.getByRole('button', { name: '管理提醒' }).click();
  const edit = page.getByRole('button', { name: '修改提醒时间' });
  await edit.click();
  const timed = page.getByRole('group', { name: '有截止时刻的作业' });
  await timed.getByRole('spinbutton').fill('3');
  await timed.getByRole('combobox').selectOption({ label: '天' });
  await timed.getByRole('button', {name: '添加提醒'}).click();
  await timed.getByRole('spinbutton').last().fill('3');
  const save = page.getByRole('button', {name: '保存提醒时间'});
  await save.click();
  await expect(page.getByRole('dialog').getByRole('alert')).toContainText('重复');
  await timed.getByRole('spinbutton').last().fill('5');
  await timed.getByRole('combobox').last().selectOption({ label: '小时' });
  const dates = page.getByRole('group', { name: '仅有截止日期的作业' });
  await dates.getByLabel('提醒时刻（北京时间）').fill('');
  await dates.getByRole('button', { name: '移除仅日期提醒 1' }).click();
  await save.click();
  await expect(page.locator('.push-schedule-summary')).toContainText('提前 3 天、提前 5 小时');
  await expect(page.locator('.push-schedule-summary')).toContainText('已关闭');
  expect(rules).toEqual({ version: 1, timedMinutes: [4320,300], dateDays: [], dateTime: '09:00' });
  await expect(page.getByRole('button', { name: '开启本机提醒' })).toBeEnabled();
  await expect(edit).toBeFocused();
});
