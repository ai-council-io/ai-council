import fs from 'fs'
import { test, expect } from '@playwright/test'

// --------------------------------------------------------------------------- #
// HK-D25 rule 8 on the Knowledge page: an entry whose writer's branch was not  #
// measured, and an entry held until its branch is established, say so where a #
// person reads them — a badge in the listing, a notice above the body — and    #
// the set is findable with the "Branch not measured" filter.                   #
//                                                                             #
// The subject is planted through the route mcp-server writes through (POST    #
// /projects/{id}/knowledge with `line_unmeasured` / `held_reason` /           #
// `held_lines`, the fields its writer rule sets) and soft-deleted at the end,  #
// green or red. Runs in the `desktop` project:                                #
//   npx playwright test e2e/knowledge-line-marks.spec.ts --project=desktop    #
// SMOKE_PROJECT_ID names the project; without it, the first one listed.       #
//                                                                             #
// WHAT TURNS IT RED: a page that draws neither mark (every build before 4g-2); #
// a held entry shown in the default listing; the filter not reaching the held  #
// entry; the offered branches not named; a button offered in the notice.       #
// --------------------------------------------------------------------------- #

const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1'

function readTokenFromStorageState(): string | undefined {
  try {
    const state = JSON.parse(fs.readFileSync('e2e/.auth/user.json', 'utf-8'))
    return state.origins?.[0]?.localStorage?.find(
      (item: { name: string; value: string }) => item.name === 'ai-council-token',
    )?.value
  } catch {
    return undefined
  }
}

test('Knowledge — an unmeasured and a held entry say so, and the filter finds both (HK-D25 rule 8)', async ({ page, request }) => {
  const token = readTokenFromStorageState()
  const headers = token ? { Authorization: `Bearer ${token}` } : {}
  let projectId = process.env.SMOKE_PROJECT_ID ?? ''
  if (!projectId) {
    const res = await request.get(`${API_BASE}/projects`, { headers })
    if (!res.ok()) throw new Error(`projects listing failed: ${res.status()} ${await res.text()}`)
    const body = await res.json()
    const projects = body.projects ?? body
    test.skip(!Array.isArray(projects) || projects.length === 0, 'No projects available')
    projectId = projects[0].id
  }

  const stamp = Date.now()
  const unmeasuredTitle = `Line marks probe ${stamp}: a plan written without a working tree`
  const heldTitle = `Line marks probe ${stamp}: a note read off two branches`
  const unmeasuredReason = 'the session declared no working tree (line marks probe)'
  const heldReason = 'branch not established: the writing session read entries of two unrelated branches (line marks probe)'
  const offered = [`probe/line-a-${stamp}`, `probe/line-b-${stamp}`]
  const listPath = `/projects/${projectId}/knowledge`
  const seeded: string[] = []

  const seed = async (title: string, marks: Record<string, unknown>): Promise<string> => {
    const created = await request.post(`${API_BASE}/projects/${projectId}/knowledge`, {
      headers,
      data: { type: 'note', title, format: 'markdown', content: `Body of ${title}.`, ...marks },
    })
    expect(created.ok(), `seeding an entry failed: ${created.status()} ${await created.text()}`).toBe(true)
    const answer = await created.json()
    seeded.push(String(answer.fqn))
    return String(answer.fqn)
  }
  const entryPath = (fqn: string) => {
    const [, type, id] = /knowledge\/([^/]+)\/([^/]+)$/.exec(fqn) ?? []
    return `${listPath}/${type}/${id}`
  }
  const card = (title: string) => page.getByTestId('knowledge-list').getByText(title, { exact: true })
  /** The listing row of an entry: its card (`bg-card`), found by its title. */
  const row = (title: string) => page.getByTestId('knowledge-list').locator('.bg-card').filter({ hasText: title }).first()
  const search = page.getByPlaceholder(/search/i).first()

  try {
    await seed(unmeasuredTitle, { line_unmeasured: unmeasuredReason })
    const heldFqn = await seed(heldTitle, { line_unmeasured: unmeasuredReason, held_reason: heldReason, held_lines: offered })

    // The default listing: the unmeasured entry is knowledge of the project, marked; the held one is not knowledge yet.
    await page.goto(listPath)
    await search.fill(`Line marks probe ${stamp}`)
    await expect(card(unmeasuredTitle)).toBeVisible()
    await expect(card(heldTitle)).toHaveCount(0)
    await expect(row(unmeasuredTitle).getByText('branch not measured', { exact: true })).toBeVisible()

    // The filter: both, each with its own badge.
    await page.getByRole('button', { name: 'Branch not measured' }).click()
    await expect(card(unmeasuredTitle)).toBeVisible()
    await expect(card(heldTitle)).toBeVisible()
    await expect(row(heldTitle).getByText('held', { exact: true })).toBeVisible()
    await expect(row(unmeasuredTitle).getByText('branch not measured', { exact: true })).toBeVisible()

    // The held entry, opened by its address: why, what it means, the offered branches, and nothing to press.
    await page.goto(entryPath(heldFqn))
    const notice = page.getByTestId('line-marks-notice')
    await expect(notice).toBeVisible()
    await expect(notice).toContainText('Held — not knowledge yet')
    await expect(notice).toContainText(heldReason)
    for (const line of offered) await expect(notice.getByText(line, { exact: true })).toBeVisible()
    await expect(notice.getByRole('button')).toHaveCount(0)
    await page.screenshot({ path: 'test-results/knowledge-line-marks-held.png' })
  } finally {
    for (const fqn of seeded) {
      await request.delete(`${API_BASE}/projects/${projectId}/knowledge/${fqn}`, { headers })
    }
  }
})
