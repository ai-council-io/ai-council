import { expect, test, type Locator } from '@playwright/test'
import { firstProjectId } from './lib/workspace-tasks'

test.describe('sign-in', () => {
  test.use({ storageState: { cookies: [], origins: [] } })

  test('announces rejected credentials', async ({ page }) => {
    await page.route('**/api/v1/auth/login', route =>
      route.fulfill({ status: 401, json: { detail: 'Invalid email or password' } }),
    )
    await page.goto('/')
    await page.getByLabel('Email').fill('browser-check@example.invalid')
    await page.getByLabel('Password').fill('test-only-value')
    await page.getByRole('button', { name: 'Sign In', exact: true }).click()
    await expect(page.getByRole('alert')).toHaveText('Invalid email or password')
  })
})

async function expectPasswordToggle(input: Locator, toggle: Locator, field: string) {
  await input.fill('test-only-value')
  await input.press('Tab')
  await expect(toggle).toBeFocused()
  await expect(toggle).toHaveAccessibleName(`Show ${field}`)
  await toggle.press('Enter')
  await expect(toggle).toHaveAccessibleName(`Hide ${field}`)
  await expect(input).toHaveAttribute('type', 'text')
  await toggle.press('Space')
  await expect(input).toHaveAttribute('type', 'password')
  await expect(input).toHaveValue('test-only-value')
}

test('both profile password toggles work from the keyboard', async ({ page }) => {
  await page.goto('/profile')
  for (const [label, field] of [['Current Password', 'current password'], ['New Password', 'new password']]) {
    await expectPasswordToggle(
      page.getByLabel(label, { exact: true }),
      page.getByRole('button', { name: new RegExp(`^(Show|Hide) ${field}$`) }),
      field,
    )
  }
})

test('project repository and friend actions fit their card headers', async ({ page, request }) => {
  const projectId = process.env.SMOKE_PROJECT_ID || await firstProjectId(request)
  test.skip(!projectId, 'The geometry check needs a project')
  await page.setViewportSize({ width: 375, height: 667 })
  for (const [section, label] of [['repositories', 'Add repository'], ['friends', 'Add friendly project']]) {
    await page.goto(`/projects/${projectId}/settings/${section}`)
    const action = page.getByRole('button', { name: label, exact: true })
    await expect(action).toBeVisible()
    const rightOverhang = await action.evaluate(button =>
      button.getBoundingClientRect().right - button.parentElement!.getBoundingClientRect().right,
    )
    expect(rightOverhang, label).toBeLessThanOrEqual(1)
  }
})

for (const [suffix, action, dialogName] of [
  ['', 'Analyze', 'Start Analysis'],
  ['/settings/repositories', 'Add repository', 'Add repository'],
  ['/settings/danger', 'Clear data', 'Clear project data'],
]) {
  test(`Escape returns focus to ${action}`, async ({ page, request }) => {
    const projectId = process.env.SMOKE_PROJECT_ID || await firstProjectId(request)
    test.skip(!projectId, 'The dialog needs a project')
    await page.goto(`/projects/${projectId}${suffix}`)
    const trigger = page.getByRole('button', { name: action, exact: true })
    await trigger.focus()
    await page.keyboard.press('Enter')
    const dialog = page.getByRole('dialog', { name: dialogName, exact: true })
    await expect(dialog).toBeVisible()
    await expect(dialog.locator(':focus')).toHaveCount(1)
    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    await expect(trigger).toBeFocused()
  })
}
