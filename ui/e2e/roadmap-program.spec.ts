import { test, expect, type Page } from '@playwright/test';
import fs from 'node:fs';

/**
 * A program's screen (RM-7.2, RM-7.15): the work left, stage by stage, and one entry open beside it, on a desktop and on
 * a phone. The knowledge base of a stand holds no program of this shape on demand, so the API answers
 * are STUBBED — the page, its route and its geometry are what this leg judges, not graph-service.
 *
 * What it does not do: judge the words of a program — the vitest suites hold those — or judge that the
 * API answers at all (the paid build's roadmap smoke leg holds that).
 *
 * The phone claim the master-detail rule asks for — the collection is reachable at 375 px and the entry
 * opens with a named way back — is the first test below.
 */

const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1';
const READ_AT = '2026-12-10T12:00:00Z';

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

const ENTRY = {
  fqn: 'probe::knowledge/note/rm-7-2',
  id: 'RM-7.2',
  kind: 'item',
  title: 'RM-7.2 · The program screen',
  status: 'open',
  status_problem: '',
  stage: 'RM-7',
  after: ['rm-7-1'],
  blocked_by: ['rm-7-1'],
  requirements: ['R-KR-45'],
  created_at: '',
  updated_at: READ_AT,
  closed_on: '',
  stuck: false,
};

const PROGRAM = {
  summary: {
    program: 'rm',
    index_fqn: 'probe::knowledge/decision/rm-index',
    index_title: 'Roadmaps and programs',
    index_status: 'open',
    items_by_status: [
      { status: 'done', count: 1 },
      { status: 'open', count: 1 },
    ],
    items_total: 2,
    in_progress: [],
    stuck: [],
    open_decisions: 0,
    oldest_open_decision_at: '',
    last_movement_at: READ_AT,
    without_status: [],
    duplicate_ids: [],
    closed_last_30_days: 0,
    blocked_items: 1,
  },
  entries: [
    { ...ENTRY, fqn: 'probe::knowledge/note/rm-7', id: 'RM-7', kind: 'stage', title: 'RM-7 · Screens', stage: 'RM-7' },
    {
      ...ENTRY,
      fqn: 'probe::knowledge/note/rm-7-1',
      id: 'RM-7.1',
      title: 'RM-7.1 · Overview',
      status: 'done',
      after: [],
      blocked_by: [],
      closed_on: '2026-12-10',
    },
    ENTRY,
    { ...ENTRY, fqn: 'probe::knowledge/note/rm-7-3', id: 'RM-7.3', title: 'RM-7.3 · The graph', after: ['rm-7-2'], blocked_by: ['rm-7-2'] },
    // RM-7.16: two records a race gave one ID (ADR-236, decision 2) — each opens at the key of its own record.
    { ...ENTRY, fqn: 'probe::knowledge/note/rm-7-4-a', id: 'RM-7.4', title: 'RM-7.4 · Duplicate, first', after: [], blocked_by: [] },
    { ...ENTRY, fqn: 'probe::knowledge/note/rm-7-4-b', id: 'RM-7.4', title: 'RM-7.4 · Duplicate, second', after: [], blocked_by: [] },
  ],
  read_at: READ_AT,
};

const DETAIL = {
  fqn: ENTRY.fqn,
  type: 'note',
  title: ENTRY.title,
  content:
    '## Что сделать\n\nДоска.\n\n## Готово когда\n\nВитрина открывается по адресу.\n\nЗакрытие: 2026-12-10 + files none + the leg read it back',
  format: 'markdown',
  tags: ['rm-program', 'rm-item', 'adr-236', 'defect-5ff834aa'],
  affected_patterns: ['ee/ui/src/roadmap'],
  created_at: '',
  updated_at: READ_AT,
};

async function serveProgram(page: Page): Promise<void> {
  await page.route('**/api/v1/projects/*/roadmap/rm', (route) => route.fulfill({ json: PROGRAM }));
  await page.route('**/api/v1/projects/*/roadmap', (route) =>
    route.fulfill({ json: { programs: [PROGRAM.summary], read_at: READ_AT } }),
  );
  await page.route('**/api/v1/projects/*/knowledge/**', (route) => route.fulfill({ json: DETAIL }));
}

