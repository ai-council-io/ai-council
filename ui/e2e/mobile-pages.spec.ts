import { test, expect, type Page } from '@playwright/test';
import {
  LONG_GROUP_NAMES,
  LONG_PARTICIPANT,
  LONG_SECRET_NAME,
  UNBREAKABLE_PATH,
  serveLongArchitecture,
  serveLongDeployment,
} from './lib/long-data';
import { NOT_SWEPT, SWEPT, type PhoneSubjects } from './lib/phone-pages';
import { firstProjectId, getJson } from './lib/workspace-tasks';

// Every page the router serves, opened at phone width (e2e/lib/phone-pages.ts says which and how;
// src/app/phone-pages.test.ts holds that list to the route table).
//
// Measured 2026-10-21 at 393 px before this spec: eleven pages scrolled sideways (the project
// selection by 159 px, Quality by 440), two drew their buttons past the right edge where nobody
// could reach them, and every select and multi-line field was 14 px — under 16 px iOS zooms the
// page into the field on focus.
//
// What this does not see: a page is measured in the state a fresh visit lands in. An opened
// dialog, an expanded row or a selected entity is measured only where a test opens it.

const PHONE_WIDTH = 375;

interface PageReading {
  url: string;
  sideways: number | null;
  pastEdge: string[];
  covered: string[];
  smallFields: string[];
}

/** One reading of the page as a phone shows it. */
async function read(page: Page): Promise<PageReading> {
  return page.evaluate(() => {
    const W = window.innerWidth;
    const main = document.querySelector('main');
    const label = (el: Element) => {
      const id = el.getAttribute('data-testid');
      const cls = (el.getAttribute('class') ?? '').split(' ').slice(0, 3).join('.');
      return `${el.tagName.toLowerCase()}${id ? `#${id}` : ''}.${cls} "${(el.textContent ?? '').trim().slice(0, 40)}"`;
    };
    const visible = (el: Element) => {
      const r = el.getBoundingClientRect();
      const st = getComputedStyle(el);
      return r.width > 1 && r.height > 1 && st.visibility !== 'hidden' && st.display !== 'none';
    };
    // A box that scrolls sideways on purpose (a wide table, a code block) may hold content wider
    // than the phone; everything else must end inside the screen.
    const insideSidewaysScroller = (el: Element) => {
      for (let p = el.parentElement; p && p !== main; p = p.parentElement) {
        const ox = getComputedStyle(p).overflowX;
        if ((ox === 'auto' || ox === 'scroll') && p.scrollWidth > p.clientWidth) return true;
      }
      return false;
    };
    const roots = [main, ...document.querySelectorAll('[role="dialog"]')].filter(Boolean) as Element[];
    const past: Element[] = [];
    for (const root of roots) {
      for (const el of root.querySelectorAll('*')) {
        if (!visible(el) || el.getBoundingClientRect().right <= W + 1) continue;
        if (insideSidewaysScroller(el) || past.some((p) => p.contains(el))) continue;
        past.push(el);
      }
    }
    // Header controls are measured where a finger lands: whatever is drawn on top of them takes
    // the tap. A modal dialog covers them on purpose.
    const covered: string[] = [];
    if (!document.querySelector('[role="dialog"][data-state="open"]')) {
      for (const b of document.querySelectorAll('header button')) {
        if (!visible(b)) continue;
        const r = b.getBoundingClientRect();
        const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
        if (hit && !b.contains(hit)) covered.push(`${b.getAttribute('aria-label') ?? label(b)} under ${label(hit)}`);
      }
    }
    const smallFields: string[] = [];
    for (const f of document.querySelectorAll('input, select, textarea')) {
      const type = f.getAttribute('type') ?? '';
      if (['checkbox', 'radio', 'range', 'hidden', 'file', 'color'].includes(type) || !visible(f)) continue;
      const size = parseFloat(getComputedStyle(f).fontSize);
      if (size < 16) smallFields.push(`${size}px ${label(f)}`);
    }
    return {
      url: location.pathname,
      sideways: main ? main.scrollWidth - main.clientWidth : null,
      pastEdge: past.slice(0, 5).map((el) => `${Math.round(el.getBoundingClientRect().right)}/${W} ${label(el)}`),
      covered,
      smallFields: smallFields.slice(0, 5),
    };
  });
}

