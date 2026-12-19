import { test, expect, type Page, type APIRequestContext } from '@playwright/test'
import { measureViewportOverflow, describeReport } from './lib/viewport-overflow'

// --------------------------------------------------------------------------- #
// The human's search box asks the server (AF-118).                            #
//                                                                             #
// The Knowledge page used to filter a loaded list on the client with a plain  #
// substring over title-or-tag. The agent surface has had spelling variants    #
// and a per-word conjunction since AF-30, so `cfg` reached entries titled     #
// `config` for an agent and nothing at all for a person standing in front of  #
// the same base.                                                              #
//                                                                             #
// Why an e2e leg rather than a screenshot: the acceptance case is a ROW THAT  #
// A CLIENT FILTER CANNOT PRODUCE. Nothing below the browser can show that —   #
// a component test proves the page renders whatever it is handed, and this    #
// proves the page is handed the server's answer over the wire, on real data.  #
//                                                                             #
// The subject is HANDED OVER by the e2e gate, which plants it                #
// (`scripts/internal/browser-knowledge-search-leg.sh`, KNOWLEDGE_SEARCH_SUBJECT):#
// four entries whose titles the server's filter answers in a known way. Run   #
// by hand without it, the spec DISCOVERS one on the stand: a query whose live #
// answer contains entries the old substring filter could not have matched.    #
// The gate stopped discovering on 2026-10-25 — its cost is the stand's        #
// (projects × queries), and that day it outran the hook's 30 s.               #
//                                                                             #
// SECOND PROMISE (ADR-203, amendment 2026-10-20): a selected entry IS its     #
// address (`/knowledge/<type>/<id>`, nothing percent-encoded). A person        #
// copies that address to a teammate, and the teammate's cold load must open    #
// the entry. Both directions are here: the address opens the entry, and        #
// opening an entry writes the address.                                         #
// --------------------------------------------------------------------------- #

const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1'
const ADMIN_EMAIL = process.env.SMOKE_ADMIN_EMAIL || 'admin@ai-council.local'
const ADMIN_PASSWORD = process.env.SMOKE_ADMIN_PASSWORD || 'admin'

/** Candidates in preference order. Each is an abbreviation or a plural the
 *  server expands; whichever the live base actually answers for is used. */
const EXPANDING_TERMS = ['cfg', 'k8s', 'budgets', 'branches', 'anchors']

interface Subject {
  projectId: string
  /** A query whose server answer contains titles NOT carrying the query itself. */
  term: string
  /** One such title, quoted in the assertion so a failure names what was missing. */
  beyondSubstring: string
  /** The address of the entry behind that title — the second promise: an entry is a link. */
  entryFqn: string
  entryTitle: string
  /**
   * A base title the term's answer does NOT contain — the row that must VANISH.
   *
   * Without it this spec cannot tell a narrowed page from an un-narrowed one:
   * `beyondSubstring` is in the unfiltered listing too, so waiting for it to
   * appear is satisfied before the debounced query has even been sent. Measured
   * — the first version of this file passed while the screenshot it took showed
   * all 31 entries against a server answer of 2.
   */
  vanishes: string
  /** A multi-word query the conjunction rejects while single words still hit. */
  explained: string | null
  /**
   * Whether this project renders a branch picker at all — asked of the API with
   * the SAME filter the component applies, not guessed from the page. It decides
   * whether the geometry test may wait for the picker: waiting for one that will
   * never render hangs, and NOT waiting for one that will is how the header was
   * measured mid-assembly for weeks (see the geometry test below). The control that
   * widens the picker does not read it: it hands the page a branch list of its own.
   */
  hasBranchPicker: boolean
}

let token = ''
let subject: Subject | null = null
/** Why there is no subject, said out loud — an undeclared skip hides a broken stand. */
let skipReason = ''

async function login(request: APIRequestContext): Promise<string> {
  const res = await request.post(`${API_BASE}/auth/login`, {
    data: { email: ADMIN_EMAIL, password: ADMIN_PASSWORD },
  })
  if (!res.ok()) throw new Error(`login failed: ${res.status()} ${await res.text()}`)
  return (await res.json()).access_token
}