test.describe('A program on a phone', () => {
  test.use({ viewport: { width: 375, height: 667 } });

  test('the work is reachable, an entry opens, and the way back is named', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm`);
    await expect(page.getByTestId('program-work')).toBeVisible();
    await page.screenshot({ path: 'test-results/roadmap-phone-work.png' });
    const card = page.getByTestId('roadmap-row').filter({ hasText: 'The program screen' });
    const back = page.getByLabel('Back to work');
    await expect(back).toHaveCount(0);

    await card.click();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/roadmap/rm/RM-7\\.2$`));
    await expect(page.getByTestId('roadmap-item-panel')).toBeVisible();
    await expect(back).toBeVisible();
    await page.screenshot({ path: 'test-results/roadmap-phone-panel.png' });
    const box = await back.boundingBox();
    expect(box && box.y, 'the way back is above the fold at 375×667').toBeLessThan(667 * 0.5);

    await back.click();
    // RM-7.16: the return names the row it came from, so the list marks it and gives it the keyboard.
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/roadmap/rm\\?focus=RM-7\\.2$`));
    await expect(page.getByTestId('program-work')).toBeVisible();
  });
});

test.describe('A program’s graph on a desktop', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  // RM-7.5: the graph is the third screen of the same route. What this leg judges is that the drawing
  // comes out in a real browser at all — a canvas is the one thing jsdom cannot show — and that the run
  // holding the program's end is written beside it as words, in both themes.
  test('the drawing comes out, and the run that holds the end is named in words', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm/graph`);

    const chain = page.getByTestId('program-chain');
    await expect(chain.getByRole('button', { name: 'RM-7.2' })).toBeVisible();
    await expect(chain.getByRole('button', { name: 'RM-7.3' })).toBeVisible();
    const box = page.getByTestId('program-graph');
    await expect(box.locator('canvas').first()).toBeVisible();
    // The drawing is a canvas, so the same facts are written beside it — behind one disclosure, which
    // is how the neighbouring pages offer a long list.
    await page.getByTestId('dependency-list').getByText('The dependencies in words').click();
    await expect(page.getByText('RM-7.3 waits for RM-7.2')).toBeVisible();
    await page.screenshot({ path: 'test-results/roadmap-graph-desktop.png' });

    await page.evaluate(() => document.documentElement.classList.add('dark'));
    await page.waitForTimeout(200);
    await page.screenshot({ path: 'test-results/roadmap-graph-desktop-dark.png' });
  });

  // The address family has to keep working: one segment deeper than the work list, never a second route.
  test('the graph is a view of the same route and says which one it is', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm`);
    const nav = page.getByRole('navigation', { name: 'Program views' });
    await nav.getByRole('link', { name: 'Map' }).click();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/roadmap/rm/graph$`));
    await expect(nav.getByRole('link', { name: 'Map' })).toHaveAttribute('aria-current', 'page');
    await expect(page.getByTestId('program-work')).toHaveCount(0);
  });
});