test.describe('Every page fits the phone', () => {
  let subjects: PhoneSubjects | null = null;

  test.beforeAll(async ({ request }) => {
    const project = process.env.SMOKE_PROJECT_ID || (await firstProjectId(request));
    if (!project) return;
    const jobs = (await getJson(request, `/projects/${project}/jobs`)).jobs as { id: string }[] | undefined;
    const company = (await getJson(request, '/companies')).active_company_id as string;
    const roles = (await getJson(request, `/admin/roles?company_id=${company}`)).roles as { id: string }[] | undefined;
    const members = (await getJson(request, `/companies/${company}/members`)).members as { user_id: string }[] | undefined;
    subjects = { project, job: jobs?.[0]?.id, role: roles?.[0]?.id, user: members?.[0]?.user_id };
  });

  test('sweeps the router’s pages, not an empty list', () => {
    // Guards this file against an empty import; completeness itself is src/app/phone-pages.test.ts.
    expect(Object.keys(SWEPT).length + Object.keys(NOT_SWEPT).length).toBeGreaterThan(40);
  });

  for (const [pattern, open] of Object.entries(SWEPT)) {
    test(pattern, async ({ page }) => {
      test.skip(!subjects, 'the signed-in user sees no project — the project pages have nothing to open');
      const address = open(subjects!);
      test.skip(!address, `the stand has no subject for ${pattern}`);
      await page.setViewportSize({ width: PHONE_WIDTH, height: 812 });
      await page.goto(address!);
      await expect(page.locator('main')).toBeVisible({ timeout: 15000 });
      // A page draws in waves (frame, then each query); measure once they have landed.
      await page.waitForTimeout(2500);
      const reading = await read(page);
      expect(reading.url, 'the page kept its address').toBe(address);
      expect(reading.sideways, 'the page scrolls sideways').toBe(0);
      expect(reading.pastEdge, 'drawn past the right edge of the screen').toEqual([]);
      expect(reading.covered, 'a header control under something else').toEqual([]);
      expect(reading.smallFields, 'fields under 16 px — iOS zooms the page into them on focus').toEqual([]);
    });
  }

  // An opened company draws its users and projects as tables in boxes that scroll sideways — but
  // their screen-reader-only headers are absolutely positioned against <main>, not the box, so the
  // box did not clip them and they pushed the page 115 px sideways (2026-10-21, 393 px).
  test('Users & Access — an opened company fits the phone', async ({ page, request }) => {
    const companies = await getJson(request, '/companies');
    const active = (companies.companies as { id: string; name: string }[]).find(
      (c) => c.id === companies.active_company_id,
    );
    test.skip(!active, 'the signed-in user has no active company');
    await page.setViewportSize({ width: PHONE_WIDTH, height: 812 });
    await page.goto('/admin/access');
    const escaped = active!.name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const company = page.locator('main').getByRole('button', { name: new RegExp(`^${escaped}`) }).first();
    await expect(company).toBeVisible({ timeout: 15000 });
    await company.click();
    await expect(page.locator('main table').first()).toBeVisible({ timeout: 15000 });
    await page.waitForTimeout(1000);
    const reading = await read(page);
    expect(reading.sideways, 'the page scrolls sideways').toBe(0);
    expect(reading.pastEdge, 'drawn past the right edge of the screen').toEqual([]);
  });

  // The Code screen kept a 320 px tree beside the entity card at every width; on a phone the card
  // was left about 55 px. An entity is opened by its address, the way search and Quality link to it.
  test('Code — an opened entity takes the whole phone', async ({ page, request }) => {
    test.skip(!subjects, 'no project');
    const roots = (await getJson(request, `/projects/${subjects!.project}/tree`)).nodes as { fqn: string }[];
    test.skip(!roots?.length, 'the project has no code tree');
    await page.setViewportSize({ width: PHONE_WIDTH, height: 812 });
    await page.goto(`/projects/${subjects!.project}/code?fqn=${encodeURIComponent(roots[0].fqn)}`);
    const card = page.locator('main [data-detail-scroll]');
    await expect(card).toBeVisible({ timeout: 15000 });
    const box = await card.boundingBox();
    expect(box!.width, 'the entity card').toBeGreaterThan(PHONE_WIDTH - 40);
    await page.getByRole('button', { name: 'Back to the tree' }).click();
    await expect(page, 'the way back leaves the entity').not.toHaveURL(/fqn=/);
    await expect(page.getByRole('button', { name: 'Tree', exact: true }), 'the tree is back').toBeVisible();
  });

  // The sweep sees a page only with the data its project happens to hold. On ai_council two pages
  // went sideways that the sweep's own project drew inside the screen (2026-11-13, KR-52): Compliance
  // by 69 px — a layer row whose unbreakable group name left its style badge no room, and pattern
  // cards stretched by a participant's name — and Settings → Deployment by 36–39 px, a line of
  // recorded text with no place to break. These two give each page long values of its own.
  test('Compliance — long architecture names fit the phone', async ({ page }) => {
    test.skip(!subjects, 'no project');
    await serveLongArchitecture(page, subjects!.project);
    await page.setViewportSize({ width: PHONE_WIDTH, height: 812 });
    await page.goto(`/projects/${subjects!.project}/compliance`);
    // The long values are on screen — otherwise the page measured is not the one fed.
    await expect(page.getByRole('heading', { name: LONG_GROUP_NAMES[0] })).toBeVisible({ timeout: 15000 });
    await expect(page.getByRole('button', { name: new RegExp(`^${LONG_PARTICIPANT}`) })).toBeVisible();
    await page.waitForTimeout(1000);
    const reading = await read(page);
    expect(reading.sideways, 'the page scrolls sideways').toBe(0);
    expect(reading.pastEdge, 'drawn past the right edge of the screen').toEqual([]);
  });

  test('Settings → Deployment — a long recipe and long secrets fit the phone', async ({ page }) => {
    test.skip(!subjects, 'no project');
    await serveLongDeployment(page, subjects!.project);
    await page.setViewportSize({ width: PHONE_WIDTH, height: 812 });
    await page.goto(`/projects/${subjects!.project}/settings/deployment`);
    await expect(page.getByText(LONG_SECRET_NAME, { exact: true })).toBeVisible({ timeout: 15000 });
    await expect(page.locator('main code').filter({ hasText: UNBREAKABLE_PATH })).toBeVisible();
    await expect(page.getByText(`Ran ${UNBREAKABLE_PATH}: 10 passed.`)).toBeVisible();
    await page.waitForTimeout(1000);
    const reading = await read(page);
    expect(reading.sideways, 'the page scrolls sideways').toBe(0);
    expect(reading.pastEdge, 'drawn past the right edge of the screen').toEqual([]);
  });
});
