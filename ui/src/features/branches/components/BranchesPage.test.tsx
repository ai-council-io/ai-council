import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { BranchesPage } from './BranchesPage'
import type { BranchItem, LastBranchSync, BranchOverlay, BranchSyncResult } from '../api/use-branches'
import { LostTrackOfPass } from '../lib/pass-follow'

const toastSuccess = vi.fn()
const toastError = vi.fn()
vi.mock('sonner', () => ({
  toast: {
    success: (m: string) => toastSuccess(m),
    error: (m: string) => toastError(m),
  },
}))

// `const`, not `let`: nothing reassigns it any more. The mutable form is a
// leftover from the test that switched projects to prove the review panel's
// disclosure key was project-scoped — that panel and its test moved to the
// Review page, where selection lives in the URL instead.
const currentProjectId = 'p-1'
vi.mock('react-router', () => ({ useParams: () => ({ id: currentProjectId }) }))

let branches: BranchItem[] = []
const syncMutate = vi.fn()
/** The last recorded pass (audit AF-204). `undefined` = the query has not answered yet. */
let lastSync: LastBranchSync | undefined

vi.mock('../api/use-branches', () => ({
  useBranches: () => ({ data: { branches }, isLoading: false }),
  useSyncBranches: () => ({ mutate: syncMutate, isPending: false }),
  useLastBranchSync: () => ({ data: lastSync }),
}))

vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => ({
    data: {
      id: 'p-1',
      repositories: [
        { id: 'repo-a', name: 'ai-council' },
        { id: 'repo-b', name: 'docs' },
      ],
    },
  }),
}))

function branch(over: Partial<BranchItem> = {}): BranchItem {
  return {
    repo_id: 'repo-a',
    name: 'feat/x',
    tip_sha: 'abc1234def5678',
    status: 'active',
    parent: 'stable',
    parent_inferred: true,
    is_default: false,
    is_base: false,
    tip_committed_at: '',
    overlay: overlay(),
    merge_request: 0,
    merge_unproven: false,
    ...over,
  }
}

function overlay(over: Partial<BranchOverlay> = {}): BranchOverlay {
  return {
    computed_from: 'abc1234def5678',
    tip: 'abc1234def5678',
    base_computed_from: 'base111',
    base_tip: 'base111',
    base_branch: 'stable',
    computed_at: '2026-08-19T10:00:00Z',
    is_base: 'false',
    reason: '',
    stale: 'false',
    ...over,
  }
}

function result(over: Partial<BranchSyncResult> = {}): BranchSyncResult {
  return {
    repos_synced: 1,
    branches_upserted: 45,
    edges_written: 44,
    marked_deleted: 0,
    refused: [],
    errors: [],
    still_running: false,
    overlays_ordered: 0,
    overlays_rebuilt: 0,
    nothing_to_sweep: false,
    overlays_deferred: 0,
    overlays_dormant: 0,
    overlays_inactive: 0,
    run_id: 'run-1',
    failed: false,
    failure: '',
    ...over,
  }
}

function renderPage(items: BranchItem[]) {
  branches = items
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <BranchesPage />
    </QueryClientProvider>,
  )
}

/** Fire the button and hand the mutation the result it should report. */
function clickReread(sync: BranchSyncResult) {
  syncMutate.mockImplementation((_v, opts) => opts.onSuccess(sync))
  fireEvent.click(screen.getAllByRole('button', { name: /re-read branches/i })[0])
}

beforeEach(() => {
  toastSuccess.mockClear()
  toastError.mockClear()
  syncMutate.mockReset()
  lastSync = undefined
})

