import { test, expect } from '@playwright/test';
import { openNav } from './shell.js';

for (const source of ['text', 'files']) {
  test(`legacy ${source} bookmark opens teaching settings and defers independent history until visited`, async ({ page }) => {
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
        '/api/mail/accounts': { accounts: [], limit: 3 },
        '/api/sources/public/imports': { contract_version: 'import-history/0.1', imports: [] },
        '/api/sources/sync-schedule': { contract_version: 'source-sync/0.1', enabled: false, available: true, revision: 0, interval_minutes: 60 },
      };
      await route.fulfill({ json: data[path] || {} });
    });
    await page.goto('/?page=import&importSource=' + source);
    await expect(page.locator('.teaching-connection')).toContainText('synthetic-campus');
    await expect(page.locator('#import-text, #material-files')).toHaveCount(0);
    expect(requests.filter(p => p.startsWith('/api/materials/'))).toEqual([]);
    await expect(page).not.toHaveURL(/importSource=/);
    const historyRequests = () => requests.filter(path => path.endsWith('/text-jobs') || path.endsWith('/batches'));
    expect(historyRequests()).toEqual([]);
    await openNav(page, 'history');
    await expect(page.locator('.import-history-sources')).toBeVisible();
    expect(historyRequests().sort()).toEqual(['/api/recognition/batches', '/api/recognition/text-jobs']);
  });
}
