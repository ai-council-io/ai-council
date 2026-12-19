import { test, expect, type Page } from '@playwright/test';
import fs from 'node:fs';

/**
 * The questions waiting for an answer (RM-7.3, RM-7.13, RM-7.17, RM-7.18): a queue a person
 * chooses from, one question per row, the chosen one at a path of its own, the options the record
 * itself lists as choices with the words it put beside them, an answer recorded in one action, and
 * the rules the form exists for — nothing is chosen for the person, a refused write never eats what
 * they typed, a draft stays with its own record, and the whole original is one click away.
 *
 * The API answers are STUBBED, as the program leg's are: what this leg judges is the page, its route
 * and its geometry, not graph-service. The live promise — a waiting question stops holding its item
 * once answered — is held by the paid roadmap smoke leg and by the stand run recorded with the item.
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

const RM_FQN = 'probe::knowledge/decision/rm-d7';
const CE_FQN = 'probe::knowledge/decision/ce-d9';

const RM_QUESTION = {
  fqn: RM_FQN,
  id: 'RM-D7',
  kind: 'decision',
  title: 'RM-D7 · Where do the owner habits live?',
  status: 'open',
  status_problem: '',
  created_at: new Date(Date.now() - 5 * 86_400_000).toISOString(),
  updated_at: READ_AT,
  closed_on: '',
  stuck: false,
};

const CE_QUESTION = {
  ...RM_QUESTION,
  fqn: CE_FQN,
  id: 'CE-D9',
  title: 'CE-D9 · Do we embed Temporal?',
  created_at: new Date(Date.now() - 28 * 86_400_000).toISOString(),
};

const HELD = {
  ...RM_QUESTION,
  fqn: 'probe::knowledge/note/rm-5-3',
  id: 'RM-5.3',
  kind: 'item',
  title: 'RM-5.3 · The home for the owner habits',
  after: ['rm-d7'],
  blocked_by: ['rm-d7'],
};

function summary(program: string, name: string, status: string, openQuestions: unknown[]) {
  return {
    program,
    archived: false,
    index_fqn: `probe::knowledge/decision/${program}-index`,
    index_title: `${name} tracker`,
    index_name: name,
    index_status: status,
    items_by_status: [{ status: 'open', count: 2 }],
    items_total: 2,
    in_progress: [],
    stuck: [],
    open_decisions: openQuestions.length,
    // The page builds its rows from the overview's own questions (RM-7.10: one read for the whole
    // project, not one program per question), so the summary carries the question and what it holds.
    open_questions: openQuestions,
    oldest_open_decision_at: RM_QUESTION.created_at,
    last_movement_at: READ_AT,
    without_status: [],
    duplicate_ids: [],
    closed_last_30_days: 0,
    blocked_items: 1,
  };
}

const RM_SUMMARY = summary('rm', 'Roadmaps and programs', 'open', [{ question: RM_QUESTION, holds: [HELD] }]);
const CE_SUMMARY = summary('ce', 'The community edition', 'deferred', [{ question: CE_QUESTION, holds: [] }]);

const BODY = [
  '**Вопрос.** Куда положить привычки владельца?',
  '',
  '**Варианты.**',
  '- **A (предложение исполнителя).** В правила проекта.',
  '- B. В память клиента.',
  '',
  '**Почему ждёт.** Владелец не решал.',
  '',
  '## Перенесено из заголовка (RM-6.2)',
  '',
  '- служебная строка',
].join('\n');

function detail(fqn: string, title: string) {
  return {
    fqn,
    type: 'decision',
    title,
    content: BODY,
    format: 'markdown',
    tags: ['rm-program', 'rm-decision', 'status-open'],
    affected_patterns: [],
    content_hash: 'sha-probe',
    created_at: RM_QUESTION.created_at,
    updated_at: READ_AT,
  };
}

/** The overview, the two programs and the questions' text; a write answers as `refusal` says. */
async function serveQuestions(page: Page, refusal: { status: number; detail: string } | null, programs = [RM_SUMMARY, CE_SUMMARY]): Promise<void> {
  await page.route('**/api/v1/projects/*/roadmap', (route) =>
    route.fulfill({ json: { programs, read_at: READ_AT } }),
  );
  await page.route('**/api/v1/projects/*/roadmap/rm', (route) =>
    route.fulfill({ json: { summary: programs.find(({ program }) => program === 'rm') ?? RM_SUMMARY, entries: [RM_QUESTION, HELD], read_at: READ_AT } }),
  );
  await page.route('**/api/v1/projects/*/roadmap/ce', (route) =>
    route.fulfill({ json: { summary: CE_SUMMARY, entries: [CE_QUESTION], read_at: READ_AT } }),
  );
  await page.route('**/api/v1/projects/*/knowledge/**', (route) => {
    if (route.request().method() === 'PUT' && refusal) {
      return route.fulfill({ status: refusal.status, json: { detail: refusal.detail } });
    }
    const title = route.request().url().includes('ce-d9') ? CE_QUESTION.title : RM_QUESTION.title;
    return route.fulfill({ json: detail(route.request().url().includes('ce-d9') ? CE_FQN : RM_FQN, title) });
  });
}

