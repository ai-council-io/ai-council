import { chromium, expect, test, type Page, type TestInfo } from '@playwright/test'
import { entryHref, knowledgeListHref } from '../src/features/knowledge/lib/entry-link'
import {
  expectDistance, horizontalOverflow, measureColumns, pageScroll, readingScrollport, record, visibleBox,
} from './lib/knowledge-geometry'
import { loginGeometry, showGeometrySummaries } from './lib/knowledge-geometry-fixture'

// DS-3.2 uses a stand with real Requirements, Most-read, and a long Markdown decision.
// Run with KNOWLEDGE_GEOMETRY_PROJECT and KNOWLEDGE_GEOMETRY_DECISION (bare decision ID).
// Use KNOWLEDGE_GEOMETRY_URL to point the same assertions at a historical build.
// Set KNOWLEDGE_GEOMETRY_STRICT_ANCHOR=1 to require the K6 fix tracked by DS-4.2.
// KNOWLEDGE_GEOMETRY_QUERY and KNOWLEDGE_GEOMETRY_ANCHOR select a particular result by FQN.
const PROJECT = process.env.KNOWLEDGE_GEOMETRY_PROJECT ?? ''
const DECISION = process.env.KNOWLEDGE_GEOMETRY_DECISION ?? ''
const TITLE = process.env.KNOWLEDGE_GEOMETRY_TITLE ?? 'ADR-210'
const SEEDED_FQN = process.env.KNOWLEDGE_GEOMETRY_SEEDED_FQN
const listPath = knowledgeListHref(PROJECT)
const decisionPath = entryHref(PROJECT, `${PROJECT}::knowledge/decision/${DECISION}`)

const list = (page: Page) => page.getByTestId('knowledge-list')
const detail = (page: Page) => page.getByTestId('knowledge-detail')
const detailTitle = (page: Page) => detail(page).locator('h2').first()
const paragraphs = (page: Page) => detail(page).locator('.prose p')
const back = (page: Page) => page.getByRole('button', { name: 'Back to entries' })
const requirements = (page: Page) => page.getByRole('button', { name: /^Requirements\b/ })
const mostRead = (page: Page) => page.getByRole('button', { name: /^Most-read knowledge\b/ })

async function open(page: Page, path: string, theme = 'light') {
  if (SEEDED_FQN) await showGeometrySummaries(page, SEEDED_FQN)
  const token = process.env.KNOWLEDGE_GEOMETRY_ACCESS_TOKEN ?? await loginGeometry(page.request)
  await page.addInitScript(({ token, theme }) => {
    localStorage.setItem('ai-council-token', token)
    localStorage.setItem('ui-store', JSON.stringify({ state: { theme }, version: 0 }))
  }, { token, theme })
  await page.goto(path)
  await expect(page).toHaveURL(url => url.pathname === path)
  await expect(page.getByTestId('knowledge-header')).toBeAttached()
  await page.evaluate(() => document.fonts.ready)
}

async function expectDecision(page: Page) {
  await expect(page).toHaveURL(url => url.pathname === decisionPath)
  await expect(detailTitle(page)).toContainText(TITLE)
  await expect(paragraphs(page).first()).toBeAttached()
  expect(await paragraphs(page).count(), 'The decision needs enough text to scroll').toBeGreaterThan(3)
}

