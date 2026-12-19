import { execFileSync } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { platform, arch, version } from 'node:os'
import { expect, test, type Browser, type BrowserContextOptions, type Locator, type Page, type TestInfo } from '@playwright/test'
import { entryHref } from '../src/features/knowledge/lib/entry-link'
import { diagram, featured, firstParagraph, fixtureHash, lastParagraph, lastTitle, listPath, nextPageEntry, replayKnowledge, visualPageSize, visualTime, visualTotal } from './lib/knowledge-visual-fixtures'
import { compareImage, readReference, saveArtifact, saveJson, screenshot, sha256 } from './lib/visual-snapshots'
import { expectDistance, horizontalOverflow, record, visibleBox } from './lib/knowledge-geometry'

const projectId = featured.fqn.split('::')[0]
const environments = {
  desktop: { viewport: { width: 1280, height: 800 }, colorScheme: 'light', locale: 'ru-RU' },
  phone: { viewport: { width: 375, height: 667 }, colorScheme: 'dark', locale: 'en-US', hasTouch: true },
} as const
const browserOptions = { deviceScaleFactor: 1, timezoneId: 'UTC', reducedMotion: 'reduce', serviceWorkers: 'block' } as const
type Capture = (name: string) => Promise<void>

test.beforeAll(async ({ request }, info) => {
  const expected = process.env.UI_BROWSER_EXPECTED_SHELL_SHA256
  if (!expected) return

  await expect.poll(async () => {
    try {
      const response = await request.get('/', { timeout: 3000 })
      return response.ok() ? sha256(await response.body()) : `HTTP ${response.status()}`
    } catch (error) {
      return String(error)
    }
  }, { message: 'The browser URL must serve the UI shell from the rebuilt container', timeout: 15_000 }).toBe(expected)
  await record(info, 'rebuilt UI', { origin: new URL(info.project.use.baseURL!).origin, sha256: expected })
})

async function openList(page: Page) {
  await page.goto(listPath)
  await expect(page.getByTestId('knowledge-entry-count')).toHaveText(`${visualTotal} entries`)
  await expect(page.getByTestId('knowledge-list').getByText(featured.title, { exact: true })).toBeVisible()
}

async function showArticle(page: Page) {
  await page.goto(entryHref(projectId, featured.fqn))
  return expectArticle(page)
}

async function expectArticle(page: Page) {
  const detail = page.getByTestId('knowledge-detail')
  await expect(detail.getByText(featured.title, { exact: true })).toBeVisible()
  await expect(detail.getByTestId('line-marks-notice')).toContainText(featured.line_unmeasured!)
  await expect(detail.getByRole('heading', { name: firstParagraph })).toBeVisible()
  return detail
}

async function captureDesktop(page: Page, capture: Capture) {
  await openList(page)
  await capture('desktop-list')
  await capturePagination(page, capture)
  await showArticle(page)
  await capture('desktop-article-start')
  await page.goto(entryHref(projectId, diagram.fqn))
  const detail = page.getByTestId('knowledge-detail')
  await expect(detail.locator('svg').filter({ hasText: 'Read entry' })).toBeVisible()
  await capture('desktop-diagram')
  await openList(page)
  const search = page.getByPlaceholder(/search titles or tags/i)
  await search.fill('exact30')
  await expect(page.getByTestId('knowledge-entry-count')).toHaveText(`1 of ${visualTotal} entries`)
  await expect(page.getByTestId('knowledge-list').getByText('exact30', { exact: true })).toBeVisible()
  await capture('desktop-matching-tag')
  await search.fill('no-such-visual-entry')
  await expect(page.getByText('No matching entries', { exact: true })).toBeVisible()
  await capture('desktop-empty-search')
}

async function capturePagination(page: Page, capture: Capture) {
  const more = page.getByTestId('show-more-rows')
  const list = page.getByTestId('knowledge-list')
  const next = list.getByRole('button', { name: nextPageEntry.title, exact: true })
  await expect(more).toContainText(`Showing ${visualPageSize} of ${visualTotal}`)
  await expect(next).toHaveCount(0)
  await more.getByRole('button').click()
  await expect(more).toContainText(`Showing ${2 * visualPageSize} of ${visualTotal}`)
  await next.scrollIntoViewIfNeeded()
  await expect(next).toBeInViewport()
  await capture('desktop-after-pagination')
  await more.getByRole('button').click()
  await expect(list.getByText(lastTitle, { exact: true })).toBeAttached()
  await expect(more).toHaveCount(0)
  await next.scrollIntoViewIfNeeded()
  await capture('desktop-before-selection')
  await next.click()
  await expect(page).toHaveURL(new URL(entryHref(projectId, nextPageEntry.fqn), page.url()).href)
  await expect(page.getByTestId('knowledge-detail').getByRole('heading', { name: nextPageEntry.title, exact: true })).toBeVisible()
  await capture('desktop-after-selection')
}

