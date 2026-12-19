import { test, expect, type Page } from '@playwright/test';
import fs from 'node:fs';

/**
 * The register of programs (RM-7.19): finding a program, opening the one thing that needs a person,
 * and coming back to the same search. The API answers are STUBBED — the page, its routes and its
 * geometry are what this leg judges, not graph-service.
 *
 * What it does not do: judge the words of a program (the vitest suites hold those) or judge that the
 * API answers at all (the paid build's roadmap smoke leg holds that).
 */

const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1';
const READ_AT = '2026-12-12T12:00:00Z';

function token(): string | undefined {
  try {
    const state = JSON.parse(fs.readFileSync('e2e/.auth/user.json', 'utf-8'));
    return state.origins?.[0]?.localStorage?.find(
      (item: { name: string; value: string }) => item.name === 'ai-council-token',
    )?.value;
  } catch {
    return undefined;
  }
}

async function firstProjectId(page: Page): Promise<string | null> {
  const given = process.env.SMOKE_PROJECT_ID;
  if (given) return given;
  const bearer = token();
  if (!bearer) return null;
  const res = await page.request.get(`${API_BASE}/projects`, { headers: { authorization: `Bearer ${bearer}` } });
  if (!res.ok()) return null;
  const body = (await res.json()) as { projects?: { id: string }[] };
  return body.projects?.[0]?.id ?? null;
}

function record(id: string, kind: string, overrides: Record<string, unknown> = {}) {
  return {
    fqn: `probe::knowledge/${kind}/${id || 'index'}`,
    id,
    kind,
    title: id ? `${id} · A record` : 'An index',
    status: '',
    status_problem: '',
    created_at: '',
    updated_at: READ_AT,
    closed_on: '',
    taken_by: '',
    taken_at: '',
    stuck: false,
    ...overrides,
  };
}

const QUESTION = {
  question: record('CE-D9', 'decision', {
    fqn: 'probe::knowledge/decision/ce-d9',
    title: 'CE-D9 · Куда положить привычки владельца?',
    status: 'open',
    created_at: '2026-11-12T12:00:00Z',
  }),
  holds: [record('CE-1.6', 'item', { status: 'open' })],
};

const QUESTIONS = {
  question: {
    fqn: 'probe::knowledge/decision/oc-d1',
    id: 'OC-D1',
    kind: 'decision',
    title: 'OC-D1 · A question of the open part',
    status: 'open',
    created_at: '2026-11-20T12:00:00Z',
  },
  holds: [],
};

function summary(overrides: Record<string, unknown>) {
  return {
    program: 'rm',
    index_fqn: `probe::knowledge/decision/${overrides.program ?? 'rm'}-index`,
    index_title: 'Трекер программы — индекс',
    index_name: 'роадмапы и программы',
    index_status: 'open',
    items_by_status: [
      { status: 'done', count: 5 },
      { status: 'open', count: 2 },
    ],
    items_total: 7,
    in_progress: [],
    stuck: [],
    open_decisions: 0,
    oldest_open_decision_at: '',
    last_movement_at: READ_AT,
    without_status: [],
    duplicate_ids: [],
    closed_last_30_days: 6,
    blocked_items: 0,
    open_questions: [],
    ...overrides,
  };
}

const UNREADABLE = Array.from({ length: 11 }, (_, index) =>
  record(`OC-${index}`, 'item', { title: `OC-${index} · A record without a status`, status_problem: 'several' }),
);

const PROGRAMS = [
  summary({
    program: 'oc',
    index_name: 'открытая часть Council',
    items_by_status: [
      { status: 'done', count: 73 },
      { status: 'open', count: 3 },
    ],
    items_total: 76,
    open_decisions: 1,
    open_questions: [QUESTIONS],
    without_status: UNREADABLE,
    duplicate_ids: [{ id: 'OC-6.4', fqns: ['probe::knowledge/note/oc-6-4-a', 'probe::knowledge/note/oc-6-4-b'] }],
    blocked_items: 2,
  }),
  summary({ program: 'rm', index_name: 'роадмапы и программы', open_decisions: 0 }),
  summary({
    program: 'ce',
    index_name: 'комьюнити-версия Council',
    index_status: 'deferred',
    items_by_status: [{ status: 'done', count: 0 }],
    items_total: 14,
    open_decisions: 1,
    open_questions: [QUESTION],
  }),
  summary({
    program: 'br',
    index_name: 'branch-knowledge',
    items_by_status: [{ status: 'done', count: 21 }],
    items_total: 22,
    without_status: [
      record('BR-0.2', 'item', { title: 'BR-0.2 · The lost status', status_problem: 'none' }),
      record('', 'index', { fqn: 'probe::knowledge/decision/br-index', title: 'BR — index', status_problem: 'none' }),
    ],
  }),
];