async function readByScrolling(page: Page, info: TestInfo, label: string) {
  const first = paragraphs(page).first(), last = paragraphs(page).last()
  const scrollport = await readingScrollport(first)
  const size = () => scrollport.evaluate(el => ({ top: el.scrollTop, height: el.clientHeight }))
  const before = await size()
  const outsideBefore = await pageScroll(page)
  const window = await visibleBox(scrollport)
  const surface = window.visibleHeight > 0 ? window : await visibleBox(detail(page).locator('.bg-card').first())
  await page.mouse.move(
    Math.max(surface.left, surface.clipLeft) + surface.visibleWidth / 2,
    Math.max(surface.top, surface.clipTop) + surface.visibleHeight / 2,
  )
  await page.mouse.wheel(0, 800)
  await expect.configure({ soft: true }).poll(async () => (await size()).top, {
    timeout: 3000, message: `${label}: wheel moves article`,
  }).toBeGreaterThan(before.top)
  const afterWheel = await size()
  await last.scrollIntoViewIfNeeded({ timeout: 4000 }).catch(() => undefined)
  const end = await visibleBox(last)
  await first.scrollIntoViewIfNeeded({ timeout: 4000 }).catch(() => undefined)
  const start = await visibleBox(first)
  const outsideAfter = await pageScroll(page)
  await record(info, label, { before, afterWheel, window, start, end, outsideBefore, outsideAfter })
  expect.soft(window.visibleHeight, `${label}: visible article scrollport`).toBeGreaterThanOrEqual(16)
  expect.soft(start.visibleHeight, `${label}: first paragraph`).toBeGreaterThanOrEqual(16)
  expect.soft(end.visibleHeight, `${label}: last paragraph`).toBeGreaterThanOrEqual(16)
  expect.soft(outsideAfter, `${label}: outside the reading pane`).toEqual(outsideBefore)
  await scrollport.dispose()
}

async function checkColumns(page: Page, info: TestInfo, label: string, hasSummary: boolean) {
  await expect(list(page).locator('h3').first()).toBeVisible({ timeout: 15000 })
  const metrics = await measureColumns(page)
  await record(info, label, metrics)
  expect(Boolean(metrics.summary)).toBe(hasSummary)
  expect.soft(metrics.summaryInList, 'Most-read belongs in the list column').toBe(hasSummary)
  expectDistance(metrics.topGaps[0], 16, 'Tools to list')
  expectDistance(metrics.topGaps[1], 16, 'Tools to reading pane')
  expectDistance(metrics.columnGap, 16, 'Between columns')
  for (const offset of metrics.summaryEdgeOffsets ?? []) expectDistance(offset, 0, 'Summary to row edge')
  expectDistance(metrics.headerEdgeOffsets[0], 0, 'List to left tools edge')
  const scrollbarWidth = metrics.headerScrollbars.reduce((sum, width) => sum + width, 0)
  expectDistance(metrics.headerEdgeOffsets[1], scrollbarWidth, 'Reading pane to right tools edge')
  for (const inset of metrics.pageInsets) expectDistance(inset, 24, 'Outer page inset')
}

async function withoutMostRead(page: Page) {
  await page.route(/\/api\/v1\/telemetry\/knowledge-access(\?|$)/, async route => {
    const response = await route.fetch()
    expect(response.ok(), 'Most-read response').toBeTruthy()
    await route.fulfill({
      response,
      json: { ...await response.json(), items: [], vanished_access_count: 0, not_knowledge_access_count: 0 },
    })
  })
}

test.skip(!PROJECT || !DECISION, 'Set KNOWLEDGE_GEOMETRY_PROJECT and KNOWLEDGE_GEOMETRY_DECISION')

test('B2: align the tool, list and reading frames with and without Most-read', async ({ page }, info) => {
  await open(page, decisionPath)
  await expectDecision(page)
  await expect(requirements(page)).toBeVisible()
  await expect(mostRead(page)).toBeVisible()
  await checkColumns(page, info, 'with-most-read', true)
  await requirements(page).click()
  await expect(requirements(page)).toHaveAttribute('aria-expanded', 'true')
  await checkColumns(page, info, 'expanded-requirements', true)
  await readByScrolling(page, info, 'expanded-requirements-reading')

  await withoutMostRead(page)
  const empty = page.waitForResponse(/\/api\/v1\/telemetry\/knowledge-access(\?|$)/)
  await page.reload()
  await empty
  await expectDecision(page)
  await expect(requirements(page)).toBeVisible()
  await expect(mostRead(page)).toHaveCount(0)
  await checkColumns(page, info, 'without-most-read', false)
  await checkShiftedReadingFrame(page, info)
})