async function capturePhone(page: Page, capture: Capture) {
  await openList(page)
  await page.getByRole('button', { name: /show more \(\+\d+ tags\)/i }).first().click()
  await expect(page.getByTestId('knowledge-list').getByText('exact30', { exact: true })).toBeVisible()
  await capture('phone-expanded-tags')
  await page.getByRole('button', { name: 'Show less' }).click()
  const actions = page.getByRole('button', { name: `Actions for ${featured.title}`, exact: true })
  await expect(actions).toBeVisible()
  await actions.focus({ timeout: 5000 })
  await page.keyboard.press('Shift+Tab')
  await page.keyboard.press('Tab')
  await expect(actions).toBeFocused()
  await expect(actions).toBeInViewport()
  await capture('phone-keyboard-focus')
  await page.keyboard.press('Enter')
  await expect(page.getByRole('menuitem', { name: 'Edit entry' })).toBeVisible()
  await capture('phone-actions')
  await page.keyboard.press('Escape')
  await expect(actions).toBeFocused()
  await page.getByRole('button', { name: featured.title, exact: true }).click()
  await expect(page).toHaveURL(new URL(entryHref(projectId, featured.fqn), page.url()).href)
  const detail = await expectArticle(page)
  await capture('phone-article-start')
  await detail.getByRole('heading', { name: lastParagraph }).scrollIntoViewIfNeeded()
  await expect(detail.getByRole('heading', { name: lastParagraph })).toBeInViewport()
  await capture('phone-article-end')
  await detail.getByRole('button', { name: 'Back to entries' }).click()
  await expect(page.getByTestId('knowledge-list').getByText(featured.title, { exact: true })).toBeVisible()
  await capture('phone-list-return')
}

test('the selected title after pagination stays in view when the list gets shorter', { tag: '@quick' }, async ({ browser, baseURL }, info) => {
  await withQuickPage(browser, { ...environments.desktop, baseURL }, info, async (page) => {
    await openList(page)
    await page.getByTestId('show-more-rows').getByRole('button').click()
    const list = page.getByTestId('knowledge-list')
    const title = list.getByRole('button', { name: nextPageEntry.title, exact: true })
    await title.focus()
    await page.keyboard.press('Shift+Tab')
    await expect(title).not.toBeFocused()
    await page.keyboard.press('Tab')
    await expect(title).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(url => url.pathname === entryHref(projectId, nextPageEntry.fqn))
    await checkReadingGap(page, title, info)
    const viewport = list.locator('[data-radix-scroll-area-viewport]')
    await viewport.evaluate((el, fqn) => {
      const selected = el.querySelector(`[data-list-entry=${JSON.stringify(fqn)}]`)!
      el.scrollTop += selected.getBoundingClientRect().bottom - el.getBoundingClientRect().bottom + 4
    }, nextPageEntry.fqn)
    await expect.poll(async () => (await visibleBox(title)).visibleHeight).toBeGreaterThanOrEqual(16)
    await page.setViewportSize({ width: environments.desktop.viewport.width, height: 560 })
    await expect.poll(async () => (await visibleBox(title)).visibleHeight).toBeGreaterThanOrEqual(16)
  })
})

test('phone entry actions and reading remain reachable', { tag: '@quick' }, async ({ browser, baseURL }, info) => {
  await withQuickPage(browser, { ...environments.phone, baseURL, colorScheme: 'light' }, info, async (page) => {
    await capturePhone(page, async () => undefined)
    expect(await horizontalOverflow(page.locator('main'))).toBe(0)
  })
})

test('a dark two-pane layout can retry a refused list', { tag: '@quick' }, async ({ browser, baseURL }, info) => {
  const options = { ...environments.desktop, baseURL, viewport: { width: 1024, height: 768 }, colorScheme: 'dark' } as const
  await withQuickPage(browser, options, info, async (page) => {
    const listing = (url: URL) => url.pathname === `/api/v1${listPath}` && url.searchParams.get('limit') === '100'
    let unavailable = true
    await page.route(listing, route => unavailable
      ? route.fulfill({ status: 503, json: { detail: 'Knowledge listing temporarily unavailable' } })
      : route.fallback())
    await page.goto(listPath)
    await expect(page.getByRole('alert')).toHaveText('Knowledge listing temporarily unavailable', { timeout: 20_000 })
    await expect(page.getByText('No knowledge entries', { exact: true })).toBeHidden()
    unavailable = false
    await page.getByRole('button', { name: 'Retry', exact: true }).click()
    await expect(page.getByTestId('knowledge-entry-count')).toHaveText(`${visualTotal} entries`)
    await showArticle(page)
    expect(await horizontalOverflow(page.locator('main'))).toBe(0)
  })
})

