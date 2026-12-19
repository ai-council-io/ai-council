import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import { firstProjectId, firstTaskId, serveLongTasks, LONG_NAME } from './lib/workspace-tasks';
import { serveMostRead, MOST_READ_TITLES } from './lib/most-read';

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

test.describe('Mobile tests', () => {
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

  test('Dashboard — sidebar does not permanently obscure content', async ({ page }) => {
    await page.goto('/');
    await expect(page.locator('h1')).toContainText('Dashboard');

    const heading = page.locator('h1');
    await expect(heading).toBeVisible();

    // Heading should be at least partially within the viewport (not fully hidden behind sidebar)
    const box = await heading.boundingBox();
    expect(box).not.toBeNull();
    if (box) {
      // The left edge of the heading should be within the viewport width
      expect(box.x).toBeLessThan(375);
    }
  });

  // Drift was folded into Compliance; its `/drift` spec kept asserting a page
  // that answers NotFound.
  test('Compliance — heading is visible and not clipped', async ({ page }) => {
    test.skip(!projectId, 'No projects available');
    await page.goto(`/projects/${projectId}/compliance`);

    const heading = page.locator('h1');
    await expect(heading).toContainText('Compliance');
    await expect(heading).toBeVisible();

    const box = await heading.boundingBox();
    expect(box).not.toBeNull();
    if (box) {
      expect(box.x).toBeLessThan(375);
    }
  });

  test('Graph — level switcher is accessible on mobile', async ({ page }) => {
    test.skip(!projectId, 'No projects available');
    await page.goto(`/projects/${projectId}/graph`);

    const switcher = page.getByRole('button', { name: /^package$/i });
    await expect(switcher).toBeVisible({ timeout: 10000 });

    // Switcher should be at least partially reachable
    const box = await switcher.boundingBox();
    expect(box).not.toBeNull();
    if (box) {
      expect(box.x).toBeLessThan(375);
    }
  });

  // The workspace was a fixed three-column grid — a 256 px task list and a 36 px rail on every
  // width — so on a phone the task itself was left about 95 px and its text broke letter by
  // letter (measured 2026-10-21 at 390 px). On a phone the hub IS the list, and a task takes the
  // whole width.
  test('Workspace — the hub gives its task list the width of the phone', async ({ page, request }) => {
    const projectId = await firstProjectId(request);
    test.skip(!projectId, 'the smoke admin sees no project — there is nothing to attach a task to');
    await serveLongTasks(page, projectId!);

    await page.goto('/workspace');
    const main = page.locator('main').first();
    // `:visible` — the desktop task list is in the DOM on a phone too, hidden; its row comes first.
    const row = main.locator('a[href^="/workspace/tasks/"]:visible').filter({ hasText: LONG_NAME }).first();
    await expect(row).toBeVisible();

    // Width alone is not the measure: before the fix the row WAS wider than 300 px, drawn from
    // x≈260 and clipped by the column it sat in, so most of it was off the phone's screen
    // (seen green on that build, 2026-10-21). It has to lie on the screen, wide.
    const box = await row.boundingBox();
    expect(box).not.toBeNull();
    expect(box!.x, 'a task row on the hub starts on the screen').toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width, 'a task row on the hub ends on the screen').toBeLessThanOrEqual(375);
    expect(box!.width, 'a task row on the hub').toBeGreaterThan(300);

    // The action that starts a task is on the phone's screen, not in a list it cannot see.
    const newTask = page.getByRole('link', { name: /new task/i }).first();
    await expect(newTask).toBeVisible();
    const action = await newTask.boundingBox();
    expect(action!.x + action!.width).toBeLessThanOrEqual(375);

    const sideways = await main.evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(sideways, 'the page scrolls sideways').toBe(0);
  });

  test('Workspace — a task takes the whole width of the phone', async ({ page, request }) => {
    const taskId = await firstTaskId(request);
    test.skip(!taskId, 'the smoke admin owns no task — the task page has nothing to open');

    await page.goto(`/workspace/tasks/${taskId}`);
    const taskPage = page.getByTestId('task-detail-page');
    await expect(page.getByTestId('task-h1')).toBeVisible({ timeout: 15000 });

    const box = await taskPage.boundingBox();
    expect(box).not.toBeNull();
    expect(box!.width, 'the task page').toBeGreaterThan(340);

    const title = await page.getByTestId('task-h1').boundingBox();
    expect(title!.x).toBeGreaterThanOrEqual(0);
    expect(title!.x + title!.width).toBeLessThanOrEqual(375);

    // The mode tabs may scroll inside their own strip; they must not widen the page.
    const main = page.locator('main').first();
    const sideways = await main.evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(sideways, 'the page scrolls sideways').toBe(0);
  });

  // Each work mode is its own layout, so each is measured. Files & commit was three dragged
  // panes split 32/68 — on a phone the tree got ~120 px and the diff ~250 px — and now stacks.
  // The composer's placeholder once wrapped to a second line inside its one-row field, which
  // gave an empty field its own scrollbar (seen 2026-10-21 at 390 px, before the shorter text).
  test('Workspace — every mode of a task fits the phone', async ({ page, request }) => {
    const taskId = await firstTaskId(request);
    test.skip(!taskId, 'the smoke admin owns no task — the task page has nothing to open');

    await page.goto(`/workspace/tasks/${taskId}`);
    await expect(page.getByTestId('task-h1')).toBeVisible({ timeout: 15000 });
    const main = page.locator('main').first();

    for (const mode of ['chat', 'files', 'devserver', 'quality']) {
      await page.getByTestId(`work-mode-tab-${mode}`).click();
      const sideways = await main.evaluate((el) => el.scrollWidth - el.clientWidth);
      expect(sideways, `the page scrolls sideways in the ${mode} mode`).toBe(0);
    }

    await page.getByTestId('work-mode-tab-files').click();
    await expect(page.getByTestId('files-mode-stacked'), 'Files & commit stacks on a phone').toBeVisible();
    const commit = await page.getByTestId('commit-bottom-bar-commit').boundingBox();
    expect(commit, 'the Commit button is laid out').not.toBeNull();
    expect(commit!.x + commit!.width, 'the Commit button ends on the screen').toBeLessThanOrEqual(375);

    await page.getByTestId('work-mode-tab-chat').click();
    const field = page.getByTestId('chat-input-textarea');
    await expect(field).toBeVisible();
    if ((await field.inputValue()) === '') {
      const inner = await field.evaluate((el) => el.scrollHeight - el.clientHeight);
      expect(inner, 'an empty message field scrolls inside itself').toBeLessThanOrEqual(1);
    }
  });

  // On an iPhone with a Dynamic Island the top ~59 px belong to the system, and Safari can draw the
  // page under them. The header stood at 0–56 px, so its controls sat under the island where a tap
  // goes to iOS (owner's report 2026-10-21: "nothing at the top can be tapped"). Chromium can
  // emulate the inset; that iOS sets it is up to the device, which no browser here reproduces.
  test('Header — every control sits below the phone’s status bar', async ({ page, context }) => {
    const cdp = await context.newCDPSession(page);
    await cdp.send('Emulation.setSafeAreaInsetsOverride', { insets: { top: 59, bottom: 34, left: 0, right: 0 } });
    await page.goto('/');
    await expect(page.locator('header')).toBeVisible();
    const inset = await page.evaluate(() => {
      const probe = document.createElement('div');
      probe.style.cssText = 'position:fixed;top:0;height:env(safe-area-inset-top)';
      document.body.append(probe);
      const height = probe.getBoundingClientRect().height;
      probe.remove();
      return height;
    });
    expect(inset, 'the emulated inset reached CSS — without it this test measures nothing').toBe(59);

    const controls = await page.locator('header button:visible').all();
    expect(controls.length, 'header controls found').toBeGreaterThanOrEqual(3);
    for (const control of controls) {
      const box = await control.boundingBox();
      expect(box!.y, `${await control.getAttribute('aria-label')} starts below the status bar`).toBeGreaterThanOrEqual(59);
    }

    await page.getByRole('button', { name: 'Open navigation menu' }).click();
    const close = await page.getByRole('button', { name: 'Close navigation menu' }).boundingBox();
    expect(close!.y, 'the menu’s close button starts below the status bar').toBeGreaterThanOrEqual(59);
    await page.getByRole('button', { name: 'Close navigation menu' }).click();

    const bottom = await page.locator('main').evaluate((el) => parseFloat(getComputedStyle(el).paddingBottom));
    expect(bottom, 'the end of a page clears the home indicator').toBeGreaterThanOrEqual(34);
  });

  // The MCP Live tab bar was one row of four tabs, wider than a phone. The page's scroll
  // container (`<main>`) then scrolled sideways, and opening a tab near the right edge slid the
  // whole page left under the reader. Measured 2026-10-01 at 390 px: `<main>` held 517 px, and
  // opening Configuration left it scrolled by 37 px. A wide table may still scroll inside its own
  // box; the page itself must not.
  test('MCP Live — the page never scrolls sideways, whichever tab is open', async ({ page }) => {
    await page.goto('/telemetry');
    await expect(page.getByRole('heading', { name: 'MCP Live' })).toBeVisible();

    for (const tab of ['Sessions', 'Effectiveness', 'Configuration', 'Tool Stats']) {
      await page.getByRole('button', { name: tab, exact: true }).click();
      const main = await page.locator('main').evaluate((el) => ({
        wider: el.scrollWidth - el.clientWidth,
        scrolled: el.scrollLeft,
      }));
      expect(main, `with ${tab} open`).toEqual({ wider: 0, scrolled: 0 });
    }
  });

  // Owner's report 2026-11-09: on a phone the AI Chat gave no way to pick a conversation out of
  // the history — the list sat behind `hidden md:flex`, and the phone only ever drew the new-chat
  // pane. The leg seeds the conversation it opens and removes it again: a stand without one would
  // make this pass while the phone still could not reach the list.
  test('AI Chat — the phone opens a conversation from the history', async ({ page, request }) => {
    test.skip(!projectId, 'No projects available');
    const token = readTokenFromStorageState();
    const headers = token ? { Authorization: `Bearer ${token}` } : {};

    const created = await request.post(`${API_BASE}/conversations`, {
      headers,
      data: { project_id: projectId, title: 'Phone history probe' },
    });
    expect(created.ok(), `seeding a conversation failed: ${created.status()}`).toBe(true);
    const conversationId = String((await created.json()).id);

    try {
      await page.goto(`/projects/${projectId}/chat`);
      await expect(page.getByTestId('chat-history-pane')).toBeVisible();

      await page.getByRole('link', { name: 'Phone history probe' }).click();
      await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/chat/${conversationId}$`));
      await expect(page.getByTestId('chat-thread-pane')).toBeVisible();
      // One pane at a time: the history steps aside so the conversation gets the whole width.
      await expect(page.getByTestId('chat-history-pane')).toBeHidden();

      await page.getByRole('button', { name: 'Back to chats' }).click();
      await expect(page).toHaveURL(new RegExp(`/projects/${projectId}/chat$`));
      await expect(page.getByTestId('chat-history-pane')).toBeVisible();
    } finally {
      await request.delete(`${API_BASE}/conversations/${conversationId}`, { headers });
    }
  });

  // KR-43: on a phone an open knowledge entry shared the screen with the page's filter header — its
  // body sat in a 40 px scroll window under ~500 px of controls, and the page itself did not scroll
  // (measured 2026-11-13 at 390×844: window 40 of 11 417 px). The leg seeds the entries it opens and
  // removes them: one with a body longer than the screen, and one whose title is as long as this
  // base's (450 characters, alone taller than a phone — a header pinned above the body would shrink
  // its window again).
  test('Knowledge — the phone opens an entry from the list and returns', async ({ page, request, context }) => {
    test.skip(!projectId, 'No projects available');
    await page.setViewportSize({ width: 375, height: 667 });
    const token = readTokenFromStorageState();
    const headers = token ? { Authorization: `Bearer ${token}` } : {};
    const stamp = Date.now();
    const title = `Phone entry probe ${stamp}`;
    const longTitle = `Phone entry probe ${stamp} with a long title — ${'as long as the ones this base carries; '.repeat(11)}`.trim();
    const paragraphs = Array.from(
      { length: 60 },
      (_, i) => `Probe paragraph ${i + 1}: written by the phone leg so the entry is longer than the screen.`,
    );
    const listPath = `/projects/${projectId}/knowledge`;
    const seeded: string[] = [];
    const seed = async (entryTitle: string): Promise<string> => {
      const created = await request.post(`${API_BASE}/projects/${projectId}/knowledge`, {
        headers,
        data: { type: 'note', title: entryTitle, format: 'markdown', content: paragraphs.join('\n\n') },
      });
      expect(created.ok(), `seeding an entry failed: ${created.status()}`).toBe(true);
      const fqn = String((await created.json()).fqn);
      seeded.push(fqn);
      const [, type, id] = /knowledge\/([^/]+)\/([^/]+)$/.exec(fqn) ?? [];
      expect(id, `the seeded address ${fqn} names a type and an id`).toBeTruthy();
      return `${listPath}/${type}/${id}`;
    };

    /** The body is read in a scroll window of the screen's size, not in a strip under the page's controls. */
    const expectBodyWindow = async (p: typeof page) => {
      const start = p.getByText(paragraphs[0]);
      await expect(start).toBeAttached();
      const reading = await start.evaluate((el) => {
        let box = el.parentElement;
        while (box && !/(auto|scroll)/.test(getComputedStyle(box).overflowY)) box = box.parentElement;
        return { height: box?.clientHeight ?? 0, viewport: window.innerHeight };
      });
      expect(reading.height, 'the scroll window the entry body is read in').toBeGreaterThanOrEqual(0.6 * reading.viewport);
      await expect(p.getByRole('button', { name: 'Back to entries' })).toBeVisible();
      return start;
    };
    const expectReadable = async (p: typeof page) => {
      const start = await expectBodyWindow(p);
      await expect(start, 'the start of the body is on the screen').toBeInViewport();
    };

    /** Back on the list: the entry has closed and its card is on the screen again. */
    const expectList = async (p: typeof page) => {
      await expect.poll(() => new URL(p.url()).pathname).toBe(listPath);
      await expect(p.getByTestId('knowledge-detail')).toHaveCount(0);
      await expect(p.getByText(title, { exact: true })).toBeVisible();
    };

    try {
      const entryPath = await seed(title);
      const longPath = await seed(longTitle);

      await page.goto(listPath);
      const entryButton = page.getByRole('button', { name: title, exact: true });
      await entryButton.press('Enter');
      await expect.poll(() => new URL(page.url()).pathname).toBe(entryPath);
      await expectReadable(page);
      await expect(page.getByRole('button', { name: 'Back to entries' })).toBeFocused();

      await page.getByRole('button', { name: 'Back to entries' }).click();
      await expectList(page);
      await expect(entryButton).toBeFocused();
      await expect(entryButton).toBeInViewport();

      // A link opened cold, in a tab with no history behind it: "back" must lead to the list
      // itself, not to wherever the browser came from.
      const cold = await context.newPage();
      await cold.goto(entryPath);
      await expectReadable(cold);
      await cold.getByRole('button', { name: 'Back to entries' }).click();
      await expectList(cold);

      // A title taller than the screen scrolls away in the same window; the body is reached by
      // scrolling that window, and the way back stays on the screen.
      await cold.goto(longPath);
      const start = await expectBodyWindow(cold);
      await start.scrollIntoViewIfNeeded();
      await expect(start, 'the body is reached by scrolling the window it is read in').toBeInViewport();
      await expect(cold.getByRole('button', { name: 'Back to entries' })).toBeInViewport();
      await cold.close();
    } finally {
      for (const fqn of seeded) {
        await request.delete(`${API_BASE}/projects/${projectId}/knowledge/${fqn}`, { headers });
      }
    }
  });

  // DF-8.2: the Defects page is a master–detail page — below lg an open defect takes the screen alone,
  // and its named control returns to the list with the view kept. The leg seeds the defect it opens
  // (the register's own tags, so graph-service accepts it) and removes it.
  test('Defects — the phone opens a defect from the list and returns', async ({ page, request, context }) => {
    test.skip(!projectId, 'No projects available');
    await page.setViewportSize({ width: 375, height: 667 });
    const token = readTokenFromStorageState();
    const headers = token ? { Authorization: `Bearer ${token}` } : {};
    const title = `Phone defect probe ${Date.now()}`;
    const symptom = 'Written by the phone leg so the panel has a text to show.';
    const view = '?severity=minor&sort=newest';
    const listPath = `/projects/${projectId}/defects`;
    const created = await request.post(`${API_BASE}/projects/${projectId}/knowledge`, {
      headers,
      data: {
        type: 'note',
        title,
        format: 'markdown',
        content: `## Symptom\n\n${symptom}\n`,
        tags: ['defect', 'defect-status-open', 'defect-severity-minor', 'defect-component-ui'],
      },
    });
    expect(created.ok(), `seeding a defect failed: ${created.status()} ${await created.text()}`).toBe(true);
    const fqn = String((await created.json()).fqn);
    const shortId = fqn.slice(fqn.lastIndexOf('/') + 1).slice(0, 8);
    const defectPath = `${listPath}/${shortId}`;

    const expectPanel = async (p: typeof page) => {
      await expect.poll(() => new URL(p.url()).pathname).toBe(defectPath);
      await expect(p.getByText(symptom), 'the text of the defect is on the screen').toBeInViewport();
      await expect(p.getByRole('heading', { level: 2, name: title })).toBeInViewport();
      await expect(p.getByRole('region', { name: 'Open' }), 'the list stands behind the open defect').toBeHidden();
      await expect(p.getByRole('button', { name: 'Back to defects' })).toBeInViewport();
    };
    const expectList = async (p: typeof page) => {
      await expect.poll(() => new URL(p.url()).pathname).toBe(listPath);
      expect(new URL(p.url()).search, 'the view the list was read in').toBe(view);
      await expect(p.getByTestId('defect-panel')).toHaveCount(0);
      await expect(p.getByRole('link', { name: title })).toBeVisible();
    };

    try {
      await page.goto(`${listPath}${view}`);
      await page.getByRole('link', { name: title }).click();
      await expectPanel(page);
      await page.getByRole('button', { name: 'Back to defects' }).click();
      await expectList(page);

      // A link opened cold, with no history behind it: the way back leads to the list itself.
      const cold = await context.newPage();
      await cold.setViewportSize({ width: 375, height: 667 });
      await cold.goto(`${defectPath}${view}`);
      await expectPanel(cold);
      await cold.getByRole('button', { name: 'Back to defects' }).click();
      await expectList(cold);
      await cold.close();
    } finally {
      await request.delete(`${API_BASE}/projects/${projectId}/knowledge/${fqn}`, { headers });
    }
  });

  // DF-8.3: the summary, the severity bar and the strip of components stood above the list, and on
  // 375×667 the list began at 585 px of 666 (2026-12-07). Below `sm` the facets fold behind "Filters";
  // the list starts in the upper half, and the search and its result share the screen. The leg seeds
  // the defect it searches for and removes it.
  test('Defects — the phone keeps the list on screen under its filters', async ({ page, request }) => {
    test.skip(!projectId, 'No projects available');
    await page.setViewportSize({ width: 375, height: 667 });
    const token = readTokenFromStorageState();
    const headers = token ? { Authorization: `Bearer ${token}` } : {};
    const word = `phonefilters${Date.now()}`;
    const title = `Phone filters defect ${word}`;
    const created = await request.post(`${API_BASE}/projects/${projectId}/knowledge`, {
      headers,
      data: {
        type: 'note',
        title,
        format: 'markdown',
        content: `## Symptom\n\nSeeded by the phone filters leg: ${word}.\n`,
        tags: ['defect', 'defect-status-open', 'defect-severity-minor', 'defect-component-ui'],
      },
    });
    expect(created.ok(), `seeding a defect failed: ${created.status()} ${await created.text()}`).toBe(true);
    const fqn = String((await created.json()).fqn);
    const list = page.getByRole('region', { name: 'Open', exact: true });
    const filters = page.getByRole('button', { name: /^Filters/ });
    const severities = page.getByRole('group', { name: 'Filter by severity' });

    try {
      await page.goto(`/projects/${projectId}/defects`);
      await expect(list.getByTestId('defect-card').first()).toBeVisible();
      const top = await list.evaluate((el) => ({ top: el.getBoundingClientRect().top, viewport: window.innerHeight }));
      expect(top.top, 'the list starts in the upper half of a fresh visit').toBeLessThanOrEqual(0.5 * top.viewport);
      await expect(filters).toHaveAttribute('aria-expanded', 'false');
      await expect(severities, 'the facets wait under the button').toBeHidden();

      await filters.click();
      await expect(filters).toHaveAttribute('aria-expanded', 'true');
      await expect(severities).toBeVisible();
      await expect(page.getByRole('group', { name: 'Where open defects are' })).toBeVisible();
      await filters.click();
      await expect(severities).toBeHidden();

      const search = page.getByRole('textbox', { name: 'Search defect titles' });
      await search.fill(word);
      await expect.poll(() => new URL(page.url()).searchParams.get('q')).toBe(word);
      await expect(search, 'the search box, without scrolling').toBeInViewport();
      await expect(list.getByRole('link', { name: title }), 'and its result, on the same screen').toBeInViewport();
    } finally {
      await request.delete(`${API_BASE}/projects/${projectId}/knowledge/${fqn}`, { headers });
    }
  });

  // KR-48: with no entry open, the list sat under a pinned filter header — on 375×667 its window
  // was 88 px of 611 (2026-11-13; 0–35 px on other days), the page did not scroll, and the search
  // box and its results never shared the screen. The `mobile` project runs at 375×812, where it
  // still fits, so the leg sets the low screen itself. It seeds the entries it reads — three that
  // share a word, one with a title as long as this base's (450 characters) — and removes them.
  test('Knowledge — the phone keeps the list on screen under its filters', async ({ page, request }) => {
    test.skip(!projectId, 'No projects available');
    await page.setViewportSize({ width: 375, height: 667 });
    const token = readTokenFromStorageState();
    const headers = token ? { Authorization: `Bearer ${token}` } : {};
    const word = `filterprobe${Date.now()}`;
    const titles = [1, 2, 3].map((i) => `Phone filters ${word} entry ${i}`);
    const longTitle = `Phone filters ${word} long — ${'a title as long as the ones this base carries; '.repeat(9)}`.trim();
    const listPath = `/projects/${projectId}/knowledge`;
    const seeded: string[] = [];

    const list = page.getByTestId('knowledge-list');
    const filters = page.getByRole('button', { name: /^Filters/ });
    const search = page.getByPlaceholder(/search titles or tags/i);
    // The page's own count — the branch notice above it names a count of entries too.
    const count = page.getByTestId('knowledge-entry-count');
    /** The list's own window is at least half the screen — not a strip under the controls. */
    const expectListOnScreen = async (when: string) => {
      const box = await list.evaluate((el) => ({ height: el.clientHeight, viewport: window.innerHeight }));
      expect(box.height, `the list window ${when}`).toBeGreaterThanOrEqual(0.5 * box.viewport);
    };

    try {
      for (const entryTitle of [...titles, longTitle]) {
        const created = await request.post(`${API_BASE}/projects/${projectId}/knowledge`, {
          headers,
          data: { type: 'note', title: entryTitle, format: 'markdown', content: `Seeded by the phone filters leg: ${word}.` },
        });
        expect(created.ok(), `seeding an entry failed: ${created.status()}`).toBe(true);
        seeded.push(String((await created.json()).fqn));
      }

      await page.goto(listPath);
      await expect(list.getByRole('heading', { level: 3 }).first()).toBeVisible();
      await expectListOnScreen('on a fresh visit');
      await expect(filters).toBeVisible();
      await expect(filters).toHaveAttribute('aria-expanded', 'false');
      await expect(page.getByText(/^\d+ note$/), 'the type filters wait under the button').toBeHidden();

      await search.fill(word);
      await expect(count).toHaveText(/^4 of \d+ entries$/);
      const firstResult = list.getByRole('heading', { level: 3 }).first();
      await expect(search, 'the search box, without scrolling').toBeInViewport();
      await expect(firstResult, 'and its first result, on the same screen').toBeInViewport();

      await filters.click();
      await expect(filters).toHaveAttribute('aria-expanded', 'true');
      const note = page.getByText(/^\d+ note$/);
      await expect(note).toBeVisible();
      await expect(count, 'the count stays on the screen while filters are open').toBeInViewport();
      await note.click();
      await filters.click();
      await expect(filters).toHaveAttribute('aria-expanded', 'false');
      await expect(filters, 'a folded filter still says it narrows the list').toContainText('1');
      await expectListOnScreen('after a filter was picked and folded away');

      await page.getByText(titles[0], { exact: true }).click();
      await expect.poll(() => new URL(page.url()).pathname).not.toBe(listPath);
      await page.getByRole('button', { name: 'Back to entries' }).click();
      await expect.poll(() => new URL(page.url()).pathname).toBe(listPath);
      await expect(search).toHaveValue(word);
      await expect(filters).toHaveAttribute('aria-expanded', 'false');
      await expect(filters).toContainText('1');

      // The open entry's title is set across the card, not in a column beside its buttons.
      await page.getByText(longTitle, { exact: true }).click();
      const title = page.getByTestId('knowledge-detail').getByRole('heading', { level: 2 });
      await expect(title).toHaveText(longTitle);
      const share = await title.evaluate((h2) => {
        const card = h2.closest('.rounded-xl') as HTMLElement;
        return h2.getBoundingClientRect().width / card.getBoundingClientRect().width;
      });
      expect(share, 'the title takes the width of the card').toBeGreaterThanOrEqual(0.85);
    } finally {
      for (const fqn of seeded) {
        await request.delete(`${API_BASE}/projects/${projectId}/knowledge/${fqn}`, { headers });
      }
    }
  });

  for (const width of [1024, 1280]) {
    test(`Knowledge — delayed Most-read leaves the open entry in place at ${width}px`, async ({ page, request }) => {
      test.skip(!projectId, 'No projects available');
      const headers = { Authorization: `Bearer ${readTokenFromStorageState()}` };
      const title = `Most-read layout probe ${Date.now()}`;
      const paragraphs = Array.from({ length: 60 }, (_, i) => `Reading position paragraph ${i + 1}.`);
      const endpoint = `${API_BASE}/projects/${projectId}/knowledge`;
      const created = await request.post(endpoint, {
        headers,
        data: { type: 'note', title, format: 'markdown', content: paragraphs.join('\n\n') },
      });
      expect(created.ok()).toBe(true);
      const { fqn } = await created.json();
      const entryPath = String(fqn).slice(String(fqn).lastIndexOf('knowledge/'));
      let release = () => {};
      const gate = new Promise<void>((resolve) => { release = resolve; });

      try {
        await serveMostRead(page, projectId!, gate);
        await page.setViewportSize({ width, height: 900 });
        const coverage = page.waitForResponse(`**/projects/${projectId}/requirements/coverage`);
        await page.goto(`/projects/${projectId}/${entryPath}`);
        await coverage;
        await page.evaluate(async () => {
          await document.fonts.ready;
          await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        });
        const detail = page.getByTestId('knowledge-detail');
        const paragraph = detail.getByText(paragraphs[24], { exact: true });
        await paragraph.evaluate((el) => el.scrollIntoView({ block: 'center' }));
        const reading = () => paragraph.evaluate((el) => {
          const box = el.closest('[data-testid="knowledge-detail"]')!.getBoundingClientRect();
          return { top: box.top, height: box.height, paragraph: el.getBoundingClientRect().top };
        });
        const before = await reading();
        const mostRead = page.getByRole('button', { name: /^Most-read knowledge/ });
        await expect(mostRead).toHaveCount(0);
        release();
        await expect(mostRead).toBeVisible();
        expect(await reading()).toEqual(before);
        const list = page.getByTestId('knowledge-list');
        await expect(list.getByRole('heading', { name: title, exact: true })).toBeVisible();
        const bounds = await mostRead.evaluate((trigger) => {
          const summary = trigger.closest('.bg-card')!.getBoundingClientRect();
          const list = document.querySelector('[data-testid="knowledge-list"]')!;
          const row = list.querySelector('h3')!.closest('.bg-card')!.getBoundingClientRect();
          const detail = document.querySelector('[data-testid="knowledge-detail"] .bg-card')!.getBoundingClientRect();
          const tools = document.querySelector('[data-testid="knowledge-header"]')!.getBoundingClientRect();
          return {
            gap: detail.left - row.right,
            top: [summary.top - tools.bottom, detail.top - tools.bottom],
            summaryOffset: [summary.left - row.left, summary.right - row.right],
          };
        });
        expect(bounds).toEqual({ gap: 16, top: [16, 16], summaryOffset: [0, 0] });

        await mostRead.click();
        await expect(page.getByRole('listitem').filter({ hasText: MOST_READ_TITLES[5] }).getByText('checked on other code', { exact: true })).toBeVisible();
        expect(await reading()).toEqual(before);
        const titleWidth = await page.getByText(MOST_READ_TITLES[5], { exact: true })
          .evaluate((el) => el.getBoundingClientRect().width);
        expect(titleWidth).toBeGreaterThan(180);
        await expect(list.getByText(MOST_READ_TITLES.at(-1)!, { exact: true })).toBeVisible();
        await list.getByText(title, { exact: true }).scrollIntoViewIfNeeded();
        await expect(list.getByText(title, { exact: true })).toBeInViewport();
        await mostRead.click();
        expect(await reading()).toEqual(before);
      } finally {
        release();
        await request.delete(`${endpoint}/${fqn}`, { headers });
      }
    });
  }

  // KR-47, defect knowledge/note/352afbc0758a4059a738ad7b816f73b1: below lg a "Most-read knowledge" row was
  // one line — count, title, type, depth bar, time — and the title got 44–76 px of a 272–287 px row
  // (2026-11-17, oraios/serena): "Serena …" on every row. The panel's answer is served in the browser
  // (`serveMostRead`), because the smoke project has no reads; both phone heights the page is measured on.
  test('Knowledge — the phone reads a Most-read title across the row', async ({ page }) => {
    test.skip(!projectId, 'No projects available');
    await serveMostRead(page, projectId!);
    for (const { width, height, floor } of [
      { width: 375, height: 667, floor: 220 },
      { width: 390, height: 844, floor: 235 },
    ]) {
      await page.setViewportSize({ width, height });
      await page.goto(`/projects/${projectId}/knowledge`);
      await page.getByRole('button', { name: /^Filters/ }).click();
      await page.getByRole('button', { name: /^Most-read knowledge/ }).click();
      // The marks change the row; measure once they are drawn.
      await expect(page.getByRole('listitem').filter({ hasText: MOST_READ_TITLES[3] }).getByText('outdated', { exact: true })).toBeVisible();
      await expect(page.getByRole('listitem').filter({ hasText: MOST_READ_TITLES[5] }).getByText('checked on other code', { exact: true })).toBeVisible();

      for (const title of MOST_READ_TITLES) {
        const measured = await page.getByText(title, { exact: true }).evaluate((cell) => {
          const row = cell.closest('li') as HTMLElement;
          const edge = row.getBoundingClientRect().right;
          const past = [...row.querySelectorAll('*')].filter((el) => el.getBoundingClientRect().right > edge + 0.5);
          const box = cell.getBoundingClientRect();
          return { title: box.width, lines: Math.round(box.height / parseFloat(getComputedStyle(cell).lineHeight)), past: past.length };
        });
        const named = `${width} px: the title "${title.slice(0, 32)}…"`;
        expect(measured.title, `${named} has the row`).toBeGreaterThanOrEqual(floor);
        // Every served title is longer than one phone line: it reads on two, not cut to one.
        expect(measured.lines, `${named} reads on two lines`).toBe(2);
        expect(measured.past, `${width} px: nothing in that row passes its right edge`).toBe(0);
      }
      const doc = await page.evaluate(() => ({ width: document.documentElement.scrollWidth, window: window.innerWidth }));
      expect(doc.width, `${width} px: the page does not scroll sideways`).toBeLessThanOrEqual(doc.window);
    }
  });
});
