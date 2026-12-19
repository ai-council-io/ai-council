import { expect, test, type Locator, type Page, type TestInfo } from '@playwright/test'
import { firstProjectId } from './lib/workspace-tasks'

async function checkFocus(link: Locator, step: string, page: Page, testInfo: TestInfo) {
  await expect(link).toBeFocused()
  const bounds = await link.evaluate(element => {
    const nav = element.closest('nav')!
    const rect = element.getBoundingClientRect()
    const viewport = nav.getBoundingClientRect()
    const left = viewport.left + nav.clientLeft
    const right = left + nav.clientWidth
    const top = viewport.top + nav.clientTop
    const bottom = top + nav.clientHeight
    const style = getComputedStyle(element)
    const outline = Number.parseFloat(style.outlineWidth)
    const outset = Math.max(0, outline + Number.parseFloat(style.outlineOffset))
    return {
      label: element.textContent?.trim(),
      width: rect.width,
      visibleWidth: Math.max(0, Math.min(rect.right, right) - Math.max(rect.left, left)),
      outline,
      outlineClearance: Math.min(rect.left - left, right - rect.right, rect.top - top, bottom - rect.bottom) - outset,
      scrollLeft: nav.scrollLeft,
    }
  })
  if (['General', 'Documents', 'Danger zone'].includes(bounds.label ?? '')) {
    await testInfo.attach(`${step}.json`, { body: JSON.stringify(bounds), contentType: 'application/json' })
    await page.screenshot({ path: testInfo.outputPath(`${step}.png`) })
  }
  expect.soft(bounds.width - bounds.visibleWidth, `${step} ${bounds.label} label clipping`).toBeLessThan(0.1)
  expect.soft(bounds.outline, `${step} ${bounds.label} has a focus outline`).toBeGreaterThan(0)
  expect.soft(bounds.outlineClearance, `${step} ${bounds.label} outline clearance`).toBeGreaterThanOrEqual(-0.1)
}

for (const theme of ['light', 'dark']) {
  for (const width of [375, 300, 250]) {
    test(`project settings focus stays in view at ${width}px in ${theme} theme`, async ({ page, request }, testInfo) => {
      const projectId = process.env.SMOKE_PROJECT_ID || await firstProjectId(request)
      test.skip(!projectId, 'The focus check needs a project')
      await page.setViewportSize({ width, height: 667 })
      await page.addInitScript(savedTheme => {
        localStorage.setItem('ui-store', JSON.stringify({ state: { theme: savedTheme } }))
      }, theme)

      const settings = `/projects/${projectId}/settings`
      await page.goto(`${settings}/general`)
      const nav = page.getByRole('navigation', { name: 'Settings sections' })
      const general = nav.getByRole('link', { name: 'General', exact: true })
      const documents = nav.getByRole('link', { name: 'Documents', exact: true })
      const danger = nav.getByRole('link', { name: 'Danger zone', exact: true })
      await expect(general).toHaveAttribute('aria-current', 'page')
      const entry = await documents.count() ? documents : danger
      const entryPath = await entry.getAttribute('href')
      await page.goto(entryPath!)
      await expect(entry).toHaveAttribute('aria-current', 'page')
      await expect(entry).not.toBeFocused()
      expect(await nav.evaluate(element => element.scrollLeft)).toBe(0)

      const links = await nav.getByRole('link').all()
      await page.getByRole('heading', { name: 'Project settings' }).locator('..').getByRole('link').focus()
      for (const [index, link] of links.entries()) {
        await page.keyboard.press('Tab')
        await checkFocus(link, `forward-${index}`, page, testInfo)
        if (await link.getAttribute('aria-current') === 'page') {
          await page.keyboard.press('Enter')
          await expect(page).toHaveURL(new RegExp(`${entryPath}$`))
          await checkFocus(link, `enter-${index}`, page, testInfo)
        }
      }

      const scrollLeft = await nav.evaluate(element => element.scrollLeft)
      const strip = (await nav.boundingBox())!
      await page.mouse.move(strip.x + strip.width / 2, strip.y + strip.height / 2)
      await page.mouse.wheel(-120, 0)
      await expect.poll(() => nav.evaluate(element => element.scrollLeft)).toBeLessThan(scrollLeft)
      await expect(danger).toBeFocused()

      for (let index = links.length - 2; index >= 0; index--) {
        await page.keyboard.press('Shift+Tab')
        await checkFocus(links[index], `backward-${index}`, page, testInfo)
      }
      await page.keyboard.press('Enter')
      await expect(page).toHaveURL(new RegExp(`${settings}/general$`))
      await expect(general).toHaveAttribute('aria-current', 'page')
    })
  }
}
