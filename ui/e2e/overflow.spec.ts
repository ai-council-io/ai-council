import { test, expect, type Page, type APIRequestContext } from '@playwright/test'
import { measureViewportOverflow, describeReport } from './lib/viewport-overflow'

// --------------------------------------------------------------------------- #
// Drawn where nobody can reach it (AF-303).                                   #
//                                                                             #
// 2026-08-20, in Chrome: clicking a node on either graph page opened the      #
// detail panel at left=1916 in a 1916px window. The panel was OPEN and        #
// CORRECT — the right links in the DOM, 320px of honest width — and clipped   #
// away by `body { overflow-x: hidden }`. Nobody ever saw it.                  #
//                                                                             #
// It survived everything this project checks a UI with: vitest (jsdom does no #
// layout), tsc, pnpm build, and "the DOM contains the right text" — which the #
// ui-changes-must-be-verified-visually-in-chrome convention already calls a   #
// smoke rather than a check, for exactly this reason. A human with            #
// getBoundingClientRect found it. The same class had already cost an incident #
// on 2026-07-05, so this is the second, not the unlucky first.                #
//                                                                             #
// The subject is DISCOVERED, not listed: the first project whose package      #
// graph is non-empty, and the first node in it. A hand-written project id     #
// would rot on the next stand, and a spec that skips because its fixture      #
// vanished proves nothing about the product.                                  #
// --------------------------------------------------------------------------- #

const API_BASE = process.env.SMOKE_API_BASE || 'http://localhost:8000/api/v1'
const ADMIN_EMAIL = process.env.SMOKE_ADMIN_EMAIL || 'admin@ai-council.local'
const ADMIN_PASSWORD = process.env.SMOKE_ADMIN_PASSWORD || 'admin'


interface GraphSubject {
  projectId: string
  fqn: string
}

let token = ''
let subject: GraphSubject | null = null
/** Why there is no subject, said out loud — an undeclared skip hides a broken stand. */
let skipReason = ''

async function login(request: APIRequestContext): Promise<string> {
  const res = await request.post(`${API_BASE}/auth/login`, {
    data: { email: ADMIN_EMAIL, password: ADMIN_PASSWORD },
  })
  if (!res.ok()) throw new Error(`login failed: ${res.status()} ${await res.text()}`)
  return (await res.json()).access_token
}

async function firstNodeOf(
  request: APIRequestContext,
  projectId: string,
): Promise<string | null> {
  const graph = await request.get(`${API_BASE}/projects/${projectId}/graph?level=package`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!graph.ok()) return null
  const nodes = (await graph.json()).nodes ?? []
  return nodes.length > 0 && nodes[0].fqn ? nodes[0].fqn : null
}

async function findGraphSubject(request: APIRequestContext): Promise<GraphSubject | null> {
  // Handed a project by the gate, measure THAT one — the same graph the API
  // assertions just measured. Discovery is for a run started by hand.
  const given = process.env.OVERFLOW_PROJECT_ID
  if (given) {
    const fqn = await firstNodeOf(request, given)
    if (fqn) return { projectId: given, fqn }
    skipReason = `the project handed over (${given}) has no package graph to click`
    return null
  }
  const headers = { Authorization: `Bearer ${token}` }
  const listed = await request.get(`${API_BASE}/projects`, { headers })
  if (!listed.ok()) throw new Error(`projects listing failed: ${listed.status()}`)
  const body = await listed.json()
  const projects = body.projects ?? body
  for (const project of projects) {
    const graph = await request.get(`${API_BASE}/projects/${project.id}/graph?level=package`, {
      headers,
    })
    if (!graph.ok()) continue
    const nodes = (await graph.json()).nodes ?? []
    if (nodes.length > 0 && nodes[0].fqn) {
      return { projectId: project.id, fqn: nodes[0].fqn }
    }
  }
  return null
}

async function signIn(page: Page): Promise<void> {
  await page.goto('/')
  await page.evaluate((t) => {
    localStorage.setItem('ai-council-token', t as string)
  }, token)
}