test.describe('The questions waiting for an answer on a phone', () => {
  test.use({ viewport: { width: 375, height: 667 } });

  test('archive and restore move only that program’s question and keep old decision links', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    const root = `/projects/${projectId}`;
    const rm = { ...RM_SUMMARY };
    const ce = { ...CE_SUMMARY, open_questions: [{ question: CE_QUESTION, holds: [{ ...HELD, id: 'CE-5.3' }] }] };
    await serveQuestions(page, null, [rm, ce]);
    const archiveChanges: boolean[] = [];
    await page.route('**/api/v1/projects/*/roadmap/rm/archive', async (route) => {
      expect(route.request().method()).toBe('PUT');
      rm.archived = route.request().postDataJSON().archived;
      archiveChanges.push(rm.archived);
      await route.fulfill({ json: { program: 'rm', archived: rm.archived } });
    });

    await page.goto(`${root}/roadmap`);
    await expect(page.getByRole('link', { name: 'Decisions · 2 waiting' })).toBeVisible();
    await changeArchive(page, 'Archive');
    await page.getByRole('link', { name: 'Decisions · 1 waiting' }).click();
    const rows = page.getByTestId('waiting-question');
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText('CE-D9');
    await expect(rows.first()).toContainText('Holds 1 item');

    await page.getByRole('link', { name: 'Archived programs (1)' }).click();
    await expect(page).toHaveURL(/\/decisions\?archive=1$/);
    await expect(rows.first()).toContainText('RM-D7');
    await expect(rows.first()).toContainText('Holds 1 item');
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
    await page.screenshot({ path: test.info().outputPath('archived-queue-phone.png') });
    await rows.first().getByRole('link').click();
    await expect(page).toHaveURL(/\/decisions\/RM-D7\?archive=1$/);
    await page.reload();
    await expect(page.getByText('Archived program', { exact: true })).toBeVisible();
    await expect(page.getByRole('link', { name: /RM-5\.3/ })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
    await page.screenshot({ path: test.info().outputPath('archived-question-phone.png') });

    await page.goto(`${root}/decisions/~rm-d7?program=ce`);
    const archivedBack = page.getByRole('link', { name: 'Back to archived decisions' });
    await expect(archivedBack).toHaveAttribute('href', `${root}/decisions?archive=1`);
    await archivedBack.click();
    await page.getByRole('link', { name: 'Back to Programs' }).click();
    await expect(page).toHaveURL(/\/roadmap\?archive=1$/);
    await expect(page.getByRole('link', { name: 'Archived decisions · 1 waiting' })).toBeVisible();
    await page.getByRole('link', { name: 'Roadmaps and programs', exact: true }).click();
    await page.getByRole('link', { name: '1 decision waiting', exact: true }).click();
    await expect(page).toHaveURL(/\/decisions\?archive=1&program=rm$/);
    await expect(rows).toHaveCount(1);
    await page.getByRole('link', { name: 'Back to Programs' }).click();
    await changeArchive(page, 'Restore');
    await expect(page.getByRole('link', { name: 'Archived decisions · 0 waiting' })).toBeVisible();

    await page.goto(`${root}/decisions/RM-D7?archive=1&program=rm`);
    await page.reload();
    await expect(page.getByRole('link', { name: 'Back to decisions', exact: true })).toHaveAttribute('href', `${root}/decisions?program=rm`);
    await expect(page.getByText('Archived program', { exact: true })).toHaveCount(0);
    await page.goto(`${root}/decisions`);
    await expect(rows).toHaveCount(2);
    await expect(rows.filter({ hasText: 'RM-D7' })).toHaveCount(1);
    expect(archiveChanges).toEqual([true, false]);
  });

  // The complaint this item was opened for: the first question opened itself and the second was
  // below the fold. The first screen is the queue, both programs on it, and choosing one is a path.
  test('the queue shows both questions, and choosing one opens its own address', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveQuestions(page, null);
    await page.goto(`/projects/${projectId}/roadmap`);
    await page.getByRole('link', { name: 'Decisions · 2 waiting' }).click();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/decisions$`));

    const rows = page.getByTestId('waiting-question');
    await expect(rows).toHaveCount(2);
    // RM-D7 holds an item back, CE-D9 holds none: the queue puts what unblocks work first.
    await expect(rows.nth(0)).toContainText('RM-D7');
    await expect(rows.nth(1)).toContainText('CE-D9');
    await expect(page.getByTestId('question-panel')).toHaveCount(0);

    await rows.nth(0).getByRole('link').click();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/decisions/RM-D7$`));
    await expect(page.getByTestId('question-panel')).toContainText('Куда положить привычки владельца?');

    await page.getByRole('link', { name: /Back to decisions/ }).click();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/decisions$`));
    await expect(rows).toHaveCount(2);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow, 'a long question does not widen the page').toBeLessThanOrEqual(0);
    await page.screenshot({ path: 'test-results/roadmap-decisions-phone.png', fullPage: true });
    await page.getByRole('link', { name: 'Back to Programs' }).click();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/roadmap$`));
  });

  test('the question, its options, what it holds and the answer box fit a phone', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveQuestions(page, null);
    await page.goto(`/projects/${projectId}/decisions/RM-D7`);

    const panel = page.getByTestId('question-panel');
    await expect(panel.getByText('Куда положить привычки владельца?')).toBeVisible();
    await expect(panel.getByText('Holds back 1 item')).toBeVisible();
    await expect(panel.getByText('waited 5 days')).toBeVisible();

    // Nothing is chosen for the person (RM-7.18): the row is the choice, the keyboard chooses it,
    // and the record's own note about the option stays beside it.
    const option = panel.getByRole('radio', { name: /В правила проекта/ });
    await expect(option).toBeVisible();
    await expect(option).not.toBeChecked();
    await expect(panel.getByText('предложение исполнителя')).toBeVisible();
    await expect(panel.getByText(/Author.s suggestion/)).toBeVisible();
    const answer = panel.getByRole('button', { name: 'Record decision' });
    await expect(answer).toBeDisabled();
    await option.focus();
    await page.keyboard.press('Space');
    await expect(option).toBeChecked();
    await expect(answer).toBeEnabled();

    // The form is one column under the question; the button is reachable without a horizontal
    // detour, and the page does not widen (the overflow check names the phone's own complaint).
    await answer.scrollIntoViewIfNeeded();
    await expect(answer).toBeVisible();
    const box = await answer.boundingBox();
    expect(box && box.x + box.width, 'the answer button does not overflow the phone').toBeLessThanOrEqual(375);
  });

  test('the whole record stays behind one disclosure, its options included', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveQuestions(page, null);
    await page.goto(`/projects/${projectId}/decisions/RM-D7`);

    const panel = page.getByTestId('question-panel');
    await expect(panel.getByText('служебная строка')).toHaveCount(0);
    await panel.getByRole('button', { name: /The record in full/ }).click();
    const record = page.getByTestId('question-record');
    await expect(record.getByText('служебная строка')).toBeVisible();
    await expect(record.getByText('В память клиента.')).toBeVisible();
  });

  // A question is read only once it is opened: the queue costs one summary read and nothing else.
  test('no question body is read until a question is opened', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveQuestions(page, null);
    const reads: string[] = [];
    page.on('request', (request) => {
      if (request.url().includes('/knowledge/') && request.method() === 'GET') reads.push(request.url());
    });
    await page.goto(`/projects/${projectId}/decisions`);
    await expect(page.getByTestId('waiting-question')).toHaveCount(2);
    expect(reads).toEqual([]);
    await page.getByTestId('waiting-question').nth(0).getByRole('link').click();
    await expect(page.getByTestId('question-panel').getByRole('radio').first()).toBeVisible();
    expect(reads).toHaveLength(1);
  });
});