const DETAIL = {
  fqn: 'probe::knowledge/decision/ce-d9',
  type: 'decision',
  title: 'CE-D9 · Куда положить привычки владельца?',
  content: '## Вопрос\n\nКуда положить привычки владельца?\n\n## Варианты\n\n**A. В правила проекта.**\n**B. В команды.**\n',
  format: 'markdown',
  tags: ['ce-program', 'ce-decision', 'status-open'],
  affected_patterns: [],
  created_at: '',
  updated_at: READ_AT,
};

async function serveRegister(page: Page, programs = PROGRAMS): Promise<void> {
  await page.route('**/api/v1/projects/*/roadmap', (route) =>
    route.fulfill({ json: { programs, read_at: READ_AT } }),
  );
  await page.route('**/api/v1/projects/*/knowledge/**', (route) => route.fulfill({ json: DETAIL }));
}

async function openRegister(page: Page, projectId: string): Promise<void> {
  await page.goto(`/projects/${projectId}/roadmap`);
  await expect(page.getByRole('heading', { level: 1, name: 'Programs' })).toBeVisible();
}

test.describe('The register of programs on a desktop', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('opens the one waiting question of a program in a single step', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveRegister(page);
    await openRegister(page, projectId!);

    await expect(page.getByTestId('programs-count')).toContainText('4 programs');
    const ce = page.getByTestId('program-row').filter({ hasText: 'комьюнити-версия Council' });
    await ce.getByRole('link', { name: /waiting for an answer/ }).click();

    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/decisions/CE-D9$`));
    await expect(page.getByTestId('question-panel')).toBeVisible();
    await expect(page.getByTestId('question-panel')).toContainText('Куда положить привычки владельца?');
    await page.screenshot({ path: 'test-results/roadmap-register-question.png' });

    await page.evaluate(() => document.documentElement.classList.add('dark'));
    await page.waitForTimeout(200);
    await page.screenshot({ path: 'test-results/roadmap-register-question-dark.png' });
  });

  test('finds a program by its name and comes back with the same search', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveRegister(page);
    await openRegister(page, projectId!);

    await page.getByLabel('Search by code or name').fill('открытая');
    await expect(page.getByTestId('program-row')).toHaveCount(1);
    await expect(page.getByTestId('programs-count')).toContainText('1 of 4 programs');
    await page.screenshot({ path: 'test-results/roadmap-register-search.png' });

    await page.getByRole('link', { name: 'открытая часть Council' }).click();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/roadmap/oc`));
    await page.getByLabel('Back to Programs').click();
    await expect(page).toHaveURL(/\/roadmap\?search=/);
    await expect(page.getByTestId('program-row')).toHaveCount(1);
    await expect(page.getByLabel('Search by code or name')).toHaveValue('открытая');
  });

  test('narrows to what needs a person and lists the records behind a broken status', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveRegister(page);
    await openRegister(page, projectId!);

    await page.getByRole('button', { name: /Needs attention/ }).click();
    await expect(page.getByTestId('program-row')).toHaveCount(3);
    await expect(page.getByTestId('program-row').filter({ hasText: 'роадмапы и программы' })).toHaveCount(0);

    const oc = page.getByTestId('program-row').filter({ hasText: 'открытая часть Council' });
    await oc.getByTestId('record-problems').locator('summary').click();
    await expect(oc.getByTestId('quality-record')).toHaveCount(11);
    await expect(oc.getByRole('link', { name: /OC-6\.4/ })).toHaveCount(2);
    await page.screenshot({ path: 'test-results/roadmap-register-attention.png' });
  });
});