/** The focused node is centred by GraphCanvas, so the centre of the canvas IS a node. */
async function openTheNodePanel(page: Page, { withoutGuard = false } = {}) {
  await signIn(page)
  await page.goto(
    `/projects/${subject!.projectId}/graph?start_fqn=${encodeURIComponent(subject!.fqn)}`,
  )
  // GraphCanvas calls `cy.center(target)` on the focused node, so the centre of the
  // cytoscape canvas IS that node — no coordinate guessing, and no dependence on which
  // layout ran. Raw mouse events, because cytoscape's `layer0-selectbox` overlay sits on
  // top and Playwright's actionability check refuses to click through it.
  //
  // The click is RETRIED, and that is not defensive padding — it is measured. `canvas`
  // attaches before cytoscape has laid anything out, and `cy.center(target)` is bound to
  // `layoutstop`, so a single click races the centring. Measured 2026-08-27 against the
  // live stand, same subject each time (76-node ego graph):
  //
  //   one click, no settle    5 of 6 opened      <- the gate saw the sixth
  //   one click, 4s settle    4 of 4 opened
  //   retried (this code)     6 of 6 opened
  //
  // A fixed sleep would trade the flake for a slower flake; the observable condition is
  // "a node panel is open", so that is what is waited for. Opening the panel is the
  // INSTRUMENT here — the subject is the geometry once it is open — and an instrument
  // allowed to fail silently would make green mean nothing.
  const canvas = page.locator('canvas').last()
  await expect(canvas).toBeAttached({ timeout: 30_000 })
  // The graph is DRAWN before it is clicked, as it is for a person: cytoscape has sized the
  // wrapper around its canvases to the column it found. A click that lands earlier opens the
  // panel into a page no user reaches — cytoscape then draws itself into the narrower column.
  await page.waitForFunction(
    () => {
      const drawn = document.querySelector('canvas') as HTMLCanvasElement | null
      const column = drawn?.closest('div.flex-1')
      if (!drawn || !column) return false
      const width = column.getBoundingClientRect().width
      return width > 0 && Math.abs(Number.parseFloat(drawn.style.width) - width) <= 1
    },
    undefined,
    { timeout: 30_000 },
  )

  // Without the guard, BEFORE the panel opens — the only order that reproduces the
  // pre-2026-08-20 tree. That tree never had `min-w-0`: the column could not shrink below the
  // width cytoscape had drawn it at (its wrapper carries that width in px), so the panel was
  // shoved out and cytoscape, seeing no resize, never redrew. Taking the guard off AFTER the
  // panel opens races cytoscape instead: the column has already narrowed, cytoscape redraws
  // into it a moment later, and from then on nothing is stranded. Measured 2026-09-22 against
  // the live stand: that order went red on a working probe in 4 of 8 runs (wrapper 1376px vs
  // 1696px). This order is what the knob below uses too, so the red it gives is not a coin toss.
  //
  // The guard is found FROM THE CANVAS, not by position: three elements in this shell carry
  // `min-w-0 flex-1` and the first is the page column, not the graph. Stripping the wrong one
  // would leave the control proving nothing while still passing.
  //
  // The knob that turns this spec — and the gate leg that runs it — RED, named here because a
  // check nobody has seen fail is a claim:
  //   OVERFLOW_LEAVE_GUARD_OFF=1 ./node_modules/.bin/playwright test --project=overflow
  if (withoutGuard || process.env.OVERFLOW_LEAVE_GUARD_OFF) {
    const stripped = await page.evaluate(() => {
      const el = document.querySelector('canvas')?.closest('div.min-w-0.flex-1')
      el?.classList.remove('min-w-0')
      return !!el
    })
    expect(stripped, 'the guard must be found before it can be taken away').toBe(true)
  }
  const panel = page.getByTestId('node-detail-panel')
  let opened = false
  for (let attempt = 0; attempt < 20 && !opened; attempt += 1) {
    const box = await canvas.boundingBox()
    expect(box, 'the graph canvas must have a box before it can be clicked').not.toBeNull()
    await page.mouse.click(box!.x + box!.width / 2, box!.y + box!.height / 2)
    try {
      await expect(panel).toBeAttached({ timeout: 1_000 })
      opened = true
    } catch {
      // Clicking the centre while the panel is already open TOGGLES it shut, so a miss
      // and a close look the same from here. Re-clicking is correct for both.
      await page.waitForTimeout(500)
    }
  }
  // The marker `INSTRUMENT:` is read by scripts/internal/browser-overflow-leg.sh, which
  // must not report "something is drawn outside its clipping box" for a run that never
  // measured any geometry. A refusal that names the wrong cause sends the next reader to
  // fix what is not broken (knowledge/note/ce6da51e, rule 2).
  expect(
    opened,
    'INSTRUMENT: no node panel could be opened after 20 clicks on the canvas centre — ' +
      'screen geometry is UNVERIFIED, and this says nothing about the layout',
  ).toBe(true)

  return panel
}

test.describe('Nothing is drawn out of reach', () => {
  test.beforeAll(async ({ request }) => {
    try {
      token = await login(request)
      subject = await findGraphSubject(request)
      if (!subject) skipReason = 'no project on this stand has a non-empty package graph'
    } catch (err) {
      skipReason = `could not reach the API: ${(err as Error).message}`
    }
  })

  test.beforeEach(() => {
    test.skip(!subject, skipReason || 'no graph subject')
  })

  // The project graph with nothing focused — what `/graph` draws since ADR-114
  // removed the C4 page that used to answer this address. The subject is known to
  // have a non-empty package graph, so the canvas is the thing to wait for.
  test('the whole-project graph keeps everything inside its clipping box', async ({ page }) => {
    await signIn(page)
    await page.goto(`/projects/${subject!.projectId}/graph`)
    await expect(page.locator('canvas').last()).toBeAttached({ timeout: 30_000 })
    await expect(page.getByText('Level:')).toBeVisible({ timeout: 30_000 })
    const report = await measureViewportOverflow(page)
    console.info(`project graph — ${describeReport(report)}`)
    expect(
      report.examined,
      'a page that rendered nothing cannot vouch for anything',
    ).toBeGreaterThan(50)
    expect(report.offenders, describeReport(report)).toEqual([])
  })

  test('the open node panel is inside the window', async ({ page }) => {
    await openTheNodePanel(page)
    const report = await measureViewportOverflow(page)
    console.info(`node panel open — ${describeReport(report)}`)
    expect(report.examined).toBeGreaterThan(50)
    expect(report.offenders, describeReport(report)).toEqual([])
  })

  test('the probe fires when the layout guard is taken away (control)', async ({ page }) => {
    // The mutation is the pre-2026-08-20 tree, reproduced in the live page rather than by
    // rebuilding the image: the same page and the same click as the test above, with only
    // `min-w-0` taken off before the panel opens. Without this control the two assertions
    // above are a claim, not a check.
    const panel = await openTheNodePanel(page, { withoutGuard: true })
    await expect(panel).toBeAttached()

    const broken = await measureViewportOverflow(page)
    console.info(`guard removed — ${describeReport(broken)}`)
    expect(
      broken.offenders.length,
      `removing min-w-0 must strand something: ${describeReport(broken)}`,
    ).toBeGreaterThan(0)
    expect(
      broken.offenders.map((o) => o.element).join(' '),
      `the stranded element must be the panel: ${describeReport(broken)}`,
    ).toContain('node-detail-panel')
  })
})
