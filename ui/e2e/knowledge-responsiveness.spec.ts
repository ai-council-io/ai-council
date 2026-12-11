import { test, expect, type Page, type BrowserContext } from '@playwright/test'

// --------------------------------------------------------------------------- #
// How long the Knowledge page keeps a person waiting, on a base of real size.  #
//                                                                             #
// WHAT IT DOES NOT DO, first: it is an instrument for a stand, not a gate.     #
// On a base of a few dozen entries the old page and the fixed one answer in    #
// the same few milliseconds, so the smoke's tiny fixture cannot tell them      #
// apart — the spec SKIPS, saying so, below MIN_ENTRIES. Run it against the     #
// largest base the stand holds (2026-10-12: keycloak, 3 251 entries).          #
//                                                                             #
// What it measures, with the browser's own clock (Event Timing API — the same  #
// numbers INP is built from: input delay + handler time + the paint after):    #
//   * each keystroke of a search typed at a person's pace;                     #
//   * a click on an entry's title, to the moment the detail panel is drawn     #
//     (the entry itself, or the panel's loading indicator);                    #
//   * a diagram entry: whether its placeholder SAYS it is drawing, and how     #
//     long until the drawing is there.                                         #
//                                                                             #
// Thresholds: 200 ms per interaction is where INP stops being "good"           #
// (web.dev/inp); 300 ms for a panel to appear at all.                          #
//                                                                             #
// Run:                                                                        #
//   RESPONSIVENESS_PROJECT=<project id> RESPONSIVENESS_API_TOKEN=<Council API  #
//   token> ./node_modules/.bin/playwright test --project=knowledge-responsiveness
//                                                                             #
// Sign-in without a password (knowledge/note/33881fb3e34d4e34ac72f8b2fa27f903): #
// the API token rides only on the wire, the page holds a JWT-shaped stand-in   #
// so its own freshness check sees a live session, and /auth/refresh is stubbed. #
// --------------------------------------------------------------------------- #

const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1'
const PROJECT = process.env.RESPONSIVENESS_PROJECT || ''
const TOKEN = process.env.RESPONSIVENESS_API_TOKEN || ''
const SEARCH = process.env.RESPONSIVENESS_SEARCH || 'gzip'

/** Below this the old page and the fixed one cannot be told apart. */
const MIN_ENTRIES = 1000
/** web.dev: an interaction over 200 ms is no longer a "good" INP. */
const KEYSTROKE_BUDGET_MS = 200
const PANEL_BUDGET_MS = 300
/** A person typing at an ordinary pace. */
const TYPING_DELAY_MS = 150

interface Interaction {
  id: number
  name: string
  durationMs: number
}

const b64 = (o: unknown) => Buffer.from(JSON.stringify(o)).toString('base64')

async function signIn(context: BrowserContext): Promise<void> {
  const me = await (
    await context.request.get(`${API_BASE}/auth/me`, { headers: { authorization: `Bearer ${TOKEN}` } })
  ).json()
  await context.route('**/api/v1/**', async (route) => {
    const url = route.request().url()
    if (url.includes('/auth/refresh') || url.includes('/auth/logout')) {
      return route.fulfill({ status: 204, body: '' })
    }
    return route.continue({ headers: { ...route.request().headers(), authorization: `Bearer ${TOKEN}` } })
  })
  const now = Math.floor(Date.now() / 1000)
  const standIn = `${b64({ alg: 'none' })}.${b64({ sub: 'responsiveness-probe', iat: now, exp: now + 86400 })}.x`
  await context.addInitScript(
    ({ t, u }) => {
      localStorage.setItem('ai-council-token', t)
      localStorage.setItem('ai-council-user', JSON.stringify(u))
    },
    { t: standIn, u: me },
  )
}