test.describe('The register of programs on a phone', () => {
  test.use({ viewport: { width: 375, height: 667 } });

  test('keeps archive search across reload and return from an archived program', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    const archived = summary({
      index_name: 'Roadmap history', archived: true, items_total: 1, items_by_status: [{ status: 'open', count: 1 }],
    });
    const item = record('RM-1', 'item', { status: 'open', title: 'RM-1 · Read archived work' });
    await serveRegister(page, [PROGRAMS[0], archived]);
    await page.route('**/api/v1/projects/*/roadmap/rm', (route) =>
      route.fulfill({ json: { summary: archived, entries: [item], read_at: READ_AT } }),
    );
    await openRegister(page, projectId!);

    await expect(page.getByTestId('program-row')).toHaveCount(1);
    await expect(page.getByTestId('program-row')).toContainText('открытая часть Council');
    await page.getByRole('button', { name: 'Archive 1' }).click();
    await page.getByLabel('Search by code or name').fill('history');
    await page.reload();
    await expect(page.getByRole('button', { name: 'Archive 1' })).toHaveAttribute('aria-pressed', 'true');
    await expect(page.getByLabel('Search by code or name')).toHaveValue('history');
    await expect(page.getByTestId('program-row')).toHaveCount(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
    await page.screenshot({ path: test.info().outputPath('archive.png') });

    await page.getByRole('link', { name: 'Roadmap history' }).click();
    await expect(page.getByText('Archived', { exact: true })).toBeVisible();
    await expect(page.getByText('Read archived work', { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
    await page.screenshot({ path: test.info().outputPath('archived-program.png') });
    await page.getByTestId('roadmap-row').filter({ hasText: 'Read archived work' }).click();
    await expect(page).toHaveURL(/\/roadmap\/rm\/RM-1\?search=history&archive=1$/);
    await page.reload();
    await expect(page.getByTestId('roadmap-item-panel').getByRole('heading', { name: 'Read archived work' })).toBeVisible();
    await page.getByRole('button', { name: 'Back to work' }).click();
    await page.getByRole('link', { name: 'Back to Programs' }).click();
    await expect(page).toHaveURL(/\/roadmap\?search=history&archive=1$/);
    await expect(page.getByRole('link', { name: 'Roadmap history' })).toBeVisible();
  });

  test('keeps its two groups and does not scroll sideways', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveRegister(page);
    await openRegister(page, projectId!);

    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow, 'the page does not scroll sideways').toBeLessThanOrEqual(1);
    // The four-column header is the desktop's; on a phone the rows carry their own words, and the
    // header would only eat the first screen (measured 2026-12-14: it stood 120 px above the list).
    await expect(page.getByTestId('register-columns')).toBeHidden();
    const oc = page.getByTestId('program-row').filter({ hasText: 'открытая часть Council' });
    const name = await oc.getByRole('link', { name: 'открытая часть Council' }).boundingBox();
    const progress = await oc.getByText('73 of 76 done').boundingBox();
    expect(name && progress, 'the row draws its name and its progress').toBeTruthy();
    expect(progress!.y, 'the progress is the second group, under the name').toBeGreaterThan(name!.y);
    await page.screenshot({ path: 'test-results/roadmap-register-phone.png' });

    await page.evaluate(() => document.documentElement.classList.add('dark'));
    await page.waitForTimeout(200);
    await page.screenshot({ path: 'test-results/roadmap-register-phone-dark.png' });
  });
});

for (const width of [375, 1440]) {
  test(`archive and restore the last program by keyboard at ${width}px`, async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await page.setViewportSize({ width, height: width === 375 ? 667 : 900 });
    const name = 'Shared release plan for ' + 'CustomerSupportAndPlatformEngineering'.repeat(3);
    const row = { ...summary({ index_name: name }), archived: false };
    const writes: boolean[] = [];
    await serveRegister(page, [row]);
    await page.route('**/api/v1/projects/*/roadmap/*/archive', async route => {
      const request = route.request();
      expect(request.method()).toBe('PUT');
      expect(new URL(request.url()).pathname).toBe(`/api/v1/projects/${projectId}/roadmap/rm/archive`);
      row.archived = request.postDataJSON().archived;
      writes.push(row.archived);
      await route.fulfill({ json: { program: row.program, archived: row.archived } });
    });
    await openRegister(page, projectId!);
    const archive = page.getByRole('button', { name: 'Archive RM' });
    await archive.press('Enter');
    await expect(page.getByRole('dialog')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(archive).toBeFocused();
    expect(writes).toEqual([]);

    for (const action of ['Archive', 'Restore']) {
      const trigger = page.getByRole('button', { name: action + ' RM' });
      await expect(trigger).toBeVisible();
      await page.screenshot({ path: test.info().outputPath(action + '-row.png') });
      await trigger.press('Enter');
      const dialog = page.getByRole('dialog', { name: action + ' RM?' });
      await expect(dialog.getByText(name)).toBeVisible();
      const confirm = dialog.getByRole('button', { name: action });
      await expect(confirm).toBeFocused();
      await expect(confirm).toBeInViewport();
      await page.screenshot({ path: test.info().outputPath(action + '.png'), animations: 'disabled' });
      expect(await dialog.evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.keyboard.press('Enter');
      await expect(page.getByText(action === 'Archive' ? 'No active programs' : 'No archived programs')).toBeVisible();
      await page.reload();
      await page.getByRole('button', { name: action === 'Archive' ? 'Archive 1' : 'Active 1' }).click();
    }
    await expect(archive).toBeVisible();
    expect(writes).toEqual([true, false]);
  });
}
