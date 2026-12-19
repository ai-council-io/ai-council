import { expect, test, type Locator, type Page, type TestInfo } from '@playwright/test'
import { measureBadgeContrast } from './lib/convention-contrast'

const project = process.env.CONVENTION_CONTRAST_PROJECT
const origin = process.env.CONVENTION_CONTRAST_URL || 'http://localhost'
const title = /^A boolean crossing a string-only carrier/

test.use({ channel: 'chrome', storageState: { cookies: [], origins: [] } })
test.skip(!project, 'Set CONVENTION_CONTRAST_PROJECT to a project with the A boolean crossing… convention')

async function openConventions(page: Page, theme: 'light' | 'dark', width: number) {
  await page.setViewportSize({ width, height: width === 375 ? 667 : 800 })
  const response = await page.request.post(`${origin}/api/v1/auth/login`, {
    data: {
      email: process.env.SMOKE_ADMIN_EMAIL || 'admin@ai-council.local',
      password: process.env.SMOKE_ADMIN_PASSWORD || 'admin',
    },
  })
  expect(response.ok(), `Sign-in returned HTTP ${response.status()}`).toBeTruthy()
  await page.addInitScript(({ token, theme }) => {
    localStorage.setItem('ai-council-token', token)
    localStorage.setItem('ui-store', JSON.stringify({ state: { theme }, version: 0 }))
  }, { token: (await response.json()).access_token, theme })
  await page.goto(`${origin}/projects/${project}/conventions`)
  await expect(page.locator('html')).toHaveCSS('color-scheme', theme)
  await page.addStyleTag({ content: '* { transition: none !important }' })
}

async function record(page: Page, info: TestInfo, badge: Locator, state: string, minimum = 4.5) {
  await expect(badge).toBeVisible()
  const measure = await measureBadgeContrast(badge)
  await info.attach(`${state}.json`, { body: JSON.stringify(measure), contentType: 'application/json' })
  await page.screenshot({ path: info.outputPath(`${state}.png`), animations: 'disabled' })
  expect.soft(measure.ratio, `${state}: ${measure.foreground} on ${measure.background}`).toBeGreaterThanOrEqual(minimum)
}

const badgeIn = (scope: Locator | Page, severity: string) => scope.getByText(severity, { exact: true })

for (const theme of ['light', 'dark'] as const) {
  for (const width of [1280, 375]) {
    test(`${theme}, ${width}px: must contrasts with its rendered surface`, async ({ page }, info) => {
      await openConventions(page, theme, width)
      const search = page.getByPlaceholder('Filter by name, category or text...')
      await search.fill('A boolean crossing')
      const list = page.getByRole('region', { name: 'Conventions list' })
      const row = list.locator('.bg-card').filter({ has: page.getByRole('heading', { name: title }) })
      const badge = badgeIn(row, 'must')
      await record(page, info, badge, 'list', 4.5)
      if (width === 1280) {
        await badge.hover()
        await record(page, info, badge, 'list-hover', 4.5)
      }

      await row.getByRole('button', { name: title }).click()
      const detailBadge = badgeIn(page.getByTestId('convention-detail-scroll'), 'must')
      await page.mouse.move(0, 0)
      await record(page, info, detailBadge, 'detail', 4.5)
      if (width === 1280) {
        await expect(row.getByRole('button', { name: title })).toHaveAttribute('aria-current', 'true')
        await record(page, info, badge, 'list-selected', 4.5)
        await badge.hover()
        await record(page, info, badge, 'list-selected-hover', 4.5)
        await detailBadge.hover()
        await record(page, info, detailBadge, 'detail-hover', 4.5)
      }
    })
  }

  test(`${theme}: should and note contrast with their rendered surfaces`, async ({ page }, info) => {
    await openConventions(page, theme, 1280)
    const list = page.getByRole('region', { name: 'Conventions list' })
    for (const severity of ['should', 'note']) {
      await page.getByRole('button', { name: new RegExp(`^\\d+ ${severity}$`) }).click()
      const row = list.locator('.bg-card').filter({ has: badgeIn(page, severity) }).first()
      await record(page, info, badgeIn(row, severity), `${severity}-list`)
      await badgeIn(row, severity).hover()
      await record(page, info, badgeIn(row, severity), `${severity}-list-hover`)
      await row.locator('[data-list-entry]').click()
      await record(page, info, badgeIn(page.getByTestId('convention-detail-scroll'), severity), `${severity}-detail`)
      await page.mouse.move(0, 0)
      await record(page, info, badgeIn(row, severity), `${severity}-list-selected`)
      await badgeIn(row, severity).hover()
      await record(page, info, badgeIn(row, severity), `${severity}-list-selected-hover`)
      await badgeIn(page.getByTestId('convention-detail-scroll'), severity).hover()
      await record(page, info, badgeIn(page.getByTestId('convention-detail-scroll'), severity), `${severity}-detail-hover`)
      await page.getByRole('button', { name: 'Close panel' }).click()
      await page.getByRole('button', { name: new RegExp(`^\\d+ ${severity}$`) }).click()
    }
  })
}