async function withQuickPage(browser: Browser, options: BrowserContextOptions, info: TestInfo, run: (page: Page) => Promise<void>) {
  const context = await browser.newContext({ ...options, ...browserOptions })
  try {
    const unexpected = await replayKnowledge(context, new URL(options.baseURL!).origin)
    const page = await context.newPage()
    await run(page)
    expect([...unexpected], 'unrecorded API calls').toEqual([])
  } catch (error) {
    const page = context.pages()[0]
    if (page) {
      await page.screenshot({ timeout: 5000 })
        .then(body => info.attach('last-page', { body, contentType: 'image/png' }))
        .catch((cause) => console.warn('Could not capture the failing Knowledge page:', cause))
    }
    throw error
  } finally {
    await context.close()
  }
}

async function checkReadingGap(page: Page, row: Locator, info: TestInfo) {
  const detail = page.getByTestId('knowledge-detail')
  await expect(detail.getByRole('heading', { name: nextPageEntry.title, exact: true })).toBeVisible()
  const listRight = (await visibleBox(row.locator('xpath=ancestor::div[contains(@class, "bg-card")][1]'))).right
  const detailLeft = (await visibleBox(detail.locator('.bg-card').first())).left
  const gap = detailLeft - listRight
  await record(info, 'reading-gap', { path: new URL(page.url()).pathname, listRight, detailLeft, gap })
  expectDistance(gap, 16, 'Between Knowledge list and reading panel')
}

async function capturePass(browser: Browser, baseURL: string, render: (page: Page, view: keyof typeof environments) => Promise<void>) {
  for (const [view, options] of Object.entries(environments)) {
    const context = await browser.newContext({ ...options, ...browserOptions, baseURL })
    try {
      const unexpected = await replayKnowledge(context, new URL(baseURL).origin)
      const page = await context.newPage()
      const errors: string[] = []
      page.on('pageerror', (error) => errors.push(error.message))
      await page.clock.setFixedTime(new Date(visualTime))
      try {
        await render(page, view as keyof typeof environments)
      } catch (error) {
        const body = await page.locator('body').innerText({ timeout: 1000 }).catch(() => '')
        throw new Error(`${view} ${page.url()}\n${body.slice(0, 1000)}\nUnexpected API calls: ${[...unexpected].join(', ')}\nPage errors: ${errors.join(', ')}`, { cause: error })
      }
      expect([...unexpected], 'unrecorded API calls').toEqual([])
    } finally {
      await context.close()
    }
  }
}

async function fontsOnPage(page: Page) {
  const cdp = await page.context().newCDPSession(page)
  try {
    await cdp.send('DOM.enable')
    await cdp.send('CSS.enable')
    const { root } = await cdp.send('DOM.getDocument')
    const selectors = [
      'main h1', '[data-testid="knowledge-entry-count"]', '[data-testid="knowledge-list"] h3',
      '[data-testid="knowledge-detail"] h2', '[data-testid="knowledge-detail"] p', '[data-testid="knowledge-detail"] pre code',
    ]
    const nodes = await Promise.all(selectors.map((selector) => cdp.send('DOM.querySelector', { nodeId: root.nodeId, selector })))
    const fonts = await Promise.all(nodes.filter(({ nodeId }) => nodeId !== 0).map(({ nodeId }) => cdp.send('CSS.getPlatformFontsForNode', { nodeId })))
    return [...new Set(fonts.flatMap(({ fonts }) => fonts.map((font) => font.postScriptName)))].sort()
  } finally {
    await cdp.detach()
  }
}

function environment(browser: Browser, info: TestInfo) {
  return {
    chrome: browser.version(), platform: platform(), os: version(), arch: arch(), time: visualTime,
    fixtureHash, views: environments, browserOptions, launchOptions: info.project.use.launchOptions,
  }
}

async function fontDigests(frames: Map<string, Frame>) {
  const names = [...new Set([...frames.values()].flatMap(({ fonts }) => fonts))].sort()
  return Promise.all(names.map(async (name) => {
    const [postScriptName, file] = execFileSync('fc-match', ['-f', '%{postscriptname}\n%{file}', `:postscriptname=${name}`], { timeout: 5000, encoding: 'utf8' }).split('\n')
    expect(postScriptName, `system font file for ${name}`).toBe(name)
    return [name, sha256(await readFile(file))]
  }))
}

async function shiftControl(page: Page, info: TestInfo, before: Buffer) {
  const panel = page.getByTestId('knowledge-detail')
  const y = (await panel.boundingBox())!.y
  const style = await page.addStyleTag({ content: '[data-testid="knowledge-detail"] { transform: translateY(4px); }' })
  expect((await panel.boundingBox())!.y - y).toBe(4)
  const shifted = await screenshot(page)
  await saveArtifact(info.outputPath('control', 'shifted.png'), shifted)
  const result = await compareImage(page, info, 'control/diff', { expected: before, actual: shifted })
  await saveJson(info.outputPath('control', 'result.json'), { shiftCssPixels: 4, ...result })
  expect(result.changedPixels).toBeGreaterThan(0)
  await style.evaluate((node) => node.parentNode?.removeChild(node))
}