/** Starts recording every interaction the browser times, and every long task. */
async function startRecording(page: Page): Promise<void> {
  await page.evaluate(() => {
    const w = window as unknown as {
      __interactions: { id: number; name: string; durationMs: number }[]
      __longTasks: number[]
    }
    w.__interactions = []
    w.__longTasks = []
    new PerformanceObserver((list) => {
      for (const e of list.getEntries() as PerformanceEventTiming[]) {
        const id = (e as PerformanceEventTiming & { interactionId?: number }).interactionId ?? 0
        if (id > 0) w.__interactions.push({ id, name: e.name, durationMs: e.duration })
      }
    }).observe({ type: 'event', buffered: false, durationThreshold: 16 } as PerformanceObserverInit)
    new PerformanceObserver((list) => {
      for (const e of list.getEntries()) w.__longTasks.push(e.duration)
    }).observe({ type: 'longtask', buffered: false })
  })
}

/** One number per interaction: the longest event the browser timed inside it. */
async function readInteractions(page: Page): Promise<{ perInteraction: number[]; longTasks: number[] }> {
  const { interactions, longTasks } = await page.evaluate(() => {
    const w = window as unknown as { __interactions: Interaction[]; __longTasks: number[] }
    return { interactions: w.__interactions, longTasks: w.__longTasks }
  })
  const byId = new Map<number, number>()
  for (const i of interactions) byId.set(i.id, Math.max(byId.get(i.id) ?? 0, i.durationMs))
  return { perInteraction: [...byId.values()], longTasks }
}

async function openKnowledge(page: Page): Promise<void> {
  await page.goto(`/projects/${PROJECT}/knowledge`)
  await page.getByPlaceholder('Search titles or tags...').waitFor({ state: 'visible', timeout: 60_000 })
  await page.locator('h3').first().waitFor({ state: 'visible', timeout: 60_000 })
  // Let the first paint and the lazy chunks settle: the measurement is of interactions,
  // not of the page's arrival.
  await page.waitForTimeout(1500)
}

/** ms from the pointerdown to the first frame where `selector` is in the DOM, measured in page. */
async function clickAndTimeAppearance(page: Page, target: string, selector: string): Promise<number> {
  await page.evaluate((sel) => {
    const w = window as unknown as { __appearedAt: number | null; __clickedAt: number | null }
    w.__appearedAt = null
    w.__clickedAt = null
    document.addEventListener('pointerdown', (e) => { w.__clickedAt = e.timeStamp }, { capture: true, once: true })
    const seen = () => {
      if (w.__appearedAt === null && document.querySelector(sel)) w.__appearedAt = performance.now()
    }
    new MutationObserver(seen).observe(document.body, { childList: true, subtree: true })
  }, selector)
  await page.locator(target).first().click()
  await page.waitForFunction(() => (window as unknown as { __appearedAt: number | null }).__appearedAt !== null, null, {
    timeout: 30_000,
  })
  return page.evaluate(() => {
    const w = window as unknown as { __appearedAt: number; __clickedAt: number }
    return Math.round(w.__appearedAt - w.__clickedAt)
  })
}

