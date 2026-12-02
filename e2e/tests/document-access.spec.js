import {test, expect} from '@playwright/test';

test('administrators preview viewer documents and see draft scope impact before saving', async ({page}) => {
  const makeDocument = (id, title, scope, accessRoles) => ({
    id, logical_id: id, title, kind: 'sample', reference: id, version: '1',
    active: true, currentRevision: true, meta: {scope}, accessRoles,
    sections: [{id: id + '-chunk', heading: '본문', text: '가상 시연 문서'}],
  });
  const documents = [
    makeDocument('public', '공개 브리핑', 'all', ['admin', 'operator', 'viewer']),
    makeDocument('private', '관리자 검토 메모', 'admin', ['admin']),
  ];
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    const send = json => route.fulfill({json});
    if (path === '/api/health') return send({
      csrfToken: 'fixture', authenticated: true, user: {id: 'admin', name: 'Fixture', role: 'admin'},
    });
    if (path === '/api/documents') return send({documents});
    if (path === '/api/documents/public/access-impact') return send({answerCounts: {viewer: 3}});
    return send({ships: [], records: [], reports: [], skills: [], history: []});
  });

  await page.goto('/documents');
  const preview = page.locator('.sectiontitle').getByLabel('역할별 문서 미리보기');
  await expect(preview).toHaveValue('admin');
  await expect(preview.locator('option')).toHaveText(['관리자', '운영자', '일반 사용자']);
  expect((await preview.boundingBox()).width).toBeLessThan(180);
  await expect(page.getByRole('heading', {name: '관리자 검토 메모'})).toBeVisible();
  await preview.selectOption('viewer');
  await expect(page.getByRole('heading', {name: '관리자 검토 메모'})).toHaveCount(0);
  await expect(page.getByText('채팅 검색 대상', {exact: true})).toBeVisible();
  await page.getByRole('button', {name: '공개 브리핑'}).click();
  await page.getByRole('button', {name: '개정·정보 수정'}).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('열람 범위').selectOption('admin');
  await expect(dialog.getByText('권한 변경 영향', {exact: true})).toBeVisible();
  await expect(dialog.getByText(/일반 사용자.*3.*저장 답변/)).toBeVisible();
});
