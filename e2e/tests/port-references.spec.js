// Production Next.js UI with mocked domain HTTP data; real DB coverage is separate.
import { test, expect } from '@playwright/test';

test('Analysis shows the vessel comparison without loading the port or MRV panels', async ({ page }) => {
  const referenceRequests = [];
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.startsWith('/api/operations/port-reference')) referenceRequests.push(path);
    const json = (data, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(data) });
    const user = { id: 'viewer-1', name: '참조 조회자', role: 'viewer', version: 1 };
    if (path === '/api/health') return json({ csrfToken: 'csrf-test', user, authenticated: true, publicAccess: false, llmConfigured: false });
    if (path === '/api/operations') return json({ ships: [
      { id: 'ship-1', name: '참조 선박 A', type: 'Bulk carrier', imo: '7422881', dwt: 1000, version: 3 },
      { id: 'ship-2', name: '미연결 선박 B', type: 'Bulk carrier', imo: '9074729', dwt: 1000, version: 2 },
      { id: 'sample', name: '가상 선박', type: 'Bulk carrier', dwt: 1000, version: 1, sample: true },
    ], records: [] });
    return json({ documents: [], reports: [], history: [], changes: [], logs: [], users: [], backups: [], skills: [] });
  });
  await page.goto('/operations');
  await page.locator('[data-tab=analysis]').click();
  await expect(page.locator('#ship')).toHaveValue('ship-1');
  await expect(page.getByText('비교 선박 추가', { exact: true })).toBeVisible();
  await expect(page.getByText('항구·선석 참조 비교', { exact: true })).toHaveCount(0);
  await expect(page.locator('[data-workflow=operations]')).toHaveCount(0);
  expect(referenceRequests).toEqual([]);
});