test.describe('knowledge page responsiveness on a base of real size', () => {
  test.skip(!PROJECT || !TOKEN, 'set RESPONSIVENESS_PROJECT and RESPONSIVENESS_API_TOKEN to run this instrument')

  test.beforeEach(async ({ context, request }) => {
    const resp = await request.get(`${API_BASE}/projects/${PROJECT}/knowledge?limit=1`, {
      headers: { authorization: `Bearer ${TOKEN}` },
    })
    expect(resp.ok(), `the base cannot be read: ${resp.status()}`).toBeTruthy()
    const total: number = (await resp.json()).total ?? 0
    test.skip(
      total < MIN_ENTRIES,
      `the base holds ${total} entries; below ${MIN_ENTRIES} the old page and the fixed one cannot be told apart`,
    )
    await signIn(context)
  })

  test('each keystroke of a search stays within an interaction budget', async ({ page }, testInfo) => {
    await openKnowledge(page)
    await startRecording(page)
    const box = page.getByPlaceholder('Search titles or tags...')
    await box.click()
    const started = Date.now()
    await box.pressSequentially(SEARCH, { delay: TYPING_DELAY_MS })
    // The value must be the whole word: a page that dropped keystrokes is not "fast".
    await expect(box).toHaveValue(SEARCH)
    const typedMs = Date.now() - started
    await page.waitForTimeout(1500)
    const { perInteraction, longTasks } = await readInteractions(page)
    const report = { search: SEARCH, typedMs, perInteraction, longTasks: longTasks.map(Math.round) }
    await testInfo.attach('keystrokes.json', { body: JSON.stringify(report, null, 2), contentType: 'application/json' })
    console.log(`[responsiveness] keystrokes ${JSON.stringify(report)}`)
    const worst = Math.max(0, ...perInteraction)
    expect(worst, `the slowest keystroke took ${worst} ms: ${JSON.stringify(report)}`).toBeLessThanOrEqual(
      KEYSTROKE_BUDGET_MS,
    )
  })

  test('opening an entry draws the panel promptly', async ({ page }, testInfo) => {
    await openKnowledge(page)
    await startRecording(page)
    // The panel is up when either the entry's own heading or the panel's loading state is in
    // the DOM — whichever the page draws first. Both live inside the detail card.
    const panelMs = await clickAndTimeAppearance(
      page,
      'h3',
      '[data-testid="knowledge-detail"], .lg\\:w-2\\/5 ~ div h2, .lg\\:w-2\\/5 ~ div [role="status"], .lg\\:w-2\\/5 ~ div svg.animate-spin',
    )
    await page.waitForTimeout(1500)
    const { perInteraction, longTasks } = await readInteractions(page)
    const report = { panelMs, perInteraction, longTasks: longTasks.map(Math.round) }
    await testInfo.attach('open-entry.json', { body: JSON.stringify(report, null, 2), contentType: 'application/json' })
    console.log(`[responsiveness] open-entry ${JSON.stringify(report)}`)
    expect(panelMs, `the panel appeared ${panelMs} ms after the click: ${JSON.stringify(report)}`).toBeLessThanOrEqual(
      PANEL_BUDGET_MS,
    )
    const worst = Math.max(0, ...perInteraction)
    expect(worst, `the click blocked the page for ${worst} ms`).toBeLessThanOrEqual(KEYSTROKE_BUDGET_MS)
  })

  test('a diagram entry says it is drawing and then draws', async ({ page }, testInfo) => {
    await openKnowledge(page)
    // A diagram entry may not be on the first screen: narrow to the type through the page's
    // own facet, the way a person would.
    const typeBadge = page.getByText(/^\d+ diagram$/).first()
    await typeBadge.waitFor({ state: 'visible', timeout: 30_000 })
    await typeBadge.click()
    await expect(page.getByText(/^diagram$/).first()).toBeVisible({ timeout: 30_000 })
    await page.waitForTimeout(1500)
    const firstTitle = page.locator('h3').first()
    const clicked = Date.now()
    await firstTitle.click()
    const status = page.getByRole('status').filter({ hasText: /Drawing diagram/ })
    const saysDrawing = await status
      .first()
      .waitFor({ state: 'visible', timeout: 2000 })
      .then(() => true)
      .catch(() => false)
    await page.locator('figure svg').first().waitFor({ state: 'visible', timeout: 30_000 })
    const drawnMs = Date.now() - clicked
    const report = { saysDrawing, drawnMs }
    await testInfo.attach('diagram.json', { body: JSON.stringify(report, null, 2), contentType: 'application/json' })
    console.log(`[responsiveness] diagram ${JSON.stringify(report)}`)
    expect(saysDrawing, 'the placeholder must SAY the diagram is being drawn, not stand empty').toBeTruthy()
  })
})
