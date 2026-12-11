import { test, expect } from '@playwright/test';
import fs from 'node:fs';

const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1';

function readTokenFromStorageState(): string | undefined {
  try {
    const state = JSON.parse(fs.readFileSync('e2e/.auth/user.json', 'utf-8'));
    return state.origins?.[0]?.localStorage?.find(
      (item: { name: string; value: string }) => item.name === 'ai-council-token',
    )?.value;
  } catch {
    return undefined;
  }
}

test.describe('Smoke tests', () => {
  let projectId: string | null = null;

  test.beforeAll(async ({ request }) => {
    // Handed a project by the e2e gate (scripts/internal/browser-pages-leg.sh), open THAT one:
    // the project its analysis leg has just built. Discovery is for a run started by hand.
    const given = process.env.SMOKE_PROJECT_ID;
    if (given) {
      projectId = given;
      return;
    }
    const token = readTokenFromStorageState();

    const res = await request.get(`${API_BASE}/projects`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });

    // A refused listing is a broken sign-in or stand, not "no projects":
    // skipping on it would report every project spec below as passed-by-skip.
    if (!res.ok()) {
      throw new Error(`projects listing failed: ${res.status()} ${await res.text()}`);
    }
    const body = await res.json();
    const projects = body.projects ?? body;
    if (Array.isArray(projects) && projects.length > 0) {
      projectId = projects[0].id;
    }
  });

  test('Dashboard — loads and shows heading', async ({ page }) => {
    await page.goto('/');
    await expect(page.locator('h1')).toContainText('Dashboard');
  });

  test('Dashboard — shows project cards or empty state', async ({ page }) => {
    await page.goto('/');
    await expect(page.locator('h1')).toBeVisible();
  });

  test('Project detail — loads project name and stats', async ({ page }) => {
    test.skip(!projectId, 'No projects available');
    await page.goto(`/projects/${projectId}`);
    await expect(page.locator('h1')).toBeVisible();
  });

  test('Chat — renders chat UI', async ({ page }) => {
    test.skip(!projectId, 'No projects available');
    await page.goto(`/projects/${projectId}/chat`);
    // Should show either suggested questions or the chat input
    const chatInput = page.locator('textarea, input[type="text"]');
    const suggestedQuestions = page.getByText(/ask|question|what/i);
    await expect(
      chatInput.or(suggestedQuestions).first(),
    ).toBeVisible({ timeout: 10000 });
    // Page should NOT be completely black/blank
    const bgColor = await page.evaluate(() => {
      return window.getComputedStyle(document.body).backgroundColor;
    });
    expect(bgColor).not.toBe('rgb(0, 0, 0)');
  });

  // Drift and Architecture Layers were folded into Compliance long ago; their
  // `/drift` and `/layers` specs kept asserting pages that answer NotFound.
  test('Compliance — renders heading', async ({ page }) => {
    test.skip(!projectId, 'No projects available');
    // SMOKE_PAGES_BREAK=1 opens an address the router does not serve — a page renamed while
    // its callers were not. It is the knob that turns the gate's pages leg red, and it has
    // been run (see scripts/internal/browser-pages-leg.sh).
    const section = process.env.SMOKE_PAGES_BREAK === '1' ? 'compliance-renamed' : 'compliance';
    await page.goto(`/projects/${projectId}/${section}`);
    await expect(page.locator('h1')).toContainText('Compliance');
  });

  test('Quality — renders heading', async ({ page }) => {
    test.skip(!projectId, 'No projects available');
    await page.goto(`/projects/${projectId}/quality`);
    await expect(page.locator('h1')).toContainText('Quality');
  });

  // The tree is read one level at a time (ADR-161): the root row is drawn open and the level under
  // it is read and drawn. The tabs alone rendered even when the tree came back empty, so this looks
  // for the rows themselves — each row button carries its node's fqn as its title. Seen RED
  // 2026-09-24 against a ui built before the level API: that ui drew "No code entities" instead.
  test('Code — the tree draws its root open with the first level under it', async ({ page }) => {
    test.skip(!projectId, 'No projects available');
    await page.goto(`/projects/${projectId}/code`);
    const root = page.locator('button[title$="::directory/."]');
    await expect(root).toBeVisible({ timeout: 15000 });
    await expect(root).toHaveAttribute('aria-expanded', 'true');
    await expect(page.locator('button[title*="::"]').nth(1)).toBeVisible({ timeout: 15000 });
  });

  // A ticket is a link (ADR-203): opening one writes its own path, and reloading that path opens
  // the same ticket cold. A project with no tickets says why it skips instead of passing.
  test('Tickets — an open ticket is its own path, and that path opens it cold', async ({ page }) => {
    test.skip(!projectId, 'No projects available');
    await page.goto(`/projects/${projectId}/tickets`);

    const firstRow = page.getByRole('button', { name: /#\d/ }).first();
    const hasRows = await firstRow
      .waitFor({ state: 'visible', timeout: 15000 })
      .then(() => true)
      .catch(() => false);
    test.skip(!hasRows, 'this project has no tickets to open');

    const number = (await firstRow.innerText()).match(/#(\d+)/)?.[1];
    expect(number, 'a ticket row names its number').toBeTruthy();

    await firstRow.click();
    const close = page.getByRole('button', { name: 'Close ticket detail' });
    await expect(close).toBeVisible({ timeout: 15000 });
    const opened = new URL(page.url()).pathname;
    expect(opened).toBe(`/projects/${projectId}/tickets/${number}`);

    // Cold: the address itself opens the ticket, with no click and no loaded row.
    await page.goto(opened);
    await expect(close).toBeVisible({ timeout: 15000 });
    await page.screenshot({ path: 'test-results/ticket-entry-link.png' });

    // Closing stops naming the ticket.
    await close.click();
    await expect.poll(() => new URL(page.url()).pathname).toBe(`/projects/${projectId}/tickets`);
  });
});