describe('BranchesPage', () => {
  it('shows where a branch was cut from, and whether that is a guess', () => {
    // The one fact on this screen that exists nowhere in git: a branch does not
    // record its origin. Rendering the parent as plain text would present an
    // inference as knowledge (ADR-061 §7).
    renderPage([
      branch({ name: 'feat/guessed', parent_inferred: true }),
      branch({ name: 'feat/known', parent_inferred: false }),
    ])

    expect(screen.getByText('stable')).toBeInTheDocument()
    expect(screen.getByText('guessed')).toBeInTheDocument()
    expect(screen.getByText('recorded')).toBeInTheDocument()
  })

  it('lists a branch that has left the repository instead of dropping it', () => {
    // Deliberately unfiltered: someone is here to compare Council's picture
    // against the repository, and a filtered list cannot be compared.
    renderPage([branch({ name: 'feat/old', status: 'deleted' })])
    expect(screen.getByText('feat/old')).toBeInTheDocument()
    expect(screen.getByText('gone from the repo')).toBeInTheDocument()
  })

  it('keeps same-named branches of two repositories apart', () => {
    renderPage([
      branch({ repo_id: 'repo-a', name: 'main', parent: '' }),
      branch({ repo_id: 'repo-b', name: 'main', parent: '' }),
    ])
    expect(screen.getByText('ai-council')).toBeInTheDocument()
    expect(screen.getByText('docs')).toBeInTheDocument()
    expect(screen.getAllByText('main')).toHaveLength(2)
  })

  it('does not claim there are no branches when nothing was ever read', () => {
    // An empty answer is not the claim "there is nothing here" — the same
    // invariant the sweep enforces when it refuses an empty report.
    renderPage([])
    expect(screen.getByText(/has not read this project's repositories yet/i))
      .toBeInTheDocument()
    // And the way out is on the screen, not somewhere else.
    expect(screen.getAllByRole('button', { name: /re-read branches/i }).length)
      .toBeGreaterThan(0)
  })

  it('reports what the re-read did', () => {
    renderPage([branch()])
    clickReread(result())
    expect(toastSuccess).toHaveBeenCalledWith(
      expect.stringContaining('45 branches'),
    )
  })

  it('names a refusal instead of folding it into the counters', () => {
    // A refusal means the graph protected itself from an empty report. Shown as
    // a success with smaller numbers, it reads as "that repository has no
    // branches" — which is exactly the wrong conclusion.
    renderPage([branch()])
    clickReread(result({ repos_synced: 0, refused: ['docs: empty branch report'] }))
    expect(toastError).toHaveBeenCalledWith(
      expect.stringContaining('docs: empty branch report'),
    )
  })

  it('says a sweep is still going rather than reporting final counters', () => {
    renderPage([branch()])
    clickReread(result({ branches_upserted: 0, still_running: true }))
    expect(toastSuccess).toHaveBeenCalledWith(expect.stringMatching(/still running/i))
  })

  it('a pass the page lost track of is not reported as a re-read that failed', () => {
    // The pass goes on in Council; "could not re-read" would send the reader to find a
    // fault in a pass that is working.
    renderPage([branch()])
    syncMutate.mockImplementation((_v, opts) =>
      opts.onError(new LostTrackOfPass(new Error('API gateway is starting up'))),
    )
    fireEvent.click(screen.getAllByRole('button', { name: /re-read branches/i })[0])
    expect(toastError).toHaveBeenCalledWith(
      expect.stringMatching(/^Lost track of the branch pass: API gateway is starting up/),
    )
  })

  it('a pass that did not start names the cause — the control', () => {
    renderPage([branch()])
    syncMutate.mockImplementation((_v, opts) => opts.onError(new Error('orchestrator is unavailable')))
    fireEvent.click(screen.getAllByRole('button', { name: /re-read branches/i })[0])
    expect(toastError).toHaveBeenCalledWith(
      'The branch pass did not run: orchestrator is unavailable.',
    )
  })
})

describe('a merge request opened from a fork', () => {
  it('says the line is the head of a merge request, not a branch of the repository', () => {
    // ADR-181: `pull/53258` means something only to someone who knows the forge's refs.
    renderPage([
      branch({ name: 'main', is_default: true, is_base: true, parent: '' }),
      branch({ name: 'pull/53258', parent: 'main', parent_inferred: false, merge_request: 53258 }),
    ])

    expect(screen.getByText('!53258 from a fork')).toBeInTheDocument()
  })

  it('marks no ordinary branch — the control', () => {
    renderPage([branch({ name: 'feat/x', parent: 'main' })])

    expect(screen.queryByText(/from a fork/)).not.toBeInTheDocument()
  })
})

describe('the analysed base', () => {
  it('names the default branch', () => {
    renderPage([branch({ name: 'stable', is_default: true, is_base: true })])

    expect(screen.getByText('default')).toBeInTheDocument()
  })

  it('says nothing extra when the base IS the default', () => {
    // The ordinary case. Badging it would train the eye to skip the badge that
    // matters — the same reason `active` gets no status badge.
    renderPage([branch({ name: 'stable', is_default: true, is_base: true })])

    expect(screen.queryByText('analysed base')).not.toBeInTheDocument()
  })

  it('flags a base that is NOT the default', () => {
    // A `local` project whose checkout sits on a feature branch: everything on
    // this screen is then measured from a branch nobody here chose, and an
    // admin has no other way to find that out (ADR-061 B4.5).
    renderPage([
      branch({ name: 'stable', is_default: true, is_base: false }),
      branch({ name: 'feat/x', is_default: false, is_base: true }),
    ])

    expect(screen.getByText('analysed base')).toBeInTheDocument()
  })
})

describe('overlay freshness', () => {
  it('marks a branch whose base moved, and says which side', async () => {
    // The case that was invisible until AF-66: the branch never moved, the base did.
    renderPage([
      branch({
        name: 'feat/x',
        overlay: overlay({
          stale: 'true',
          reason: 'base_moved',
          base_computed_from: 'base111aaa',
          base_branch: 'main',
        }),
      }),
    ])

    const badge = await screen.findByText('behind base')
    // The commit it was measured against, short-form: "which side moved" is only actionable
    // next to "from what".
    expect(badge.getAttribute('title')).toContain('base111')
    expect(badge.getAttribute('title')).toContain('main')
  })

  it('says nothing about a current overlay', async () => {
    // A badge on every row is a badge nobody reads.
    renderPage([branch({ name: 'feat/fresh' })])

    await screen.findByText('feat/fresh')
    expect(screen.queryByText('behind base')).toBeNull()
    expect(screen.queryByText('not analysed')).toBeNull()
  })

  it('says nothing about a branch that has left the repository', async () => {
    // Its overlay is torn down on purpose (ADR-061 §12) and will never be rebuilt, so
    // "not analysed" there describes the design, not a lag.
    renderPage([
      branch({
        name: 'feat/gone',
        status: 'deleted',
        overlay: overlay({ stale: 'true', reason: 'never_computed', computed_from: '' }),
      }),
    ])

    await screen.findByText('feat/gone')
    expect(screen.queryByText('not analysed')).toBeNull()
  })

  it('marks a branch whose ANALYSIS moved, not its commits', async () => {
    // The third staleness axis (OVERLAY_RECIPE): both commits stand still and the
    // overlay is still stale, because today's code would not build the same one.
    // It reached the screen with no wording at all — the lookup missed, the badge
    // was dropped, and the row read exactly like a current branch.
    //
    // Armed rather than firing, and the distinction is measured: all 232 branches
    // carrying a watermark store no recipe, so they answer this the moment
    // graph-service restarts onto this code. The process serving today predates
    // it and still answers on the two commit axes only.
    renderPage([
      branch({
        name: 'feat/recipe',
        overlay: overlay({ stale: 'true', reason: 'recipe_changed' }),
      }),
    ])

    const badge = await screen.findByText('behind analysis')
    expect(badge.getAttribute('title')).toMatch(/earlier version of the analysis/i)
  })

  it('says an unrecognised reason is unrecognised, never says nothing', async () => {
    // graph-service and ui are separate images: the server can answer with a reason
    // this bundle has never heard of. Silence there is the same lie as above, and
    // the build-time gate cannot see it — it reads THIS tree, not the running peer.
    renderPage([
      branch({
        name: 'feat/future',
        overlay: overlay({ stale: 'true', reason: 'moon_phase_changed' }),
      }),
    ])

    const badge = await screen.findByText('stale')
    // The raw reason travels: whoever hits this needs the word to search for.
    expect(badge.getAttribute('title')).toContain('moon_phase_changed')
  })

  it('still says nothing when the overlay is current — the control', async () => {
    // Without this, a fallback that badged EVERY row would satisfy both tests above
    // while destroying the one property the badge has: that it is rare.
    renderPage([branch({ name: 'feat/ok', overlay: overlay({ stale: 'false' }) })])

    await screen.findByText('feat/ok')
    expect(screen.queryByText('stale')).toBeNull()
    expect(screen.queryByText('behind analysis')).toBeNull()
  })
})

describe('the last automatic refresh', () => {
  it('says when the schedule last swept, without anybody pressing anything', () => {
    // Audit AF-204. These counters used to exist only as the answer to the
    // button, so "how fresh is this project" could be answered only by
    // refreshing it — which is the question.
    lastSync = {
      found: true,
      trigger: 'sweep',
      overlays_ordered: 90,
      overlays_rebuilt: 5,
      overlays_deferred: 84,
      overlays_dormant: 690,
      overlays_inactive: 5,
      finished_at: new Date(Date.now() - 20 * 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    const line = screen.getByText(/Scheduled refresh/)
    expect(line.textContent).toContain('20 minutes ago')
    // Five rebuilt out of ninety must not read as "five branches lag" — and it must not
    // read as "ninety rebuilt" either, which is what one number for both said (AF-256).
    expect(line.textContent).toContain('5 of 90 branches rebuilt')
    expect(line.textContent).toContain('84 queued for the next pass')
    expect(line.textContent).toContain('690 left dormant')
    // Lines of work that ended are left out of the queue on purpose, and said so: five
    // merged branches heading every pass is what held northwind at "0 of 5" for days.
    expect(line.textContent).toContain('5 not queued: merged or never pushed')
  })

  it('says nothing about left-out lines when the queue left none out — the control', () => {
    lastSync = {
      found: true,
      trigger: 'sweep',
      overlays_ordered: 3,
      overlays_rebuilt: 3,
      overlays_inactive: 0,
      finished_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    const line = screen.getByText(/Scheduled refresh/)
    expect(line.textContent).toContain('3 branches rebuilt')
    expect(line.textContent).not.toContain('not queued')
  })

  it("keeps a human's click apart from the schedule", () => {
    lastSync = {
      found: true,
      trigger: 'manual',
      overlays_ordered: 1,
      overlays_rebuilt: 1,
      finished_at: new Date(Date.now() - 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    expect(screen.getByText(/Refreshed by hand/)).toBeTruthy()
  })

  it('names each problem of the last pass, not only how many there were', () => {
    // Defect E (2026-09-23): a pass that could not read a repository's forge says so in its
    // errors now, and this line printed only "· 1 problem" — the sentence a person acts on
    // (which repository, which forge, git's own words) lived on Admin → Branch Sweeps, a page
    // this reader is not on. And a refusal (the graph protecting itself from an empty report)
    // was not counted here at all, although the button's toast names it: one rule, both places.
    const unread =
      'Reading the branches of git_test2 from its forge failed: git ls-remote failed: ' +
      'repository not found — this pass swept its branches as Council last read them'
    const refused = 'api: the graph refused an empty branch report'
    lastSync = {
      found: true,
      trigger: 'sweep',
      errors: [unread],
      refused: [refused],
      finished_at: new Date(Date.now() - 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    expect(screen.getByText(/2 problems/)).toBeTruthy()
    const list = screen.getByRole('list', { name: /problems of the last refresh/i })
    expect(list.textContent).toContain(unread)
    expect(list.textContent).toContain(refused)
  })

  it('draws no problem list for a pass that had none — the control', () => {
    lastSync = {
      found: true,
      trigger: 'sweep',
      errors: [],
      refused: [],
      finished_at: new Date(Date.now() - 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    expect(screen.queryByText(/problem/)).toBeNull()
    expect(screen.queryByRole('list', { name: /problems of the last refresh/i })).toBeNull()
  })

  it('does not let a never-swept project look freshly swept', () => {
    // The control. Leaving the line out entirely when there is no row would
    // make "never" indistinguishable from "a minute ago".
    lastSync = { found: false }

    renderPage([branch({ name: 'main', is_default: true })])

    expect(screen.getByText(/No automatic refresh recorded yet/)).toBeTruthy()
  })
})

describe('what a pass ordered versus what it finished (audit AF-256)', () => {
  it('says "N of M" when rebuilds went missing', () => {
    // The gap is the signal. A rebuild that failed is in `errors`, but one dropped by the
    // planner or whose branch vanished raises nothing — so without both numbers a pass that
    // completed five of ninety reads exactly like a pass that had five to do.
    lastSync = {
      found: true,
      trigger: 'sweep',
      overlays_ordered: 90,
      overlays_rebuilt: 5,
      finished_at: new Date(Date.now() - 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    expect(screen.getByText(/Scheduled refresh/).textContent).toContain(
      '5 of 90 branches rebuilt',
    )
  })

  it('says the plain count when every ordered rebuild finished', () => {
    lastSync = {
      found: true,
      trigger: 'sweep',
      overlays_ordered: 3,
      overlays_rebuilt: 3,
      finished_at: new Date(Date.now() - 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    const text = screen.getByText(/Scheduled refresh/).textContent ?? ''
    expect(text).toContain('3 branches rebuilt')
    expect(text).not.toContain('of 3')
  })
})

describe('a pass that had nothing to sweep (audit AF-255)', () => {
  it('does not claim nothing needed rebuilding', () => {
    // The two are different facts: one sweep read the repositories and found them current,
    // the other never read anything because there are no repositories. On the live install
    // this case filled the journal's error list 196 times, which is what made it worth
    // separating in the first place.
    lastSync = {
      found: true,
      trigger: 'sweep',
      nothing_to_sweep: true,
      finished_at: new Date(Date.now() - 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    const text = screen.getByText(/Scheduled refresh/).textContent ?? ''
    expect(text).toContain('nothing to sweep')
    expect(text).not.toContain('nothing needed rebuilding')
  })

  it('still says "nothing needed rebuilding" for a sweep that found everything current', () => {
    lastSync = {
      found: true,
      trigger: 'sweep',
      nothing_to_sweep: false,
      finished_at: new Date(Date.now() - 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    expect(screen.getByText(/Scheduled refresh/).textContent).toContain(
      'nothing needed rebuilding',
    )
  })
})



describe('what a pass repaired (ADR-167, ADR-168)', () => {
  it('names the repairs beside the overlay line, and keeps the overlay claim', () => {
    // The client's case: a pass that re-admitted the anchors a false deletion had hidden, on a
    // project whose overlays were all current. Both facts are true, and neither replaces the other.
    lastSync = {
      found: true,
      trigger: 'sweep',
      anchors_readmitted: 20,
      anchors_undecided: 0,
      deletions_deferred: 138,
      content_merges_unchecked: 0,
      finished_at: new Date(Date.now() - 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    const text = screen.getByText(/Scheduled refresh/).textContent ?? ''
    expect(text).toContain('nothing needed rebuilding')
    expect(text).toContain('20 hidden knowledge anchors restored')
    expect(text).toContain('138 branches not marked gone')
    expect(text).not.toContain('merge check')
  })

  it('says nothing about repairs a pass did not measure', () => {
    // A row from before migration 067: no counter, and no sentence claiming zero.
    lastSync = {
      found: true,
      trigger: 'sweep',
      anchors_readmitted: null,
      finished_at: new Date(Date.now() - 60_000).toISOString(),
    }

    renderPage([branch({ name: 'main', is_default: true })])

    const text = screen.getByText(/Scheduled refresh/).textContent ?? ''
    expect(text).not.toContain('anchor')
    expect(text).toContain('nothing needed rebuilding')
  })
})

describe('a merge Council cannot prove', () => {
  it('says the tip is in the default branch and why that proves nothing', () => {
    // ADR-061 amendment 2026-10-28: the tip is in the default, and no own work was ever seen.
    renderPage([
      branch({ name: 'main', is_default: true, is_base: true, parent: '' }),
      branch({ name: 'feat/late', parent: 'main', merge_unproven: true }),
    ])

    const mark = screen.getByText('merge unproven')
    expect(mark).toBeInTheDocument()
    expect(mark.getAttribute('title')).toMatch(/cannot tell a fast-forward merge from a branch with no work/)
    expect(mark.getAttribute('title')).toMatch(/move_to_current_branch/)
  })

  it('marks no branch whose merge is settled — the control', () => {
    renderPage([branch({ name: 'feat/x', parent: 'main' })])

    expect(screen.queryByText('merge unproven')).not.toBeInTheDocument()
  })
})

describe('a narrow row', () => {
  it('wraps its badges under the name instead of squeezing the name away', () => {
    // At 390 px a branch with two badges kept its badges and lost its name: the name is the one
    // flex child allowed to shrink, so every badge beside it took its width. jsdom lays nothing
    // out — the geometry is measured in a browser; this pins the shape that makes it hold.
    renderPage([
      branch({ name: 'main', is_default: true, is_base: true, parent: '' }),
      branch({ name: 'feat/late', parent: 'main', merge_unproven: true }),
    ])

    const name = screen.getByTitle('feat/late')
    const group = name.parentElement as HTMLElement
    expect(group.className).toMatch(/\bflex-wrap\b/)
    expect(group.className).toMatch(/\bmin-w-0\b/)
    expect(group).toContainElement(screen.getByText('merge unproven'))
  })
})