test('DS-D4: folded desktop filters keep their selection and allow independent Requirements', async ({ page }, info) => {
  await open(page, listPath)
  const search = page.getByPlaceholder('Search titles or tags...')
  const count = page.getByTestId('knowledge-entry-count')
  await expect(count).toHaveText(/^[1-9]\d* entries$/, { timeout: 20000 })
  const searchReply = listingReply(page, TITLE, null)
  await search.fill(TITLE)
  const unfiltered = await resultCount(searchReply)
  await expect(count).toHaveText(unfiltered)
  const filters = page.getByRole('button', { name: /^Filters/ })
  const types = page.getByRole('group', { name: 'Entry type' })
  const decisions = types.getByRole('button', { name: /^[1-9]\d* decision$/ })
  await expect(filters).toBeVisible()
  await expect(filters).toHaveAttribute('aria-expanded', 'false')
  await expect(types).toBeHidden()
  await filters.click()
  await expect(types.getByRole('button', { name: /^[1-9]\d* note$/ })).toBeVisible()
  const typeReply = listingReply(page, TITLE, 'decision')
  await decisions.click()
  const filtered = await resultCount(typeReply)
  expect(filtered).not.toBe(unfiltered)
  await expect(count).toHaveText(filtered)
  await expect(decisions).toHaveAttribute('aria-pressed', 'true')
  await filters.click()
  await expect(filters).toHaveAccessibleName('Filters 1 active')
  await requirements(page).click()
  await expect(requirements(page)).toHaveAttribute('aria-expanded', 'true')
  await expect(filters).toHaveAttribute('aria-expanded', 'false')
  await expect(count).toHaveText(filtered)
  await filters.click()
  await expect(decisions).toHaveAttribute('aria-pressed', 'true')
  await expect(requirements(page)).toHaveAttribute('aria-expanded', 'true')
  await record(info, 'filters-preserve-type', { unfiltered, filtered })
})

function listingReply(page: Page, query: string, type: string | null) {
  return page.waitForResponse(response => {
    const url = new URL(response.url())
    return response.ok() && url.pathname === `/api/v1${listPath}`
      && url.searchParams.get('name_match') === query && url.searchParams.get('type') === type
  })
}

async function resultCount(reply: ReturnType<typeof listingReply>) {
  const { total, base_total } = await (await reply).json()
  return `${total} of ${base_total} entries`
}

test('Knowledge prose fills its reading pane on wide monitors and phones', async ({ page }, info) => {
  await open(page, decisionPath)
  await expectDecision(page)
  const prose = detail(page).locator('.prose')
  await expect(prose.locator(':scope > ul > li, :scope > ol > li').first()).toBeAttached()

  for (const [width, height] of [[3840, 2160], [3440, 1440], [2560, 1440], [375, 667]]) {
    await page.setViewportSize({ width, height })
    const errors = info.errors.length
    const sizes = await prose.evaluate(element => {
      const span = (node: Element | null) => node?.getBoundingClientRect().right ?? 0
      const scrollport = element.closest<HTMLElement>('.overscroll-contain')
      if (!scrollport) throw new Error('Knowledge reading pane is missing its scrollport')
      const padding = getComputedStyle(scrollport)
      const availableRight = scrollport.getBoundingClientRect().left + scrollport.clientLeft
        + scrollport.clientWidth - parseFloat(padding.paddingRight)
      return {
        availableRight,
        prose: span(element),
        paragraph: span(element.querySelector(':scope > p')),
        item: span(element.querySelector(':scope > ul > li, :scope > ol > li')),
        viewport: window.innerWidth,
      }
    })
    await record(info, `prose-${width}`, { ...sizes, width, height })
    expect(sizes.viewport).toBe(width)
    expectDistance(sizes.prose, sizes.availableRight, `${width}px article right edge`)
    expectDistance(sizes.paragraph, sizes.availableRight, `${width}px paragraph right edge`)
    expectDistance(sizes.item, sizes.availableRight, `${width}px list item right edge`)
    expect.soft(await horizontalOverflow(page.locator('main'))).toBe(0)
    if (info.errors.length > errors) {
      await info.attach(`prose-${width}`, { body: await page.screenshot(), contentType: 'image/png' })
    }
  }
})