type Frame = { path: string; png: Buffer; fonts: string[] }

async function captureFrames(browser: Browser, baseURL: string, info: TestInfo, directory: string) {
  const frames = new Map<string, Frame>()
  await capturePass(browser, baseURL, async (page, view) => {
    const run = view === 'desktop' ? captureDesktop : capturePhone
    await run(page, async (name) => {
      await page.mouse.move(0, 0)
      const png = await screenshot(page)
      const fonts = await fontsOnPage(page)
      expect(fonts.length, `platform fonts for ${name}`).toBeGreaterThan(0)
      frames.set(name, { path: new URL(page.url()).pathname, png, fonts })
      await saveArtifact(info.outputPath(directory, `${name}.png`), png)
      if (directory === 'current' && name === 'desktop-article-start') await shiftControl(page, info, png)
    })
  })
  return frames
}

async function compareFrames(page: Page, info: TestInfo, group: string, current: Map<string, Frame>, expected: (name: string) => Promise<Buffer>) {
  const results = []
  for (const [name, frame] of current) {
    const baseline = await expected(name)
    const label = `${group}/${name}`
    const comparison = await compareImage(page, info, label, { expected: baseline, actual: frame.png })
    if (comparison.changedPixels) {
      await info.attach(`${label} expected`, { body: baseline, contentType: 'image/png' })
      await info.attach(`${label} actual`, { body: frame.png, contentType: 'image/png' })
    }
    results.push({ name, path: frame.path, ...comparison })
  }
  await saveJson(info.outputPath(group, 'result.json'), results)
  const changed = results.filter((frame) => frame.changedPixels !== 0)
  if (changed.length) await record(info, group, results)
  expect(changed.map(({ name, changedPixels }) => ({ name, changedPixels })), `${group}: pixel differences`).toEqual([])
}

async function manifest(env: ReturnType<typeof environment>, appShellSha256: string, frames: Map<string, Frame>) {
  return {
    ...env, appShellSha256, fontFiles: await fontDigests(frames),
    frames: [...frames].map(([name, frame]) => ({ name, path: frame.path, fonts: frame.fonts, sha256: sha256(frame.png) })),
  }
}

test('Knowledge visual frames are repeatable and detect a four-pixel shift', async ({ browser, baseURL, page, request }, info) => {
  if (!baseURL) throw new Error('Set KNOWLEDGE_VISUAL_URL to the deployed UI')
  const shell = await request.get('/', { timeout: 10000 })
  expect(shell.ok(), 'deployed UI shell').toBe(true)
  const appShellSha256 = sha256(await shell.body())
  const env = environment(browser, info)
  const current = await captureFrames(browser, baseURL, info, 'current')
  const repeated = await captureFrames(browser, baseURL, info, 'repeated')
  const currentManifest = await manifest(env, appShellSha256, current)
  const repeatedManifest = await manifest(env, appShellSha256, repeated)
  await saveJson(info.outputPath('current', 'manifest.json'), currentManifest)
  await saveJson(info.outputPath('repeated', 'manifest.json'), repeatedManifest)
  await compareFrames(page, info, 'repeat-diff', current, async (name) => repeated.get(name)!.png)
  expect(repeatedManifest.fontFiles, 'platform font files across clean contexts').toEqual(currentManifest.fontFiles)
  await compareReference(page, info, current, currentManifest)
})

type Manifest = Awaited<ReturnType<typeof manifest>>

async function compareReference(page: Page, info: TestInfo, current: Map<string, Frame>, currentManifest: Manifest) {
  const reference = process.env.KNOWLEDGE_VISUAL_REFERENCE
  if (!reference) return
  const saved: Manifest = JSON.parse(await readFile(join(reference, 'manifest.json'), 'utf8'))
  await saveJson(info.outputPath('reference-diff', 'manifest.json'), saved)
  const comparable = ({ frames, appShellSha256: _build, ...metadata }: Manifest) => ({
    ...metadata, frames: frames.map(({ name, path, fonts }) => ({ name, path, fonts })),
  })
  expect(comparable(saved), 'reference environment, frames, and platform fonts').toEqual(comparable(currentManifest))
  await compareFrames(page, info, 'reference-diff', current, async (name) => {
    const png = await readReference(reference, name)
    expect(sha256(png), `${name} reference manifest checksum`).toBe(saved.frames.find((frame) => frame.name === name)?.sha256)
    return png
  })
}
