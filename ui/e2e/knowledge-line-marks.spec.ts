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
  // The release gate runs this spec beside every other leg on one machine. Alone it finishes in
  // 5–7 s; under the gate it was red 2 of 3 runs (2026-12-11, 12) on an element that does appear.
  // The window grows for a loaded stand; what is asserted does not change.
  test.setTimeout(90_000)
  const shown = expect.configure({ timeout: 20_000 })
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
  const search = page.getByPlaceholder('Search titles or tags...', { exact: true })

  try {
    await seed(unmeasuredTitle, { line_unmeasured: unmeasuredReason })
    const heldFqn = await seed(heldTitle, { line_unmeasured: unmeasuredReason, held_reason: heldReason, held_lines: offered })

    // The page fetches its listing ONCE, so a fetch that raced the write stays empty and the
    // assertion below then polls an element that can never appear. Wait until the listing the
    // page will read holds both entries — the held one only under the filter's two flags.
    // Measured 2026-12-12: 4/4 green run alone, 2 of 3 red in the release gate.
    const listed = async (title: string, withHeld = false): Promise<boolean> => {
      const query = withHeld ? '?only_line_unmeasured=true&include_held=true' : ''
      const res = await request.get(`${API_BASE}${listPath}${query}`, { headers })
      return res.ok() && (await res.text()).includes(title)
    }
    await expect.poll(() => listed(unmeasuredTitle), { timeout: 30_000, message: 'the listing never held the unmeasured entry' }).toBe(true)
    await expect.poll(() => listed(heldTitle, true), { timeout: 30_000, message: 'the filtered listing never held the held entry' }).toBe(true)

    // The default listing: the unmeasured entry is knowledge of the project, marked; the held one is not knowledge yet.
    await page.goto(listPath)
    await search.fill(`Line marks probe ${stamp}`)
    await shown(card(unmeasuredTitle)).toBeVisible()
    await shown(card(heldTitle)).toHaveCount(0)
    await shown(row(unmeasuredTitle).getByText('branch not measured', { exact: true })).toBeVisible()

    // The filter: both, each with its own badge.
    await page.getByRole('button', { name: 'Filters', exact: true }).click({ timeout: 20_000 })
    await page.getByTestId('knowledge-filters').getByRole('button', { name: 'Branch not measured' }).click({ timeout: 20_000 })
    await shown(card(unmeasuredTitle)).toBeVisible()
    await shown(card(heldTitle)).toBeVisible()
    await shown(row(heldTitle).getByText('held', { exact: true })).toBeVisible()
    await shown(row(unmeasuredTitle).getByText('branch not measured', { exact: true })).toBeVisible()

    // The held entry, opened by its address: why, what it means, the offered branches, and nothing to press.
    await page.goto(entryPath(heldFqn))
    const notice = page.getByTestId('line-marks-notice')
    await shown(notice).toBeVisible()
    await shown(notice).toContainText('Held — not knowledge yet')
    await shown(notice).toContainText(heldReason)
    for (const line of offered) await shown(notice.getByText(line, { exact: true })).toBeVisible()
    await shown(notice.getByRole('button')).toHaveCount(0)
    await page.screenshot({ path: 'test-results/knowledge-line-marks-held.png' })
  } finally {
    for (const fqn of seeded) {
      await request.delete(`${API_BASE}/projects/${projectId}/knowledge/${fqn}`, { headers })
    }
  }
})