test('Details keep the reading scroll inside its panel', async ({ page }, info) => {
  await open(page, decisionPath)
  await expectDecision(page)
  if (!SEEDED_FQN) await expect(detail(page).getByTestId('review-marks')).toBeVisible()
  const outerOverflow = () => page.locator('main').evaluate(el => el.scrollHeight - el.clientHeight)
  expect(await outerOverflow()).toBe(0)
  await detail(page).getByRole('button', { name: 'Details', exact: true }).click()
  await expect(detail(page).getByText(`${PROJECT}::knowledge/decision/${DECISION}`, { exact: true })).toBeVisible()
  const overflow = await outerOverflow()
  await record(info, 'details-page-overflow', { overflow })
  expect(overflow).toBe(0)
})

test('K1: retry a refused first page instead of showing an empty base', async ({ page }, info) => {
  let unavailable = true
  await page.route(url => url.pathname === `/api/v1${listPath}` && url.searchParams.get('limit') === '100', async route => {
    if (unavailable) {
      await route.fulfill({ status: 503, json: { detail: 'Knowledge listing temporarily unavailable' } })
    } else {
      await route.continue()
    }
  })
  await open(page, listPath)
  await expect(page.getByRole('alert')).toHaveText('Knowledge listing temporarily unavailable', { timeout: 20000 })
  await expect(page.getByText('No knowledge entries', { exact: true })).toBeHidden()
  await info.attach('listing-refused', { body: await page.screenshot(), contentType: 'image/png' })
  unavailable = false
  await page.getByRole('button', { name: 'Retry', exact: true }).click()
  await expect(list(page).locator('[data-list-entry]').first()).toBeVisible({ timeout: 20000 })
})

test('K5: an alphabet notice does not claim a match in an empty result', async ({ page }, info) => {
  await open(page, listPath)
  await expect(list(page).locator('[data-list-entry]').first()).toBeVisible({ timeout: 20000 })
  await page.getByPlaceholder('Search titles or tags...').fill(`nomatch${Date.now()}qaz`)
  await expect(page.getByTestId('search-notice')).toContainText('no Latin letter', { timeout: 20000 })
  await expect(page.getByText('No matching entries', { exact: true })).toBeVisible()
  await expect(page.getByText('Try a different search term.', { exact: true })).toBeVisible()
  await expect(page.getByText('The note above says where this word does live.', { exact: true })).toBeHidden()
  await info.attach('alphabet-without-a-match', { body: await page.screenshot(), contentType: 'image/png' })
})

async function checkShiftedReadingFrame(page: Page, info: TestInfo) {
  const original = await measureColumns(page)
  const frame = detail(page).locator('.bg-card').first()
  await frame.evaluate(el => { el.style.transform = 'translateX(4px)' })
  const shifted = await measureColumns(page)
  await record(info, 'shifted-reading-frame', shifted)
  expectDistance(shifted.columnGap - original.columnGap, 4, 'Detected change to the column gap')
}

