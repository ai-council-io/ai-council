import { test, expect, type Page } from '@playwright/test'

// --------------------------------------------------------------------------- #
// Reading a long task in a real browser.                                      #
//                                                                             #
// On 2026-08-21 a task with 684 persisted rows opened on a raw tool result:   #
// the statement, the plan discussion, and the "continue" that sent the agent  #
// off building another task's feature were all above the 500-row window, and  #
// nothing on screen said they existed. Every assertion here is about that     #
// being impossible now — and about it being checked by the gate rather than   #
// by somebody remembering to scroll.                                          #
//                                                                             #
// Driven by scripts/internal/browser-transcript-leg.sh, which hands over a    #
// task the bash smoke already filled with a real agent's events. Without that #
// handover there is nothing to read, so the spec skips loudly rather than     #
// inventing a fixture and proving something about the fixture.                #
// --------------------------------------------------------------------------- #

const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1'
const TASK_ID = process.env.SMOKE_TASK_ID || ''
const ADMIN_EMAIL = process.env.SMOKE_ADMIN_EMAIL || 'admin@ai-council.local'
const ADMIN_PASSWORD = process.env.SMOKE_ADMIN_PASSWORD || 'admin'

/** The task belongs to the smoke's admin, not to the Playwright fixture user. */
async function signInAsTaskOwner(page: Page): Promise<void> {
  const res = await page.request.post(`${API_BASE}/auth/login`, {
    data: { email: ADMIN_EMAIL, password: ADMIN_PASSWORD },
  })
  expect(res.ok(), 'the smoke admin must be able to log in').toBeTruthy()
  const { access_token: token } = await res.json()
  await page.goto('/')
  await page.evaluate((t) => {
    localStorage.setItem('ai-council-token', t as string)
  }, token)
}

async function openTranscript(page: Page) {
  await signInAsTaskOwner(page)
  await page.goto(`/workspace/tasks/${TASK_ID}`)
  const stream = page.getByTestId('chat-stream-scroll')
  await expect(stream).toBeVisible({ timeout: 30_000 })
  return stream
}

test.describe('Workspace transcript', () => {
  test.skip(!TASK_ID, 'no SMOKE_TASK_ID — run via scripts/run-tests.sh e2e')

  /**
   * Whether the fixture transcript is LONGER than one window, decided by the API
   * row counts the leg read (`total_count` vs the page it returned) and passed in.
   *
   * Two tests below cannot mean anything without it: there is no "more" marker to
   * see and no older page to land. Before this existed they asserted the
   * precondition instead of declaring it, so a fixture that simply did not produce
   * enough rows was reported as "the transcript is not readable in the browser" —
   * which is what happened on 2026-09-09 (total=288 returned=288), red for a
   * volume, beside the shell half that declared the same shortfall as a warning.
   *
   * **The condition is the API's counts, never the absence of the UI element.**
   * Skipping on "the marker is not visible" would be the biased skip: a renderer
   * that stopped drawing the marker while the API reports more rows is exactly the
   * defect these tests exist for, and it would silence itself.
   */
  const PAGINATES = process.env.SMOKE_TRANSCRIPT_PAGINATES === '1'
  const NOT_PAGINATED =
    'the fixture transcript fits in one window (API reported total <= returned), ' +
    'so pagination is not exercised — raise SMOKE_FILLER_ROWS'

  test('the window says how much history is behind it', async ({ page }) => {
    test.skip(!PAGINATES, NOT_PAGINATED)
    // The counter is the fix. A window that cannot say what it is a window OF
    // is how 184 rows went missing without anyone noticing.
    await openTranscript(page)
    const marker = page.getByTestId('chat-history-more')
    await expect(marker).toBeVisible({ timeout: 30_000 })
    const count = await page.getByTestId('chat-history-count').innerText()
    expect(count).toMatch(/\d+ of \d+/)
  })

  test('scrolling up reaches the first message, with no clicks', async ({ page }) => {
    // Reading backwards through a long task should feel like scrolling, not
    // like operating a paginator — and it must actually ARRIVE.
    const stream = await openTranscript(page)
    const start = page.getByTestId('chat-history-start')

    for (let i = 0; i < 40; i += 1) {
      if (await start.isVisible().catch(() => false)) break
      await stream.evaluate((el) => { el.scrollTop = 0 })
      await page.waitForTimeout(400)
    }
    await expect(start).toBeVisible({ timeout: 15_000 })
    await expect(page.getByTestId('chat-history-more')).toHaveCount(0)
  })

  test('the reader is not thrown around when older rows land', async ({ page }) => {
    test.skip(!PAGINATES, NOT_PAGINATED)
    // Prepending grows the content ABOVE the reader. Uncompensated, the line
    // being read jumps by the height of whatever arrived — and since the load
    // is automatic, it lurches with nothing the reader did to explain it.
    const stream = await openTranscript(page)
    await expect(page.getByTestId('chat-history-more')).toBeVisible({ timeout: 30_000 })

    // Park below the auto-load threshold, then cross it — and take the baseline
    // in the SAME evaluate that crosses it.
    //
    // Measuring before the scroll was the first attempt and it measured the
    // wrong thing: the deliberate jump from 400 to 20 changes the distance
    // from the bottom by exactly 380px, which the assertion then read as drift
    // and reported, very stably, on perfectly anchored content. The baseline
    // has to be the position the anchor was taken AT.
    await stream.evaluate((el) => { el.scrollTop = 400 })
    await page.waitForTimeout(300)
    const before = await stream.evaluate((el) => {
      el.scrollTop = 20
      return { top: el.scrollTop, height: el.scrollHeight }
    })
    await page.waitForTimeout(2_000)
    const after = await stream.evaluate((el) => ({
      top: el.scrollTop, height: el.scrollHeight,
    }))

    if (after.height <= before.height) {
      test.skip(true, 'no page arrived — nothing to anchor against')
    }
    // The content grew; the reader's distance from the BOTTOM is what must be
    // preserved, because that is what "the line I was reading" means once rows
    // are inserted above it.
    const grew = after.height - before.height
    const drift = Math.abs(
      (after.height - after.top) - (before.height - before.top),
    )
    // Unanchored, this would be the whole growth: scrollTop stays where it
    // was while everything above it gets taller.
    expect(
      drift,
      `content grew by ${grew}px; the anchored position drifted ${drift}px`,
    ).toBeLessThan(120)
  })

  test('the idle poll asks for a delta, not the whole transcript', async ({ page }) => {
    // The transcript used to be re-fetched whole every second, per open tab.
    // On this task that is hundreds of rows a second to say nothing new.
    const requests: string[] = []
    page.on('request', (req) => {
      const url = req.url()
      if (url.includes(`/tasks/${TASK_ID}/messages`)) requests.push(url)
    })
    await openTranscript(page)
    await page.waitForTimeout(6_000)

    expect(requests.length, 'the chat must poll at all').toBeGreaterThan(1)
    // The FIRST read is the tail (no cursor); every later one carries a cursor.
    const laterReads = requests.slice(1)
    const withCursor = laterReads.filter(
      (u) => u.includes('since_change_seq=') || u.includes('before_seq='),
    )
    expect(
      withCursor.length,
      `polls without a cursor: ${laterReads.filter((u) => !u.includes('seq=')).slice(0, 3).join(', ')}`,
    ).toBe(laterReads.length)
  })
})
