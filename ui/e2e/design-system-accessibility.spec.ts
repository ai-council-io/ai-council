import { expect, test, type Locator } from '@playwright/test'

const project = process.env.CONVENTION_CONTRAST_PROJECT

test.use({
  baseURL: process.env.CONVENTION_CONTRAST_URL || 'http://localhost',
  channel: 'chrome',
  storageState: { cookies: [], origins: [] },
})
test.skip(!project, 'Set CONVENTION_CONTRAST_PROJECT to a project with Knowledge and Conventions entries')

test.beforeEach(async ({ page }) => {
  const response = await page.request.post('/api/v1/auth/login', {
    data: {
      email: process.env.SMOKE_ADMIN_EMAIL || 'admin@ai-council.local',
      password: process.env.SMOKE_ADMIN_PASSWORD || 'admin',
    },
  })
  expect(response.ok(), `Sign-in returned HTTP ${response.status()}`).toBeTruthy()
  await page.addInitScript((token) => localStorage.setItem('ai-council-token', token),
    (await response.json()).access_token)
})

for (const { route, placeholder, key } of [
  { route: 'conventions', placeholder: 'Filter by name, category or text...', key: 'Tab' },
  { route: 'knowledge', placeholder: 'Search titles or tags...', key: 'Shift+Tab' },
]) {
  test(`${route}: Select keeps a visible outline in forced colors`, async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 })
    await page.emulateMedia({ forcedColors: 'active' })
    await page.goto(`/projects/${project}/${route}`)
    const select = page.getByRole('button', { name: 'Select', exact: true })
    const search = page.getByPlaceholder(placeholder)
    await expect(select).toBeVisible()
    await search.focus()
    for (let step = 0; step < 12 && !(await select.evaluate((el) => el === document.activeElement)); step++) {
      await page.keyboard.press(key)
    }
    await expect(select).toBeFocused()
    await expect(select).toHaveCSS('outline-style', 'solid')
    await expect(select).toHaveCSS('outline-width', '2px')
  })
}

test('Graph exposes the selected level as it changes by keyboard', async ({ page }) => {
  await page.goto(`/projects/${project}/graph`)
  const packages = page.getByRole('button', { name: 'Package', exact: true })
  const modules = page.getByRole('button', { name: 'Module', exact: true })
  await expect.soft(packages).toHaveAttribute('aria-pressed', 'true', { timeout: 1500 })
  await expect.soft(modules).toHaveAttribute('aria-pressed', 'false', { timeout: 1500 })
  await packages.focus()
  await page.keyboard.press('Tab')
  await expect(modules).toBeFocused()
  await page.keyboard.press('Enter')
  await expect.soft(modules).toHaveAttribute('aria-pressed', 'true', { timeout: 1500 })
  await expect.soft(packages).toHaveAttribute('aria-pressed', 'false', { timeout: 1500 })
})

test('Create Convention announces its scope instructions and returns focus', async ({ page }) => {
  await page.goto(`/projects/${project}/conventions`)
  const create = page.getByRole('button', { name: 'Create', exact: true })
  await create.focus()
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog', { name: 'Create Convention' })
  await expect(dialog).toBeVisible()
  await expect.soft(dialog).toHaveAccessibleDescription(/entity scope requires binding conditions/i, { timeout: 1500 })
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(create).toBeFocused()
})

async function expectWithinPageWidth(control: Locator) {
  await expect(control).toBeVisible()
  const { left, right, viewport } = await control.evaluate((element) => {
    const { left, right } = element.getBoundingClientRect()
    return { left, right, viewport: document.documentElement.clientWidth }
  })
  expect.soft(left).toBeGreaterThanOrEqual(0)
  expect.soft(right).toBeLessThanOrEqual(viewport)
}

async function expectProjectCardsFit(cards: Locator) {
  await expect(cards.first()).toBeVisible()
  const clipped = await cards.evaluateAll((elements) => elements.flatMap((element) => {
    const { left, right } = element.getBoundingClientRect()
    const viewport = document.documentElement.clientWidth
    return left < 0 || right > viewport ? [{ project: element.getAttribute('aria-label'), left, right }] : []
  }))
  expect.soft(clipped).toEqual([])
}

test('Profile keeps context delivery controls inside a 250px viewport', async ({ page }) => {
  await page.setViewportSize({ width: 250, height: 667 })
  await page.goto('/profile')
  const group = page.getByRole('radiogroup', { name: 'Knowledge already sent', exact: true })
  await expectWithinPageWidth(group.getByRole('radio', { name: 'Every time' }))
  const overflow = await page.locator('main').evaluate((main) => main.scrollWidth - main.clientWidth)
  expect(overflow).toBeLessThanOrEqual(1)
})

for (const width of [320, 250]) {
  test(`Profile keeps the Create Key action inside a ${width}px viewport`, async ({ page }) => {
    await page.setViewportSize({ width, height: 667 })
    await page.goto('/profile')
    const create = page.getByRole('button', { name: 'Create Key', exact: true })
    await expectWithinPageWidth(create)
    await create.focus()
    await page.keyboard.press('Enter')
    const dialog = page.getByRole('dialog', { name: 'Create API Key' })
    await expect(dialog).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(create).toBeFocused()
  })

  test(`Dashboard keeps populated project cards inside a ${width}px viewport`, async ({ page }) => {
    await page.setViewportSize({ width, height: 667 })
    await page.goto('/')
    const cards = page.getByRole('link', { name: /^Open project / })
    await expectProjectCardsFit(cards)
    await page.getByRole('button', { name: 'By Name', exact: true }).click()
    await expect(page.getByRole('button', { name: 'By Provider', exact: true })).toBeVisible()
    await expectProjectCardsFit(cards)
  })
}
