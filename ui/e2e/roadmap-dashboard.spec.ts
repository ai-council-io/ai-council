import { test, expect, type Page } from '@playwright/test';
import fs from 'node:fs';

/**
 * A program's dashboard (RM-7.4): the burn-up, the weeks, the time in progress, the questions and the
 * defects — on a desktop and on a phone. The knowledge base of a stand holds no program of this shape on
 * demand, so the API answers are STUBBED: the page, its route and its geometry are what this leg judges,
 * not graph-service.
 *
 * What it does not do: judge the rules behind the numbers — the vitest suites hold those — or judge that
 * graph-service dates a closing line (the paid roadmap leg holds the read).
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

function item(id: string, overrides: Record<string, unknown> = {}) {
  return {
    fqn: `probe::knowledge/note/${id.toLowerCase().replace('.', '-')}`,
    id,
    kind: 'item',
    title: `${id} · An item of the program`,
    status: 'open',
    status_problem: '',
    stage: 'RM-1',
    after: [],
    blocked_by: [],
    created_at: '2026-12-01T00:00:00Z',
    updated_at: READ_AT,
    closed_on: '',
    stuck: false,
    tags: ['rm-program', 'rm-item', 'adr-236'],
    ...overrides,
  };
}

const SUMMARY = {
  program: 'rm',
  index_fqn: 'probe::knowledge/decision/rm-index',
  index_title: 'Roadmaps and programs',
  index_status: 'open',
  items_by_status: [
    { status: 'done', count: 3 },
    { status: 'open', count: 1 },
  ],
  items_total: 4,
  in_progress: [],
  stuck: [],
  open_decisions: 1,
  oldest_open_decision_at: '2026-12-05T00:00:00Z',
  last_movement_at: READ_AT,
  without_status: [],
  duplicate_ids: [],
  closed_last_30_days: 3,
  blocked_items: 1,
};

const PROGRAM = {
  summary: SUMMARY,
  entries: [
    { ...item('RM-1', { kind: 'stage', stage: 'RM-1', title: 'RM-1 · First stage' }) },
    item('RM-1.1', {
      status: 'done',
      closed_on: '2026-12-07',
      taken_by: 's-1',
      taken_at: '2026-12-06T00:00:00Z',
      tags: ['rm-program', 'rm-item', 'defect-5ff834aa'],
    }),
    item('RM-1.2', {
      status: 'done',
      closed_on: '2026-12-09',
      taken_by: 's-2',
      taken_at: '2026-12-08T00:00:00Z',
    }),
    item('RM-1.3', { status: 'done', closed_on: '2026-12-15' }),
    item('RM-1.4', { after: ['rm-1-1'], blocked_by: ['rm-1-1'] }),
    {
      ...item('RM-D1', { kind: 'decision', stage: '', title: 'RM-D1 · Which way?' }),
      status: 'open',
      created_at: '2026-12-05T00:00:00Z',
      tags: ['rm-program', 'rm-decision', 'status-open'],
    },
  ],
  read_at: READ_AT,
};

const REGISTER = {
  counts: { total: 1, by_status: { open: 0, 'in-progress': 0, fixed: 1, wontfix: 0, duplicate: 0, none: 0, several: 0 }, open_by_severity: {} },
  rows: [
    {
      fqn: 'probe::knowledge/note/5ff834aac37a4d83a1736649b80e096e',
      title: 'Two edits under one hash',
      tags: ['defect', 'defect-status-fixed', 'defect-severity-major', 'defect-component-graph-service'],
      created_at: '2026-12-08T10:00:00Z',
      updated_at: READ_AT,
    },
  ],
};

async function serveProgram(page: Page, program: unknown = PROGRAM): Promise<void> {
  await page.route('**/api/v1/projects/*/roadmap/rm', (route) => route.fulfill({ json: program }));
  await page.route('**/api/v1/projects/*/defects**', (route) => route.fulfill({ json: REGISTER }));
}

test.describe('A program dashboard on a desktop', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('draws the history it can prove, and says where that history starts', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm/dashboard`);

    await expect(page.getByTestId('dashboard-facts')).toContainText('3 of 4');
    const stage = page.getByTestId('stage-progress-row').first();
    await expect(stage).toContainText('3 / 4');
    await expect(stage).toContainText('3 done · 1 to do');
    await stage.locator('summary').click();
    await expect(stage.getByTestId('stage-item').last()).toBeVisible();
    await expect(page.getByTestId('burn-up-chart')).toContainText('volume today');
    await expect(page.getByTestId('burn-up-chart')).toContainText('7 Dec');
    await expect(page.getByTestId('history-boundary')).toContainText('7 Dec');
    const table = page.getByTestId('history-table');
    await expect(table).toBeVisible();
    await expect(table).toContainText('7–13 Dec');
    await expect(table).toContainText('14–20 Dec');
    await expect(page.getByText('The defects behind the bars')).toBeVisible();
    await page.screenshot({ path: 'test-results/roadmap-dashboard-desktop.png', fullPage: true });
  });

  test('with one week shows a value and its interval, with no lonely chart point', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    const oneWeek = {
      ...PROGRAM,
      entries: PROGRAM.entries.map((each) =>
        'closed_on' in each && each.closed_on ? { ...each, closed_on: '2026-12-09' } : each,
      ),
    };
    await serveProgram(page, oneWeek);
    await page.goto(`/projects/${projectId}/roadmap/rm/dashboard`);

    await expect(page.getByTestId('single-week')).toContainText('3 closed');
    await expect(page.getByTestId('single-week')).toContainText('7–13 Dec');
    await expect(page.getByTestId('burn-up-chart')).toHaveCount(0);
    await expect(page.getByText('Closed each week')).toHaveCount(0);
    await page.screenshot({ path: 'test-results/roadmap-dashboard-one-week.png', fullPage: true });
  });

  test('with no closing dates leads with the stage snapshot and one compact history note', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    const undated = {
      ...PROGRAM,
      entries: PROGRAM.entries.map((each) => ('closed_on' in each ? { ...each, closed_on: '' } : each)),
    };
    await serveProgram(page, undated);
    await page.goto(`/projects/${projectId}/roadmap/rm/dashboard`);

    await expect(page.getByTestId('stage-progress')).toBeVisible();
    await expect(page.getByTestId('stage-progress-row').first()).toContainText('3 / 4');
    await expect(page.getByTestId('no-history')).toContainText('No closing dates are recorded for 3 completed items.');
    await expect(page.getByTestId('burn-up-chart')).toHaveCount(0);
    await expect(page.getByText('Closed each week')).toHaveCount(0);
    await page.screenshot({ path: 'test-results/roadmap-dashboard-undated.png', fullPage: true });
  });

  test('the switch writes the dashboard address and the work comes back', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm`);
    await expect(page.getByTestId('program-work')).toBeVisible();

    await page.getByRole('navigation', { name: 'Program views' }).getByRole('link', { name: 'Progress', exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/roadmap/rm/dashboard$`));
    await expect(page.getByTestId('burn-up-chart')).toBeVisible();

    await page.getByRole('navigation', { name: 'Program views' }).getByRole('link', { name: 'Work', exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/roadmap/rm$`));
    await expect(page.getByTestId('program-work')).toBeVisible();
  });
});

test.describe('A program dashboard on a phone', () => {
  test.use({ viewport: { width: 375, height: 667 } });

  // The charts are drawn in the pixels the box has, so nothing may push the page sideways at 375.
  test('the numbers and the charts fit the phone', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveProgram(page);
    await page.goto(`/projects/${projectId}/roadmap/rm/dashboard`);

    await expect(page.getByTestId('stage-progress')).toBeVisible();
    await expect(page.getByTestId('burn-up-chart')).toBeVisible();
    await expect(page.getByTestId('history-table')).toBeVisible();
    await expect(page.getByTestId('history-table')).toContainText('7–13 Dec');
    await expect(page.getByTestId('dashboard-facts')).toBeVisible();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, 'no horizontal overflow at 375 px').toBeLessThanOrEqual(1);
    await page.evaluate(() => document.documentElement.classList.add('dark'));
    await page.waitForTimeout(200);
    await page.screenshot({ path: 'test-results/roadmap-dashboard-phone-dark.png', fullPage: true });
  });
});
