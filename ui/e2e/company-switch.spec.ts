import { test, expect } from '@playwright/test';

// Browser verification for the company-scope guard: a project of the company we
// just left must not stay open. Signs in as the smoke admin, opens a project of
// the ACTIVE company, switches to another one through the header, and expects the
// project selection. Puts the stand back the way it found it.

const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1';
const ADMIN_EMAIL = process.env.SMOKE_ADMIN_EMAIL || 'admin@ai-council.local';
const ADMIN_PASSWORD = process.env.SMOKE_ADMIN_PASSWORD || 'admin';

// An instrument, not a gate: it moves the smoke admin's active company and puts it
// back on the way out, so it must not run beside specs that read that account's
// projects in parallel. Opt in: COMPANY_SWITCH_STAND=1.
test.skip(
  process.env.COMPANY_SWITCH_STAND !== '1',
  "moves the smoke admin's active company — opt in with COMPANY_SWITCH_STAND=1",
);

test('a project of the company we switch away from does not stay open', async ({
  page,
  request,
}) => {
  const login = await request.post(`${API_BASE}/auth/login`, {
    data: { email: ADMIN_EMAIL, password: ADMIN_PASSWORD },
  });
  expect(login.ok()).toBeTruthy();
  const token: string = (await login.json()).access_token;

  await page.goto('/');
  await page.evaluate((t) => localStorage.setItem('ai-council-token', t), token);

  const headers = { Authorization: `Bearer ${token}` };
  const companies = await (await request.get(`${API_BASE}/companies`, { headers })).json();
  const projects = await (await request.get(`${API_BASE}/projects`, { headers })).json();

  const active = companies.companies.find(
    (c: { id: string }) => c.id === companies.active_company_id,
  );
  const target = companies.companies.find(
    (c: { id: string }) => c.id !== companies.active_company_id,
  );
  const project = projects.projects[0];

  // A stand that cannot show the case must say so rather than pass.
  expect(companies.companies.length, 'the admin belongs to at least two companies').toBeGreaterThan(1);
  expect(project, 'the active company holds a project').toBeTruthy();
  expect(project.company_id, "the listing is scoped to the active company").toBe(active.id);
  console.log(`active=${active.name} target=${target.name} project=${project.name}`);

  await page.goto(`/projects/${project.id}/knowledge`);
  await expect(page.getByRole('navigation', { name: 'breadcrumb' })).toContainText(project.name);
  await page.screenshot({ path: 'test-results/company-switch-1-project.png' });

  // The header's switcher, not the one an empty dashboard repeats inline.
  const header = page.locator('header');
  await header.getByRole('button', { name: active.name }).click();
  await page.getByRole('menuitem', { name: target.name }).click();

  await page.waitForURL((url) => url.pathname === '/', { timeout: 20000 });
  await expect(page.getByRole('heading', { level: 1 })).toContainText('Dashboard');
  await page.screenshot({ path: 'test-results/company-switch-2-selection.png' });

  // Put the stand back: the next session signs in as the same admin.
  await header.getByRole('button', { name: target.name }).click();
  await page.getByRole('menuitem', { name: active.name }).click();
  await expect(header.getByRole('button', { name: active.name })).toBeVisible({ timeout: 20000 });
  await page.screenshot({ path: 'test-results/company-switch-3-restored.png' });
});