async function listing(
  request: APIRequestContext,
  projectId: string,
  nameMatch?: string,
): Promise<Record<string, unknown> | null> {
  const query = nameMatch ? `?name_match=${encodeURIComponent(nameMatch)}` : ''
  const res = await request.get(`${API_BASE}/projects/${projectId}/knowledge${query}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  return res.ok() ? await res.json() : null
}

async function findSubject(request: APIRequestContext): Promise<Subject | null> {
  // No `?limit=`: the listing declares only `all_companies` and returns everything the
  // caller can see. The parameter was silently dropped until 2026-09-10, when the gateway
  // started refusing undeclared query names — at which point this became a 400 and the
  // whole leg skipped with "projects listing failed: 400".
  const res = await request.get(`${API_BASE}/projects`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok()) {
    skipReason = `projects listing failed: ${res.status()}`
    return null
  }
  const body = await res.json()
  const listed = body.projects ?? body.items ?? []
  // A hand run may name the project to look in first; the rest of the stand is
  // looked through after it. (The gate does not come here: it plants a subject.)
  const preferred = process.env.KNOWLEDGE_SEARCH_PROJECT_ID
  const projects = preferred
    ? [{ id: preferred }, ...listed.filter((p: { id: string }) => p.id !== preferred)]
    : listed
  let fallback: Subject | null = null

  for (const project of projects) {
    const base = await listing(request, project.id)
    const entries = (base?.entries as { title: string }[] | undefined) ?? []
    if (entries.length === 0) continue

    for (const term of EXPANDING_TERMS) {
      const answer = await listing(request, project.id, term)
      const hits = (answer?.entries as { title: string }[] | undefined) ?? []
      // The whole point: a title the OLD box could not have matched, because the
      // string the person typed is not in it.
      const beyond = hits.find((e) => !e.title.toLowerCase().includes(term.toLowerCase()))
      if (!beyond) continue

      // A multi-word query the conjunction empties is optional — it is a second
      // assertion, not the subject, and a base without one is not broken.
      let explained: string | null = null
      for (const phrase of ['disk cleanup', 'response budget', 'agent login']) {
        const page = await listing(request, project.id, phrase)
        const empty = ((page?.entries as unknown[] | undefined) ?? []).length === 0
        if (empty && Number(page?.partial_total ?? 0) > 0) {
          explained = phrase
          break
        }
      }
      const answered = new Set(hits.map((e) => e.title))
      const vanishing = entries.find((e) => !answered.has(e.title))
      // A term matching the WHOLE base gives this spec nothing to observe.
      if (!vanishing) continue

      const found = {
        projectId: project.id,
        term,
        beyondSubstring: beyond.title,
        entryFqn: beyond.fqn,
        entryTitle: beyond.title,
        vanishes: vanishing.title,
        explained,
        // Filled in by beforeAll once the subject is settled — one call for the
        // project that was chosen, rather than one per project considered.
        hasBranchPicker: false,
      }
      // A project that answers BOTH is strictly better: the two assertions then
      // run against one page. Keep looking, but never lose the first hit — a
      // base where nothing is emptied by the conjunction is not broken.
      if (explained !== null) return found
      fallback = fallback ?? found
      break
    }
  }
  if (fallback) return fallback
  skipReason =
    'no project answers any expanding query with a title the typed string is absent from — ' +
    `tried ${EXPANDING_TERMS.join(', ')}`
  return null
}

/**
 * An entry's own path: `/projects/<id>/knowledge/<type>/<id>` (ADR-203). The graph address is
 * `<project>::knowledge/<type>/<id>`, and the project is already in the route — nothing is
 * percent-encoded here, which is the point of the shape.
 */
function entryPath(projectId: string, fqn: string): string {
  const prefix = `${projectId}::`
  const tail = fqn.startsWith(prefix) ? fqn.slice(prefix.length) : fqn
  const [, type, id] = tail.split('/')
  return `/projects/${projectId}/knowledge/${type}/${id}`
}

async function openKnowledge(
  page: Page,
  projectId: string,
  entryFqn?: string,
): Promise<void> {
  await page.goto('/')
  await page.evaluate((t) => {
    localStorage.setItem('ai-council-token', t as string)
  }, token)
  const address = entryFqn
    ? entryPath(projectId, entryFqn)
    : `/projects/${projectId}/knowledge`
  await page.goto(address)
  await expect(page.getByPlaceholder(/search titles or tags/i)).toBeVisible({ timeout: 20_000 })
}

async function search(page: Page, text: string): Promise<void> {
  const box = page.getByPlaceholder(/search titles or tags/i)
  await box.fill(text)
  // The box debounces before it asks; nothing below waits on the request itself,
  // so every assertion after this uses its own `expect` with a timeout.
}

/**
 * Does this project render a branch picker? Asked of the API, with the SAME
 * predicate `BranchPicker` applies (`status !== 'deleted'`, and it hides itself
 * on an empty list) — the expectation comes from the opposite side of the seam
 * rather than from a belief about the stand.
 */
async function picksABranch(request: APIRequestContext, projectId: string): Promise<boolean> {
  const res = await request.get(`${API_BASE}/projects/${projectId}/branches`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok()) return false
  const branches = ((await res.json()).branches as { status: string }[] | undefined) ?? []
  return branches.some((b) => b.status !== 'deleted')
}

/**
 * The Knowledge page finished assembling — every claim about its GEOMETRY has to
 * wait for this, and one that does not is green for whichever layout it caught.
 *
 * Two things arrive after the route does, on separate queries:
 *   - the search, debounced, observable by the row that must VANISH;
 *   - the branch picker, which is the widest thing in the header and the last to
 *     land, and whose options decide the header's width.
 *
 * Measured 2026-09-08 on project 005945cd, the same page twice:
 *   immediately after fill()   1403 elements examined, 0 out of reach
 *   settled                     248 elements examined, 1 out of reach
 * The offender was the "Create" button at [1624, 1713] in a 1600px window. The
 * old wait here was on the page's own <h1>, visible in EVERY state including the
 * one before the query is sent — so this file reported green on the machine that
 * had the defect on screen, and the release gate caught it only by landing on
 * the other side of the race.
 */
async function settled(page: Page): Promise<void> {
  await expect(page.getByText(subject!.vanishes, { exact: false })).toHaveCount(0, {
    timeout: 15_000,
  })
  if (subject!.hasBranchPicker) {
    await expect(page.getByTestId('branch-picker')).toBeVisible({ timeout: 15_000 })
  }
}

/**
 * The subject the e2e gate planted, when it handed one over — nothing is discovered then.
 * Discovery asks every project on the stand up to nine queries, so its cost is the stand's; on
 * 2026-10-25 it ran out the 30 s this hook shares with the first test, one project before the
 * first that would have answered, and the gate read a timeout under that test's title.
 */
function plantedSubject(): Subject | null {
  const raw = process.env.KNOWLEDGE_SEARCH_SUBJECT
  if (!raw) return null
  const planted = JSON.parse(raw) as Partial<Subject>
  const missing = (['projectId', 'term', 'beyondSubstring', 'entryFqn', 'entryTitle', 'vanishes'] as const)
    .filter((key) => !planted[key])
  if (missing.length > 0) {
    throw new Error(`KNOWLEDGE_SEARCH_SUBJECT lacks ${missing.join(', ')}: ${raw}`)
  }
  return { ...(planted as Subject), explained: planted.explained ?? null, hasBranchPicker: false }
}

test.beforeAll(async ({ request }) => {
  token = await login(request)
  subject = plantedSubject() ?? (await findSubject(request))
  if (subject) subject.hasBranchPicker = await picksABranch(request, subject.projectId)
  console.log('subject:', JSON.stringify(subject) || skipReason)
})

test.describe('The knowledge page: the server answers the search, and an entry is a link', () => {
  test.beforeEach(() => {
    test.skip(subject === null, skipReason || 'no subject discovered')
  })

  test('a query the old substring filter could not answer returns rows', async ({ page }) => {
    await openKnowledge(page, subject!.projectId)

    // The control, and it is not decoration: without it a green run cannot tell
    // "the search narrowed correctly" from "the page never loaded any rows".
    const entries = page.getByTestId('knowledge-list')
    const vanishes = entries.getByText(subject!.vanishes, { exact: false })
    await expect(vanishes, 'the unfiltered list must show the control entry').toBeVisible({ timeout: 15_000 })

    await search(page, subject!.term)

    // Wait on the DISAPPEARANCE. The row this test is really about is in the
    // unfiltered listing as well, so waiting for it to appear is satisfied
    // before the debounced request is even sent — and the page below the
    // assertion is still the whole base.
    await expect(page.getByText(subject!.vanishes, { exact: false })).toHaveCount(0, {
      timeout: 15_000,
    })
    // Now the row whose title does NOT contain what was typed. A client-side
    // substring filter on this term returns the empty page it used to return,
    // so the pair discriminates in both directions.
    await expect(entries.getByText(subject!.beyondSubstring, { exact: false })).toBeVisible()
    await page.screenshot({ path: 'test-results/knowledge-search-expanded.png', fullPage: false })
    console.log(
      `examined: '${subject!.term}' reached "${subject!.beyondSubstring.slice(0, 80)}" — ` +
        'a title the typed string is absent from',
    )
  })

  test('an empty page says why, in the server’s words', async ({ page }) => {
    test.skip(subject!.explained === null, 'this base has no conjunction-emptied query')
    await openKnowledge(page, subject!.projectId)

    await search(page, subject!.explained!)

    const notice = page.getByTestId('search-notice')
    await expect(notice).toBeVisible({ timeout: 15_000 })
    // The words come from the server, so they are the words the filter REQUIRED —
    // not a second split of the phrase performed in the browser.
    for (const word of subject!.explained!.split(/\s+/)) {
      await expect(notice).toContainText(word)
    }
    await expect(notice).toContainText(/match(es)? at least one/i)
    await page.screenshot({ path: 'test-results/knowledge-search-notice.png', fullPage: false })

    // Dark theme, looked at rather than argued from. The notice uses only
    // semantic tokens, so it SHOULD inherit whatever the page does — but that is
    // an argument, and this base has already recorded one such argument being
    // carried for days without an observation behind it.
    //
    // Transitions are killed first: while a colour transition is in flight the
    // computed value is the INTERPOLATED one, and a capture taken mid-animation
    // shows a light foreground on an already-dark ground.
    await page.addStyleTag({
      content: '*,*::before,*::after{transition:none !important;animation:none !important}',
    })
    await page.evaluate(() => document.documentElement.classList.add('dark'))
    await expect(notice).toBeVisible()
    await page.screenshot({ path: 'test-results/knowledge-search-notice-dark.png' })
  })

  test('the notice is silent on a page nobody searched (control)', async ({ page }) => {
    await openKnowledge(page, subject!.projectId)
    await expect(page.getByTestId('search-notice')).toHaveCount(0)
  })

  test('nothing the search draws lands outside its clipping box', async ({ page }) => {
    await openKnowledge(page, subject!.projectId)
    await search(page, subject!.term)
    await settled(page)

    const report = await measureViewportOverflow(page)
    console.log(describeReport(report))
    expect(report.offenders, describeReport(report)).toHaveLength(0)
    // The frame beside the verdict: '0 out of reach' from an unnamed population
    // is indistinguishable from a page that never rendered.
    expect(report.examined, 'the page rendered nothing to examine').toBeGreaterThan(20)
  })

  test('a branch name wider than the window cannot widen the picker (control)', async ({
    page,
  }) => {
    // Without this the assertion above is a claim about ONE stand: a project whose
    // branches happen to be short is green on the broken tree too, and that is how
    // this file passed locally while the release gate went red. So the page is
    // DRIVEN into the state instead of hoping to find it.
    //
    // The branch list is handed to the page rather than found on the project: the
    // gate's own project has no branches (its checkout is not a git repository), and
    // looking through the stand for one that has is the cost this spec stopped paying
    // — a listing of 2 600 branches takes 18 s. A native <select> is sized by its
    // WIDEST option, selected or not, so one long name among ordinary ones is the
    // whole input. The rows carry what the picker reads, in the server's spelling
    // (`list_project_branches`, held by
    // tests/unit/test_release_gate/test_the_knowledge_search_leg_builds_its_own_subject.py).
    const longName = `feat/${'x'.repeat(400)}`
    const branchList = `/api/v1/projects/${subject!.projectId}/branches`
    await page.route(
      (url) => url.pathname === branchList,
      (route) =>
        route.fulfill({
          json: { branches: ['main', longName].map((name) => ({ name, status: 'active' })) },
        }),
    )
    await openKnowledge(page, subject!.projectId)
    await expect(page.getByTestId('branch-picker')).toBeVisible({ timeout: 15_000 })
    await expect(
      page.locator('[data-testid="branch-picker"] option', { hasText: longName }),
    ).toHaveCount(1)

    const probe = await page.evaluate(() => {
      const select = document.querySelector('[data-testid="branch-picker"]') as HTMLSelectElement

      // The pre-2026-09-08 component, rebuilt beside the real one and measured:
      // same options, same type scale, no width bound. Measuring THIS rather than
      // stripping classes off the live element is what keeps the control honest —
      // the header's own `flex-wrap` and `min-w-0` absorb a stripped bound and
      // report a clean page over a picker nobody had fixed. Measured 2026-09-08.
      const unbounded = select.cloneNode(true) as HTMLSelectElement
      unbounded.className = 'h-8 rounded-md border bg-background px-2 text-xs text-foreground'
      unbounded.style.position = 'absolute'
      unbounded.style.left = '-99999px'
      document.body.appendChild(unbounded)
      const intrinsic = unbounded.getBoundingClientRect().width
      unbounded.remove()

      return {
        intrinsic,
        actual: select.getBoundingClientRect().width,
        window: document.documentElement.clientWidth,
      }
    })

    // The positive control: if the injected name could not have blown the layout,
    // everything below is green for the wrong reason.
    expect(
      probe.intrinsic,
      'the injected branch name must be able to break the header, or this test proves ' +
        `nothing (unbounded ${probe.intrinsic}px in a ${probe.window}px window)`,
    ).toBeGreaterThan(probe.window)
    expect(
      probe.actual,
      'the picker must not take its width from a branch name: unbounded the same ' +
        `options render ${probe.intrinsic}px wide in a ${probe.window}px window`,
    ).toBeLessThan(probe.window / 2)

    // And the whole page with that name on it, because a bounded picker in a row
    // that still cannot wrap would strand a button all the same.
    const report = await measureViewportOverflow(page)
    console.log(`long branch name on screen — ${describeReport(report)}`)
    expect(report.offenders, describeReport(report)).toHaveLength(0)
  })

  test('an entry is a link: its address opens it, and opening one writes the address', async ({
    page,
  }) => {
    // A teammate receives an address, not a click. The panel must open the entry the address
    // names on a cold load, and the reverse must hold too: opening an entry has to put its
    // address in the bar, or there is nothing to copy. Neither can be proven below the browser
    // — the address is the browser's own state.
    const expectedPath = entryPath(subject!.projectId, subject!.entryFqn)
    await openKnowledge(page, subject!.projectId, subject!.entryFqn)

    const panel = page.getByTestId('knowledge-detail')
    await expect(panel).toBeVisible({ timeout: 20_000 })
    // The panel's OWN title is the h2 of its header; below it stands the author's markdown, which
    // commonly opens with an h1 repeating that title. Asking for ANY heading with that text matched
    // both and died on strict mode — while the entry had opened exactly as it should.
    await expect(
      panel.getByRole('heading', { level: 2, name: subject!.entryTitle, exact: false }).first(),
    ).toBeVisible()
    expect(new URL(page.url()).pathname).toBe(expectedPath)
    // The path carries the identity; nothing is percent-encoded into a query parameter.
    expect(new URL(page.url()).search).not.toContain('entry=')

    // Closing stops naming the entry: an address left behind would reopen a panel nobody wants.
    await panel.getByRole('button', { name: 'Close panel' }).click()
    await expect(panel).toHaveCount(0)
    await expect.poll(() => new URL(page.url()).pathname).toBe(
      `/projects/${subject!.projectId}/knowledge`,
    )

    // The other direction: a click puts the entry into the address.
    await page
      .getByRole('heading', { level: 3, name: subject!.entryTitle, exact: false })
      .click()
    await expect(panel).toBeVisible()
    await expect.poll(() => new URL(page.url()).pathname).toBe(expectedPath)
    await page.screenshot({ path: 'test-results/knowledge-entry-link.png' })
  })

  test('a link the server refuses says so instead of leaving an empty panel', async ({ page }) => {
    // The other half of sharing: a copied address may name an entry this reader cannot see (a
    // colleague's draft) or one that is gone. A bare column reads as "this entry has no content";
    // the server's own sentence has to reach the screen.
    const missingId = '00000000000000000000000000000000'
    await openKnowledge(
      page,
      subject!.projectId,
      `${subject!.projectId}::knowledge/note/${missingId}`,
    )

    const panel = page.getByTestId('knowledge-detail')
    await expect(panel).toBeVisible({ timeout: 20_000 })
    await expect(panel).toContainText(/could not be opened/i)
    await expect(panel).toContainText(/not found/i)
    await page.screenshot({ path: 'test-results/knowledge-entry-refused.png' })
  })
})