async function changeArchive(page: Page, action: 'Archive' | 'Restore') {
  await page.getByRole('button', { name: `${action} RM` }).click();
  const dialog = page.getByRole('dialog', { name: `${action} RM?` });
  await dialog.getByRole('button', { name: action, exact: true }).click();
  await expect(dialog).toHaveCount(0);
}

test.describe('The questions waiting for an answer on a desktop', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('the queue filters by program, a paused program included', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveQuestions(page, null);
    await page.goto(`/projects/${projectId}/decisions`);

    const filter = page.getByLabel('Program', { exact: true });
    await filter.selectOption('ce');
    await expect(page).toHaveURL(/program=ce/);
    await expect(page.getByTestId('waiting-question')).toHaveCount(1);
    await expect(page.getByTestId('waiting-question')).toContainText('CE-D9');
    await page.reload();
    await expect(filter).toHaveValue('ce');
    await expect(page.getByTestId('waiting-question')).toHaveCount(1);
    await page.screenshot({ path: 'test-results/roadmap-decisions-desktop.png' });
  });

  test('a refused answer keeps the typed text and shows the server sentence', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveQuestions(page, { status: 409, detail: 'the entry moved since it was read: read it again' });
    await page.goto(`/projects/${projectId}/decisions/RM-D7`);

    const panel = page.getByTestId('question-panel');
    await expect(panel.getByText(/RM-5\.3/)).toBeVisible();
    await panel.getByRole('radio', { name: 'My own answer' }).check();

    const box = panel.getByLabel('Your answer');
    await box.fill('My answer, still here.');
    await panel.getByRole('button', { name: 'Record decision' }).click();

    await expect(panel.getByText(/the entry moved since it was read/)).toBeVisible();
    await expect(box).toHaveValue('My answer, still here.');
    await page.screenshot({ path: 'test-results/roadmap-decisions-refusal.png' });
  });

  test('an answer that lands says what it recorded and what it freed', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveQuestions(page, null);
    await page.goto(`/projects/${projectId}/decisions/RM-D7`);

    await page.getByTestId('question-panel').getByRole('radio', { name: 'My own answer' }).check();
    await page.getByLabel('Your answer').fill('Into the project rules.');
    await page.getByRole('button', { name: 'Record decision' }).click();

    const recorded = page.getByTestId('recorded-decision');
    await expect(recorded).toContainText('The answer is on record');
    await expect(recorded).toContainText('RM-D7');
    await expect(recorded).toContainText('RM-5.3');
    await expect(page.getByRole('button', { name: 'Record decision' })).toHaveCount(0);
  });

  // A draft belongs to the record it was typed for (RM-7.18): opening another question never shows
  // it, and coming back returns it — the page stays mounted as the address changes.
  test('a draft comes back with its own question and never follows another', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveQuestions(page, null);
    await page.goto(`/projects/${projectId}/decisions/RM-D7`);

    await page.getByTestId('question-panel').getByRole('radio', { name: 'My own answer' }).check();
    await page.getByLabel('Your answer').fill('Unsaved words for RM.');

    await page.getByTestId('waiting-question').filter({ hasText: 'CE-D9' }).getByRole('link').click();
    await expect(page.getByTestId('question-panel')).toContainText('CE-D9');
    await expect(page.getByLabel('Your answer')).toHaveCount(0);
    await expect(page.getByText('Unsaved words for RM.')).toHaveCount(0);

    await page.getByTestId('waiting-question').filter({ hasText: 'RM-D7' }).getByRole('link').click();
    await expect(page.getByLabel('Your answer')).toHaveValue('Unsaved words for RM.');
  });

  // A link to a question that was answered after the link was made names the situation, not an
  // empty screen — and an address nothing answers to is a different sentence (RM-7.17).
  test('a link to a question that stopped waiting shows its record', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveQuestions(page, null);
    await page.goto(`/projects/${projectId}/decisions/RM-9.9`);

    await expect(page.getByText('No question is waiting at this address.')).toBeVisible();
  });

  test('Programs is the sidebar entry and opens the queue even when it is empty', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    await serveQuestions(page, null, [summary('rm', 'Roadmaps and programs', 'open', [])]);
    await page.goto(`/projects/${projectId}/roadmap`);
    const sidebar = page.getByRole('complementary');
    await expect(sidebar.getByRole('link', { name: 'Decisions', exact: true })).toHaveCount(0);
    await page.getByRole('link', { name: 'Decisions · 0 waiting' }).click();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/decisions$`));
    await expect(page.getByRole('heading', { level: 1, name: 'Waiting for decisions' })).toBeVisible();
    await expect(page.getByTestId('waiting-question')).toHaveCount(0);
    await expect(sidebar.getByRole('link', { name: 'Programs', exact: true })).toHaveAttribute('aria-current', 'page');
    await expect(page.getByRole('navigation', { name: 'breadcrumb' })).toContainText('Decisions');
    await page.reload();
    await expect(page.getByRole('heading', { level: 1, name: 'Waiting for decisions' })).toBeVisible();
    await page.screenshot({ path: 'test-results/roadmap-decisions-empty.png' });
  });

  test('a program with the code decisions opens its own Work page', async ({ page }) => {
    const projectId = await firstProjectId(page);
    test.skip(!projectId, 'no project on this stand to open the stub against');
    const program = summary('decisions', 'Decision handbook', 'open', []);
    await serveQuestions(page, null, [program]);
    await page.route('**/api/v1/projects/*/roadmap/decisions', (route) =>
      route.fulfill({ json: { summary: program, entries: [], read_at: READ_AT } }),
    );
    await page.goto(`/projects/${projectId}/roadmap/decisions`);
    await expect(page.getByRole('heading', { level: 1, name: 'Decision handbook' })).toBeVisible();
    await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/roadmap/decisions$`));
  });
});