test.describe('A program’s graph on a phone', () => {
  test.use({ viewport: { width: 375, height: 667 } });

  test('the chain and the drawing fit the screen, with no sideways scroll', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm/graph`);
    await expect(page.getByTestId('program-chain')).toBeVisible();
    const box = page.getByTestId('program-graph');
    await expect(box.locator('canvas').first()).toBeVisible();
    const overflow = await box.evaluate((element) => element.scrollWidth - element.clientWidth);
    expect(overflow, 'the drawing box does not scroll sideways').toBeLessThanOrEqual(0);
    const page_ = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(page_, 'the page does not scroll sideways').toBeLessThanOrEqual(1);
    await page.screenshot({ path: 'test-results/roadmap-graph-phone.png' });
  });
});

test.describe('A program on a desktop', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('a cold address opens the entry beside the work list', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm/RM-7.2`);
    await expect(page.getByTestId('program-work')).toBeVisible();
    const panel = page.getByTestId('roadmap-item-panel');
    await expect(panel).toBeVisible();
    await expect(panel.getByText('Ready when')).toBeVisible();
    await expect(panel.getByText('Витрина открывается по адресу.', { exact: true })).toBeVisible();
    await expect(panel.getByText('R-KR-45')).toBeVisible();
    await page.screenshot({ path: 'test-results/roadmap-desktop-open.png' });
    await expect(page.getByLabel('Back to work')).toBeHidden();
  });

  // RM-7.8: the two headers carry nothing the neighbouring project pages do not. A Refresh button
  // appears on no other page of the product, and "read at HH:MM" says neither how old the data is nor
  // what to do about it — a reader cannot act on it.
  test('neither header carries a Refresh button or a line about when it was read', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);

    await page.goto(`/projects/${projectId}/roadmap`);
    await expect(page.getByRole('heading', { level: 1, name: 'Programs' })).toBeVisible();
    await expect(page.getByRole('button', { name: /refresh/i })).toHaveCount(0);
    await expect(page.getByText(/read at/i)).toHaveCount(0);
    await page.screenshot({ path: 'test-results/roadmap-overview-header.png' });

    await page.goto(`/projects/${projectId}/roadmap/rm`);
    await expect(page.getByTestId('program-work')).toBeVisible();
    await expect(page.getByRole('button', { name: /refresh/i })).toHaveCount(0);
    await expect(page.getByText(/read at/i)).toHaveCount(0);
    await page.evaluate(() => document.documentElement.classList.add('dark'));
    // Let the theme's custom properties repaint before the shot: taken at once, one card still had
    // the light background of the previous paint.
    await page.waitForTimeout(200);
    await page.screenshot({ path: 'test-results/roadmap-program-header-dark.png' });
  });

  // RM-7.16: the panel leads with the task — the entry's own "What to do" and "Ready when" — and the
  // service link to the record never takes their place. The whole title wraps instead of being clamped.
  test('the entry leads with the task, the criterion, and its closing note', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm/RM-7.2`);
    const panel = page.getByTestId('roadmap-item-panel');
    await expect(panel.getByRole('heading', { name: 'What to do' })).toBeVisible();
    await expect(panel.getByText('Доска.', { exact: true })).toBeVisible();
    await expect(panel.getByRole('heading', { name: 'Ready when' })).toBeVisible();
    await expect(panel.getByText('Витрина открывается по адресу.', { exact: true })).toBeVisible();
    const heading = panel.getByRole('heading', { level: 2 });
    await expect(heading).toHaveText('The program screen');
    await expect(heading).not.toHaveAttribute('title');
    const order = await panel.evaluate((element) => {
      const text = element.textContent ?? '';
      return [text.indexOf('Доска.'), text.indexOf('Open in Knowledge')];
    });
    expect(order[0], 'the task is printed before the link into Knowledge').toBeLessThan(order[1]);
    await page.screenshot({ path: 'test-results/roadmap-entry-task-first.png' });

    await page.goto(`/projects/${projectId}/roadmap/rm/RM-7.1`);
    await expect(panel.getByText('Closed on 2026-12-10')).toBeVisible();
    await expect(panel.getByText(/Закрытие: 2026-12-10/).first()).toBeVisible();
    await page.screenshot({ path: 'test-results/roadmap-entry-closed.png' });
  });

  // RM-7.16: two records sharing one ID are each addressed by the key of their own record; an old address
  // asks which one is meant, and the chosen record survives a reload.
  test('two records that share an ID each open at their own address, and a reload keeps the one chosen', async ({
    page,
  }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm/RM-7.4`);
    await expect(page.getByText(/share the ID/)).toBeVisible();
    await page.getByRole('link', { name: 'Duplicate, second' }).click();
    await expect(page).toHaveURL(/\/roadmap\/rm\/~rm-7-4-b$/);
    const panel = page.getByTestId('roadmap-item-panel');
    await expect(panel.getByRole('heading', { level: 2 })).toHaveText('Duplicate, second');
    await page.reload();
    await expect(panel.getByRole('heading', { level: 2 })).toHaveText('Duplicate, second');
    await page.screenshot({ path: 'test-results/roadmap-entry-duplicate-key.png' });
    await page.goBack();
    await expect(page.getByText(/share the ID/)).toBeVisible();
  });

  // RM-7.16: an entry opened from the map comes back to the map, with the entry it came from named.
  test('an entry opened from the map returns to the map', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm/graph`);
    await page.getByTestId('program-chain').getByRole('button', { name: 'RM-7.2' }).click();
    await expect(page).toHaveURL(/\/roadmap\/rm\/RM-7\.2\?from=graph$/);
    await expect(page.getByTestId('roadmap-item-panel')).toBeVisible();
    await page.getByLabel('Close the entry').click();
    await expect(page).toHaveURL(/\/roadmap\/rm\/graph\?focus=RM-7\.2$/);
    await expect(page.getByTestId('program-chain').getByRole('button', { name: 'RM-7.2' })).toHaveAttribute(
      'aria-current',
      'true',
    );
  });
});