test('B1: phone actions fit inside the row and the test sees clipped actions', async ({ page }, info) => {
  await page.setViewportSize({ width: 375, height: 667 })
  await open(page, listPath)
  const row = list(page).locator('.bg-card').filter({ has: page.locator('h3') }).first()
  const actions = row.getByRole('button', { name: /^Actions for / })
  await expect(actions).toBeVisible()
  await actions.scrollIntoViewIfNeeded()
  const rowBox = await visibleBox(row)
  const normal = await visibleBox(actions)
  const pageOverflow = await horizontalOverflow(page.locator('html'))
  const mainOverflow = await horizontalOverflow(page.locator('main'))
  const rowOverflow = await horizontalOverflow(row)
  expect.soft(Math.max(pageOverflow, mainOverflow, rowOverflow)).toBeLessThanOrEqual(1)
  expect(normal.width).toBeGreaterThan(0)
  expectDistance(normal.visibleWidth, normal.width, 'Visible width of action')
  expect.soft(normal.right).toBeLessThanOrEqual(rowBox.right + 1)
  await actions.click()
  for (const name of ['Edit entry', 'Delete entry']) await expect(page.getByRole('menuitem', { name, exact: true })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(actions).toBeFocused()

  await actions.evaluate(el => { el.style.transform = 'translateX(48px)' })
  const clipped = await visibleBox(actions)
  await record(info, 'phone-actions', { rowBox, normal, clipped, pageOverflow, mainOverflow, rowOverflow })
  expect(clipped.right, 'The control pushes a real action outside the row').toBeGreaterThan(rowBox.right + 4)
  expect(clipped.visibleWidth, 'The control clips a real action').toBeLessThan(normal.visibleWidth)
})

test('R11: keep selection and list position across the two layout boundaries', async ({ page }, info) => {
  await page.setViewportSize({ width: 1280, height: 768 })
  await open(page, listPath)
  const search = process.env.KNOWLEDGE_GEOMETRY_QUERY
  const searchBox = page.getByPlaceholder('Search titles or tags...')
  if (search) {
    await searchBox.fill(search)
    await expect(page.getByTestId('knowledge-entry-count')).toHaveText(/ of .* entries$/)
  }
  const anchor = process.env.KNOWLEDGE_GEOMETRY_ANCHOR
  const title = anchor ? rowTitle(page, anchor) : list(page).locator('[data-list-entry]').nth(7)
  await expect(title).toBeVisible()
  await title.scrollIntoViewIfNeeded()
  const id = (await title.getAttribute('data-list-entry'))!
  const chosen = rowTitle(page, id)
  const name = (await chosen.innerText()).trim()
  const path = entryHref(PROJECT, id)
  const before = await pageScroll(page)
  expect(before.list).toBeGreaterThan(0)
  await chosen.press('Enter')

  for (const [step, width] of [1280, 1279, 1024, 1023, 1024, 1280].entries()) {
    await page.setViewportSize({ width, height: 768 })
    await expect(page).toHaveURL(url => url.pathname === path)
    await expect(detailTitle(page)).toHaveText(name)
    await expect(back(page)).toBeVisible({ visible: width < 1024 })
    if (width >= 1024) await checkSelectedRing(chosen, info, `selected-${step}-${width}`)
  }
  await checkAnchorControl(page, chosen, info)

  await page.setViewportSize({ width: 375, height: 667 })
  await expect(page).toHaveURL(url => url.pathname === path)
  await expect(detailTitle(page)).toHaveText(name)
  await expect(back(page)).toBeVisible()
  await back(page).press('Enter')
  await expect(page).toHaveURL(url => url.pathname === listPath)
  await expect(chosen).toBeFocused()
  await expect(searchBox).toHaveValue(search ?? '')
  const after = await pageScroll(page)
  await record(info, 'list-return', { id, before, after })
  expect((await visibleBox(chosen)).visibleHeight).toBeGreaterThanOrEqual(16)
  await checkSameWidthReturn(page, chosen, info)
})

function rowTitle(page: Page, id: string) {
  return list(page).locator(`[data-list-entry=${JSON.stringify(id)}]`)
}

async function checkAnchorControl(page: Page, title: ReturnType<typeof list>, info: TestInfo) {
  const scrollport = list(page).locator('[data-radix-scroll-area-viewport]')
  await scrollport.evaluate(el => { el.scrollTop = 0 })
  const lost = await visibleBox(title)
  await record(info, 'selected-outside-list-window', lost)
  expect(lost.visibleHeight).toBe(0)
  await containingCard(title).evaluate(el => el.scrollIntoView({ block: 'center' }))
  const control = await checkSelectedRing(title, info, 'selected-visible-control')
  expect(control.heading.visibleHeight).toBeGreaterThanOrEqual(16)
  expectDistance(control.frame.visibleHeight, Math.min(control.frame.height, control.frame.clipBottom - control.frame.clipTop),
    'Visible height including selection ring')
}

async function checkSameWidthReturn(page: Page, title: ReturnType<typeof list>, info: TestInfo) {
  const before = await pageScroll(page)
  await title.press('Enter')
  await expect(back(page)).toBeFocused()
  await back(page).press('Enter')
  await expect(title).toBeFocused()
  const after = await pageScroll(page)
  await record(info, 'phone-list-return', { before, after })
  expectDistance(after.list!, before.list!, 'List scroll after returning at the same width')
}

async function checkSelectedRing(title: ReturnType<typeof list>, info: TestInfo, label: string) {
  const card = containingCard(title)
  await expect(card).toHaveClass(/\bring-2\b/)
  const frame = await visibleBox(card, 2)
  const heading = await visibleBox(title)
  await record(info, label, { frame, heading })
  if (process.env.KNOWLEDGE_GEOMETRY_STRICT_ANCHOR === '1') {
    expect.soft(heading.visibleHeight, `${label}: selected title stays visible`).toBeGreaterThanOrEqual(16)
  }
  expectDistance(frame.visibleWidth, frame.width, 'Visible width including selection ring')
  return { frame, heading }
}

function containingCard(title: ReturnType<typeof list>) {
  return title.locator('xpath=ancestor::div[contains(@class, "bg-card")][1]')
}

async function zoomMetrics(page: Page) {
  return page.evaluate(() => ({
    css: [innerWidth, innerHeight],
    visible: [visualViewport!.width, visualViewport!.height],
    dpr: devicePixelRatio,
    font: getComputedStyle(document.documentElement).fontSize,
  }))
}

test('R4: read a long decision at native Chrome zoom', async ({ baseURL }, info) => {
  const context = await chromium.launchPersistentContext('', {
    baseURL, channel: 'chrome', viewport: { width: 1280, height: 800 }, deviceScaleFactor: 1,
  })
  try {
    const page = context.pages()[0]
    await open(page, decisionPath, 'dark')
    await expectDecision(page)
    await expect(requirements(page)).toHaveAttribute('aria-expanded', 'false')
    await expect(mostRead(page)).toBeVisible()
    const settings = await context.newPage()
    await settings.goto('chrome://settings/appearance')
    const picker = settings.locator('select').filter({ has: settings.locator('option', { hasText: '125%' }) })
    await expect(picker).toHaveCount(1)
    for (const [step, zoom] of [100, 125, 150, 100].entries()) {
      await settings.bringToFront()
      await picker.selectOption({ label: `${zoom}%` }, { timeout: 5000 })
      await page.bringToFront()
      await expect.poll(async () => (await zoomMetrics(page)).dpr).toBeCloseTo(zoom / 100, 2)
      const metrics = await zoomMetrics(page)
      await record(info, `chrome-zoom-${step}-${zoom}`, metrics)
      expectDistance(metrics.css[0], Math.round(1280 * 100 / zoom), 'Chrome innerWidth')
      expectDistance(metrics.css[1], Math.round(800 * 100 / zoom), 'Chrome innerHeight')
      expect(metrics.font).toBe('16px')
      await expectDecision(page)
      await expect(back(page)).toBeVisible({ visible: zoom === 150 })
      await readByScrolling(page, info, `chrome-reading-${step}-${zoom}`)
    }
    await page.setViewportSize({ width: 1024, height: 640 })
    const narrow = await zoomMetrics(page)
    await record(info, 'viewport-resize-without-zoom', narrow)
    expect(narrow.css).toEqual([1024, 640])
    expect(narrow.dpr).toBe(1)
    await expectDecision(page)
    await readByScrolling(page, info, 'viewport-resize-reading')
  } finally {
    await context.close()
  }
})
