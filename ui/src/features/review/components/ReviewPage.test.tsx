import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useEffect } from 'react'
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import type { ReviewedLine } from '../api/use-review-queue'
import type { ReviewCoverage, ReviewFinding } from '../api/use-review-state'
import { ReviewPage } from './ReviewPage'

/**
 * The queue screen, and the three absences it must never round to zero.
 *
 * Every test below is an input where "say the honest thing" and "print the
 * clean-sounding number" answer differently:
 *
 *     empty queue        nobody has looked  ≠  nothing was found
 *     lines_total null   not counted        ≠  the project has no branches
 *     no rules bound     could not find     ≠  found nothing
 *
 * The controls are load-bearing rather than decoration: a screen that printed
 * the honest sentence unconditionally would satisfy the first half of each pair
 * perfectly, and would be just as wrong.
 */

const mockQueue = vi.fn()
const mockState = vi.fn()
const mockBranches = vi.fn()
const mockSync = vi.fn()
const mockProject = vi.fn()
const mockActivity = vi.fn()

vi.mock('../api/use-review-queue', () => ({
  useReviewQueue: (...args: unknown[]) => mockQueue(...args),
}))
vi.mock('../api/use-review-state', () => ({
  useReviewState: (...args: unknown[]) => mockState(...args),
}))
vi.mock('@/features/branches/api/use-branches', () => ({
  useBranches: (...args: unknown[]) => mockBranches(...args),
  // The branch pass a review may run to make its line reviewable. The control's own
  // tests drive it; this file asks only whether the panel lets a press run it.
  useSyncBranches: (...args: unknown[]) => mockSync(...args),
  // What the last pass reported, drawn beside a refusal a pass repairs. Nothing recorded.
  useLastBranchSync: () => ({ data: undefined }),
}))
vi.mock('@/features/projects/api/use-project', () => ({
  useProject: (...args: unknown[]) => mockProject(...args),
}))
// Which lines have a review going or requested (ADR-184). The hook is the input; how the list
// keys it is the real `activityByLine`, so a card and the listing cannot be joined by a second
// spelling of the key.
vi.mock('../api/use-review-activity', async () => {
  const actual = await vi.importActual<typeof import('../api/use-review-activity')>(
    '../api/use-review-activity',
  )
  return { ...actual, useReviewActivity: (...args: unknown[]) => mockActivity(...args) }
})
// The one HTTP boundary the line panel's run control crosses. Everything else the
// page reads is mocked above, so a request that reaches here is the control's own.
vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}))
// Grants are the input here, not the subject: every grant is held, so a disabled
// control can only mean the state under test.
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => () => true,
}))
// The "Review a branch" entry drives a whole run through real hooks in its own
// file. What THIS file owns is the seam between it and the queue: the key an
// address and a row are joined by. So the entry is a stub that asks the page's
// two questions with a known address.
let entryMounts = 0
vi.mock('./ReviewBranchEntry', () => ({
  ReviewBranchEntry: ({
    isReviewed,
    onOpen,
  }: {
    isReviewed: (a: { repoId: string; branch: string }) => boolean
    onOpen: (a: { repoId: string; branch: string }) => void
  }) => {
    // Counts MOUNTS, not renders: what the entry holds (a chosen repository, a
    // typed branch, a run) belongs to one project and must not survive into another.
    useEffect(() => {
      entryMounts += 1
    }, [])
    return (
      <div>
        <span>{isReviewed({ repoId: 'repo', branch: 'feat/y' }) ? 'entry: listed' : 'entry: not listed'}</span>
        <button type="button" onClick={() => onOpen({ repoId: 'repo', branch: 'feat/y' })}>
          entry: open
        </button>
      </div>
    )
  },
}))

function coverage(overrides: Partial<ReviewCoverage> = {}): ReviewCoverage {
  return {
    selected: 4,
    reused: 0,
    checked: 4,
    failed: 0,
    waived: 0,
    verdict: 'covered',
    reasons: {},
    rate: 1,
    rule_reach: { with_rules: 4, without_rules: 0, unknown: 0, entity_rules_could_not_bind: 0 },
    unmeasurable_reason: '',
    reviewed_sha: '',
    reviewer_model: '',
    answered_by: {},
    rechecked_because: { 'no stored result for this file': 4 },
    ...overrides,
  }
}

function line(overrides: Partial<ReviewedLine> = {}): ReviewedLine {
  return {
    repo_id: 'repo',
    branch: 'feat/x',
    coverage: coverage(),
    finding_count: 0,
    by_severity: {},
    updated_at: '2026-09-02T10:00:00Z',
    dismissed_count: 0,
    ...overrides,
  }
}

function show(queue: {
  lines?: ReviewedLine[]
  lines_total?: number | null
  unavailable_reason?: string
} | undefined, extra: { isLoading?: boolean; error?: unknown; url?: string } = {}) {
  mockQueue.mockReturnValue({
    data: queue && {
      lines: queue.lines ?? [],
      lines_total: queue.lines_total ?? null,
      unavailable_reason: queue.unavailable_reason ?? '',
    },
    isLoading: extra.isLoading ?? false,
    error: extra.error ?? null,
  })
  render(
    // A real route, not a bare router: `useParams` returns `{}` outside a
    // matched `<Route>`, so the page would read an empty project id and every
    // assertion about what it asked for would be about the harness.
    //
    // And a real QueryClient, because the panel's run control uses one. The two
    // hooks above are mocked to keep these tests about URL-driven selection, but
    // mocking the control away too would let this file pass over a page that
    // cannot mount in production — which is what the app shell actually
    // provides.
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[extra.url ?? '/projects/p1/review']}>
        <Routes>
          <Route
            path="/projects/:id/review"
            element={
              <>
                <ReviewPage />
                <LocationProbe />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

/** The address as the router holds it — where the page keeps its selection and filters. */
function LocationProbe() {
  const { search } = useLocation()
  return <span data-testid="location" hidden>{search}</span>
}

function searchParams(): URLSearchParams {
  return new URLSearchParams(screen.getByTestId('location').textContent ?? '')
}

beforeEach(() => {
  mockQueue.mockReset()
  mockState.mockReset()
  mockBranches.mockReset()
  mockState.mockReturnValue({ data: undefined, isLoading: false, error: null })
  // The default is the honest one: no listing read yet. A default carrying
  // branches would make every test below assert against a base the harness
  // supplied rather than one the screen resolved.
  mockBranches.mockReturnValue({ data: undefined, isLoading: false, error: null })
  mockSync.mockReturnValue({
    mutate: vi.fn(), reset: vi.fn(), isPending: false, error: null, data: undefined,
  })
  // No project read yet — what every test above was written against.
  mockProject.mockReset()
  mockProject.mockReturnValue({ data: undefined })
  mockActivity.mockReset()
  mockActivity.mockReturnValue({ data: undefined })
  vi.mocked(apiClient.post).mockReset()
  vi.mocked(apiClient.get).mockReset()
  entryMounts = 0
})

/** A project whose one repository sits on a forge the viewer can ask. */
function withForgeRepository(watchSince: string | null = null) {
  mockProject.mockReturnValue({
    data: {
      id: 'p1', owner_id: 'u', mr_watch_enabled_at: watchSince,
      repositories: [{ id: 'repo', name: 'service', provider: 'gitlab', provider_repo_id: '90' }],
    },
  })
}

/**
 * A merge request as the gateway answers it. From the repository itself unless told
 * otherwise, and then — as forge-service writes it — its line IS its source branch.
 */
function openMergeRequest(overrides: Record<string, unknown> = {}) {
  const source = (overrides.source_branch as string | undefined) ?? 'feat/x'
  return {
    provider_mr_id: '10', number: 10, title: 'Report export helper', source_branch: source,
    target_branch: 'main', web_url: 'https://forge.example/mr/10', head_sha: 'abc',
    line: source, source_is_fork: false, source_repository: '',
    ...overrides,
  }
}

/** The forge's answers, by URL: its open merge requests, and a journal holding nothing. */
function forgeAnswers(mergeRequests: unknown[] | Error, { capped = false } = {}) {
  vi.mocked(apiClient.get).mockImplementation(async (url: string) => {
    if (url.endsWith('/open-merge-requests')) {
      if (mergeRequests instanceof Error) throw mergeRequests
      return { data: { merge_requests: mergeRequests, capped } }
    }
    if (url.endsWith('/review-comments')) return { data: { published: [] } }
    throw new Error(`not part of this test: GET ${url}`)
  })
}

describe('an empty list is a fact, never a clean bill', () => {
  it('says nobody has looked rather than reporting no findings', () => {
    show({ lines: [], lines_total: 47 })

    expect(screen.getByText(/No branch has been reviewed yet/)).toBeInTheDocument()
    expect(screen.getByText(/nobody has looked — not that the code is clean/)).toBeInTheDocument()
    // The denominator is what stops "nothing reviewed" reading as "nothing here".
    expect(screen.getByText('47')).toBeInTheDocument()
  })

  it('does not render the empty state when the READ failed', () => {
    // A service that is down and a project with nothing to review are opposite
    // facts, and the empty state is the wording for the second.
    show(undefined, { error: new Error('boom') })

    expect(screen.queryByText(/has been reviewed yet/)).not.toBeInTheDocument()
    expect(screen.getByText(/This is not a clean bill — the answer did not arrive/)).toBeInTheDocument()
  })

  it('carries the reason the server gave when the list itself was unreadable', () => {
    show({ unavailable_reason: 'the review queue could not be read: neo4j down' })

    expect(screen.getByText(/neo4j down/)).toBeInTheDocument()
    expect(screen.queryByText(/has been reviewed yet/)).not.toBeInTheDocument()
  })
})

describe('the denominator says when it could not be counted', () => {
  it('draws an em dash for an uncounted total, never a zero', () => {
    show({ lines: [line()], lines_total: null })

    expect(screen.getByText(/branches reviewed/)).toHaveTextContent('1 of — branches reviewed')
  })

  it('prints the count when there is one — the control for the dash', () => {
    show({ lines: [line()], lines_total: 47 })

    expect(screen.getByText(/branches reviewed/)).toHaveTextContent('1 of 47 branches reviewed')
  })
})

describe('a search with no rules is not a search that found nothing', () => {
  // The fourth counter is 0 on purpose: these four files all exist on the base,
  // so a rule on existing code COULD have reached each and none did. That is what
  // makes "no rules to check against" a claim about the rulebook.
  const noRules = { with_rules: 0, without_rules: 4, unknown: 0, entity_rules_could_not_bind: 0 }

  // The numbers a real run produced, 2026-09-09: 1720 files selected, three asked
  // and answered "no rule", 1717 never asked because the rule reader was
  // unreachable. A population of three cannot support a claim about 1720.
  const mostlyUnasked = { with_rules: 0, without_rules: 3, unknown: 1717, entity_rules_could_not_bind: 11 }

  it('does not claim the project has no rules when almost nothing was asked', () => {
    show({ lines: [line({ coverage: coverage({ rule_reach: mostlyUnasked }) })], lines_total: 9 })

    expect(screen.queryByText(/Review has no rules to check against/i)).toBeNull()
  })

  it('does not label the branch "no rules" when the rules were unread', () => {
    show({ lines: [line({ coverage: coverage({ rule_reach: mostlyUnasked }) })], lines_total: 9 })

    expect(screen.queryByText(/No rules to check against/i)).toBeNull()
  })

  it('says so once at the top when it is true of every reviewed branch', () => {
    show({
      lines: [
        line({ coverage: coverage({ rule_reach: noRules }) }),
        line({ branch: 'feat/y', coverage: coverage({ rule_reach: noRules }) }),
      ],
      lines_total: 9,
    })

    expect(screen.getByText('Review has no rules to check against.')).toBeInTheDocument()
  })

  it('stays silent when even ONE branch had a rule — the control', () => {
    show({
      lines: [line({ coverage: coverage({ rule_reach: noRules }) }), line({ branch: 'feat/y' })],
      lines_total: 9,
    })

    expect(screen.queryByText('Review has no rules to check against.')).not.toBeInTheDocument()
  })

  it('stays silent when no branch RECORDED its rule reach', () => {
    // An unrecorded reach is not a measurement of zero.
    show({ lines: [line({ coverage: coverage({ rule_reach: null }) })], lines_total: 9 })

    expect(screen.queryByText('Review has no rules to check against.')).not.toBeInTheDocument()
  })

  const TIP = 'abc123456def7890'
  /** The branch listing, with the branch tip the review can be measured against. */
  function withTip() {
    mockBranches.mockReturnValue({
      data: {
        branches: [{
          repo_id: 'repo', name: 'feat/x', tip_sha: TIP, status: 'active', parent: 'main',
          parent_inferred: false, is_default: false, is_base: false, tip_committed_at: '',
          overlay: { computed_from: TIP, tip: '' },
        }],
      },
      isLoading: false,
      error: null,
    })
  }

  it('a card that found nothing because nothing applied is never "Passed"', () => {
    withTip()
    show({
      lines: [line({ coverage: coverage({ rule_reach: noRules, reviewed_sha: TIP }) })],
      lines_total: 9,
    })

    const card = screen.getByRole('button', { name: /feat\/x/ })
    expect(within(card).getByText('Incomplete')).toBeInTheDocument()
    expect(card.textContent).toContain('No rules to check against.')
    expect(within(card).queryByText('Passed')).toBeNull()
  })

  it('a card WITH rules, reviewed at the branch tip, is "Passed" — the control', () => {
    withTip()
    show({ lines: [line({ coverage: coverage({ reviewed_sha: TIP }) })], lines_total: 9 })

    const card = screen.getByRole('button', { name: /feat\/x/ })
    expect(within(card).getByText('Passed')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Passed review' })).toBeInTheDocument()
  })
})

describe('the list puts what needs a person first', () => {
  it('lists a blocked merge request above an unreviewed one, and a passed one last', async () => {
    withForgeRepository()
    forgeAnswers([
      openMergeRequest({ number: 12, title: 'Passes', source_branch: 'feat/ok', head_sha: 'aaa1111111' }),
      openMergeRequest({ number: 11, title: 'Nobody looked', source_branch: 'feat/new' }),
      openMergeRequest({ number: 10, title: 'Blocks', source_branch: 'feat/x', head_sha: 'bbb2222222' }),
    ])
    mockBranches.mockReturnValue({ data: { branches: [] }, isLoading: false, error: null })
    show({
      lines: [
        line({
          branch: 'feat/ok', coverage: coverage({ reviewed_sha: 'aaa1111111' }),
        }),
        line({
          branch: 'feat/x', coverage: coverage({ reviewed_sha: 'bbb2222222' }),
          finding_count: 1, by_severity: { critical: 1 },
        }),
      ],
      lines_total: 9,
    })

    const attention = await screen.findByRole('region', { name: 'Needs attention' })
    const order = within(attention).getAllByRole('button').map((b) => b.textContent ?? '')
    expect(order[0]).toMatch(/^Blocked/)
    expect(order[0]).toContain('Blocks')
    expect(order[1]).toMatch(/^Not reviewed/)
    const passed = screen.getByRole('region', { name: 'Passed review' })
    expect(within(passed).getByRole('button', { name: /Passes/ })).toBeInTheDocument()
  })

  it('says on the card why a review cannot vouch, in one line', () => {
    show({ lines: [line({ coverage: coverage({ reviewed_sha: '' }) })], lines_total: 9 })

    const card = screen.getByRole('button', { name: /feat\/x/ })
    expect(within(card).getByText('Incomplete')).toBeInTheDocument()
    expect(card.textContent).toContain('Reviewed commit not recorded.')
  })
})

describe('a card shows what it found, worst grade first', () => {
  it('orders the grades by rank, not by however the map arrived', () => {
    show({
      lines: [line({ finding_count: 5, by_severity: { low: 1, info: 1, critical: 2, '': 1 } })],
      lines_total: 9,
    })

    // Ungraded sits after the serious grades and BEFORE the minor ones — the order
    // the open review's feed uses (`lib/feed-order.ts`).
    const card = screen.getByRole('button', { name: /feat\/x/ })
    expect(card.textContent).toMatch(/critical.*ungraded.*low.*info/)
  })

  it('names an ungraded finding as ungraded, never as info', () => {
    show({ lines: [line({ finding_count: 1, by_severity: { '': 1 } })], lines_total: 9 })

    expect(screen.getByText('1 ungraded')).toBeInTheDocument()
    expect(screen.queryByText('1 info')).not.toBeInTheDocument()
  })
})

describe('the list is built around the merge request', () => {
  it('shows a reviewed branch with an open merge request AS that merge request', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest()])
    show({ lines: [line({ finding_count: 3, by_severity: { high: 2, critical: 1 } })], lines_total: 9 })

    const card = await screen.findByRole('button', { name: /Report export helper/ })
    expect(card.textContent).toContain('!10')
    expect(card.textContent).toContain('feat/x')
    expect(card.textContent).toMatch(/reviewed/)
    // Joined, not listed twice: the branch is not ALSO a card of its own below.
    expect(screen.queryByRole('region', { name: /without a merge request/i })).toBeNull()
  })

  it('lists an open merge request nobody has reviewed — the next thing to look at', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ number: 9, title: 'Partial measurement', source_branch: 'feat/partial' })])
    show({ lines: [], lines_total: 9 })

    const card = await screen.findByRole('button', { name: /Partial measurement/ })
    expect(within(card).getByText('Not reviewed')).toBeInTheDocument()
    // Nobody reviewed it, so it needs a person — never a card among the passed ones.
    expect(within(screen.getByRole('region', { name: 'Needs attention' })).getByRole('button', {
      name: /Partial measurement/,
    })).toBeInTheDocument()
    // A merge request waiting for a review is not an empty project.
    expect(screen.queryByText(/Nothing reviewed yet/)).toBeNull()
  })

  it('gives two forks opened from main a card each, named as the forge names them', async () => {
    // #52892 and #53203 on keycloak (ADR-181): keyed by their source branch they were ONE card,
    // and it pointed at keycloak's own main.
    withForgeRepository()
    forgeAnswers([
      openMergeRequest({
        provider_mr_id: '52892', number: 52892, title: 'Fork one', source_branch: 'main',
        source_is_fork: true, source_repository: 'alice/keycloak', line: 'pull/52892',
      }),
      openMergeRequest({
        provider_mr_id: '53203', number: 53203, title: 'Fork two', source_branch: 'main',
        source_is_fork: true, source_repository: 'bob/keycloak', line: 'pull/53203',
      }),
    ])
    show({ lines: [], lines_total: 9 })

    const one = await screen.findByRole('button', { name: /Fork one/ })
    const two = screen.getByRole('button', { name: /Fork two/ })
    expect(within(one).getByText('alice:main')).toBeInTheDocument()
    expect(within(two).getByText('bob:main')).toBeInTheDocument()
  })

  it('says when the forge\u2019s answer filled its page, and how any other one is reviewed', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ number: 9, title: 'The newest' })], { capped: true })
    show({ lines: [], lines_total: 9 })

    expect(await screen.findByText(/most recently updated merge requests of service/)).toBeInTheDocument()
    expect(screen.getByText(/Review a branch/)).toBeInTheDocument()
  })

  it('keeps a reviewed branch without a merge request in its own group', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ source_branch: 'feat/other' })])
    show({ lines: [line()], lines_total: 9 })

    const group = await screen.findByRole('region', { name: /without a merge request/i })
    expect(within(group).getByRole('button', { name: /feat\/x/ })).toBeInTheDocument()
  })

  it('says which repository the forge would not list, with its reason', async () => {
    // Without this line a forge that refused would read as a repository with
    // nothing open.
    withForgeRepository()
    forgeAnswers(new Error('the viewer has no GitLab connection'))
    show({ lines: [line()], lines_total: 9 })

    expect(
      await screen.findByText(/The merge requests of service could not be listed — the viewer has no GitLab connection/),
    ).toBeInTheDocument()
    // And nothing claims what the refusal left unknown.
    expect(screen.queryByText(/No merge request is open/)).toBeNull()
    expect(screen.queryByRole('region', { name: /without a merge request/i })).toBeNull()
    expect(
      within(screen.getByRole('region', { name: 'Merge request not known' })).getByRole('button', {
        name: /feat\/x/,
      }),
    ).toBeInTheDocument()
  })

  it('claims no merge request only once the forge has answered', async () => {
    // Seen live on 2026-09-24: for the seconds the forge took to answer, the page
    // said "No merge request is open." and filed every reviewed branch under
    // "Branches without a merge request" — one of them had merge request !11.
    withForgeRepository()
    let answer: (value: unknown) => void = () => {}
    vi.mocked(apiClient.get).mockImplementation((url: string) => {
      if (url.endsWith('/open-merge-requests')) {
        return new Promise((resolve) => {
          answer = resolve
        })
      }
      if (url.endsWith('/review-comments')) return Promise.resolve({ data: { published: [] } })
      return Promise.reject(new Error(`not part of this test: GET ${url}`))
    })
    show({ lines: [line()], lines_total: 9 })

    expect(await screen.findByText('Reading open merge requests…')).toBeInTheDocument()
    expect(screen.queryByText(/No merge request is open/)).toBeNull()
    expect(screen.queryByRole('region', { name: /without a merge request/i })).toBeNull()
    expect(
      within(screen.getByRole('region', { name: 'Merge request not known' })).getByRole('button', {
        name: /feat\/x/,
      }),
    ).toBeInTheDocument()

    // The control: the same page, once the forge has said there is none.
    answer({ data: { merge_requests: [] } })
    expect(await screen.findByText('No merge request is open.')).toBeInTheDocument()
    expect(
      within(screen.getByRole('region', { name: /without a merge request/i })).getByRole('button', {
        name: /feat\/x/,
      }),
    ).toBeInTheDocument()
    expect(screen.queryByText('Reading open merge requests…')).toBeNull()
    expect(screen.queryByRole('region', { name: 'Merge request not known' })).toBeNull()
  })

  it('a project of local repositories is not told it has no merge requests — the control', () => {
    mockProject.mockReturnValue({
      data: {
        id: 'p1', owner_id: 'u', mr_watch_enabled_at: null,
        repositories: [{ id: 'repo', name: 'service', provider: 'local', provider_repo_id: null }],
      },
    })
    show({ lines: [line()], lines_total: 9 })

    expect(screen.queryByText('Merge requests')).toBeNull()
    expect(screen.queryByText(/No merge request is open/)).toBeNull()
    expect(vi.mocked(apiClient.get)).not.toHaveBeenCalled()
  })
})

describe('which change is open comes from the URL, not from component state', () => {
  // React Router RE-RENDERS a page when `:id` changes instead of remounting it, so
  // component state would survive into a project where the branch might not exist.
  it('opens the change named in the query string', () => {
    show(
      { lines: [line(), line({ branch: 'feat/y' })], lines_total: 9 },
      { url: '/projects/p1/review?line=repo%2Ffeat%2Fy' },
    )

    expect(mockState).toHaveBeenCalledWith('p1', 'repo', 'feat/y')
  })

  it('opens a branch of this project that nobody reviewed as that branch', () => {
    // Its panel says "not reviewed yet" and offers the review — the truth about it,
    // where falling back to another card would show someone else's findings.
    withForgeRepository()
    forgeAnswers([])
    show(
      { lines: [line()], lines_total: 9 },
      { url: '/projects/p1/review?line=repo%2Ffeat%2Fnew' },
    )

    expect(mockState).toHaveBeenCalledWith('p1', 'repo', 'feat/new')
  })

  it('falls back to the first change when the link names a repository this project lacks', () => {
    // A link from another project must not open an empty panel, which would read
    // as "this change has nothing" — a claim about code, not about the link.
    show(
      { lines: [line(), line({ branch: 'feat/y' })], lines_total: 9 },
      { url: '/projects/p1/review?line=another-repo%2Ffeat%2Fy' },
    )

    expect(mockState).toHaveBeenCalledWith('p1', 'repo', 'feat/x')
    expect(mockState).not.toHaveBeenCalledWith('p1', 'another-repo', 'feat/y')
  })
})

describe('the page says what it is before it offers what to do', () => {
  it('keeps the description with the title, ahead of the actions', () => {
    // DOM order is reading order: for a screen reader, for Tab, and for a phone,
    // where the header stacks. Seen at 390 px on 2026-09-24 with the description
    // placed after the actions: title, two buttons, then what the page is.
    mockProject.mockReturnValue({
      data: {
        id: 'p1', owner_id: 'u', mr_watch_enabled_at: null,
        repositories: [{ id: 'repo', name: 'service' }],
      },
    })
    show({ lines: [line()], lines_total: 9 })

    const title = screen.getByRole('heading', { level: 1, name: 'Review' })
    const description = screen.getByText(/checked against your project's rules/)
    const action = screen.getByText('entry: not listed')
    expect(title.compareDocumentPosition(description) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(description.compareDocumentPosition(action) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})

describe('a branch reviewed from the entry opens as the change it produced', () => {
  const withRepositories = (repositories: { id: string; name: string }[]) =>
    mockProject.mockReturnValue({
      data: { id: 'p1', owner_id: 'u', mr_watch_enabled_at: null, repositories },
    })

  it('joins the entry\'s address and the list\'s change by one key', () => {
    withRepositories([{ id: 'repo', name: 'service' }])
    show({ lines: [line(), line({ branch: 'feat/y' })], lines_total: 9 })

    expect(screen.getByText('entry: listed')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'entry: open' }))

    expect(mockState).toHaveBeenLastCalledWith('p1', 'repo', 'feat/y')
  })

  it('does not call a branch listed before the list carries it — the control', () => {
    withRepositories([{ id: 'repo', name: 'service' }])
    show({ lines: [line()], lines_total: 9 })

    expect(screen.getByText('entry: not listed')).toBeInTheDocument()
  })

  it('points an empty list at the entry when there is something to review', () => {
    withRepositories([{ id: 'repo', name: 'service' }])
    show({ lines: [], lines_total: 3 })

    expect(screen.getByText(/Start with “Review a branch” above/)).toBeInTheDocument()
  })

  it('does not point at an entry a project without repositories cannot use', () => {
    withRepositories([])
    show({ lines: [], lines_total: 0 })

    expect(screen.getByText(/nobody has looked/)).toBeInTheDocument()
    expect(screen.queryByText(/Review a branch/)).toBeNull()
  })
})

describe('the review says which base the verdict was measured against', () => {
  // Measured 2026-09-09 on this install: 73 branches, 72 with a parent, and
  // `parent_inferred=true` on 65 of them — nine reviews in ten are measured against
  // a base nobody declared.
  const OPEN = '/projects/p1/review?line=repo%2Ffeat%2Fx'

  function withBranch(over: Record<string, unknown>) {
    mockBranches.mockReturnValue({
      data: {
        branches: [{
          repo_id: 'repo', name: 'feat/x', tip_sha: 'abc', status: 'active',
          parent: 'stable', parent_inferred: true, is_default: false,
          is_base: false, tip_committed_at: '',
          overlay: { computed_from: '', tip: '' },
          ...over,
        }],
      },
      isLoading: false,
      error: null,
    })
  }

  /** A stored review: the base belongs to how it was done, so it needs one. */
  function reviewed() {
    mockState.mockReturnValue({
      data: { coverage: coverage(), unavailable_reason: '', findings: [] },
      isLoading: false,
      error: null,
    })
  }

  it('marks a GUESSED base as a guess, not as a fact', () => {
    reviewed()
    withBranch({ parent_inferred: true })
    show({ lines: [line()], lines_total: 9 }, { url: OPEN })

    // The name and the framing are one statement.
    const note = screen.getByText(/a guessed base/i)
    expect(note.textContent).toMatch(/stable/)
  })

  it('states a RECORDED base plainly and does not call it a guess', () => {
    reviewed()
    withBranch({ parent_inferred: false })
    show({ lines: [line()], lines_total: 9 }, { url: OPEN })

    const note = screen.getByText(/the recorded base/i)
    expect(note.textContent).toMatch(/stable/)
    expect(screen.queryByText(/guessed/i)).not.toBeInTheDocument()
  })

  it('says a root has no base rather than naming one', () => {
    reviewed()
    withBranch({ parent: '' })
    show({ lines: [line()], lines_total: 9 }, { url: OPEN })

    expect(screen.getByText(/no base to compare against/i)).toBeInTheDocument()
    expect(screen.queryByText(/stable/i)).not.toBeInTheDocument()
  })

  it('says the base is UNKNOWN when the listing could not answer', () => {
    // The listing is a SECOND read beside the review. Silence would read as
    // "recorded", which is the one thing it is not.
    reviewed()
    mockBranches.mockReturnValue({ data: undefined, isLoading: false, error: new Error('nope') })
    show({ lines: [line()], lines_total: 9 }, { url: OPEN })

    expect(screen.getByText(/base unknown/i)).toBeInTheDocument()
  })
})

describe('what only the join can see is said, and only when it is proven', () => {
  const OPEN = '/projects/p1/review?line=repo%2Ffeat%2Fx'

  function withBranch(over: Record<string, unknown>) {
    mockBranches.mockReturnValue({
      data: {
        branches: [{
          repo_id: 'repo', name: 'feat/x', tip_sha: 'abc', status: 'active',
          parent: 'main', parent_inferred: true, is_default: false,
          is_base: false, tip_committed_at: '',
          overlay: { computed_from: 'abc', tip: '' },
          ...over,
        }],
      },
      isLoading: false,
      error: null,
    })
  }

  beforeEach(() => {
    mockState.mockReturnValue({
      data: { coverage: coverage(), unavailable_reason: '', findings: [] },
      isLoading: false,
      error: null,
    })
  })

  /** The stored review of feat/x, judged at `sha`. */
  function reviewedAt(sha: string) {
    mockState.mockReturnValue({
      data: { coverage: coverage({ reviewed_sha: sha }), unavailable_reason: '', findings: [] },
      isLoading: false,
      error: null,
    })
  }

  it('says the review is out of date when the merge request moved past the reviewed commit', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ head_sha: 'def456789' })])
    // Council's own listing agrees with the review; only the forge knows the newer
    // head — the case where the merge request is ahead of what was reviewed.
    withBranch({ tip_sha: 'abc123456', overlay: { computed_from: 'abc123456', tip: '' } })
    reviewedAt('abc123456')
    show({ lines: [line()], lines_total: 9 }, { url: OPEN })

    const check = await screen.findByRole('region', { name: 'Review check' })
    await waitFor(() => expect(check.getAttribute('data-status')).toBe('out-of-date'))
    const commit = check.querySelector('[data-condition="commit"]') as HTMLElement
    expect(commit.textContent).toContain('Reviewed at abc12345; the head is now def45678.')
  })

  it('says nothing of the kind when the review is of the head — the control', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ head_sha: 'abc123456' })])
    withBranch({ tip_sha: 'abc123456', overlay: { computed_from: 'abc123456', tip: '' } })
    reviewedAt('abc123456')
    show({ lines: [line()], lines_total: 9 }, { url: OPEN })

    await screen.findByRole('link', { name: /^!10$/ })
    const check = screen.getByRole('region', { name: 'Review check' })
    expect(check.querySelector('[data-condition="commit"]')?.getAttribute('data-state')).toBe('met')
    expect(screen.queryByText('Review is out of date')).toBeNull()
  })

  it('says when the merge request merges into another line than the review compared with', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ target_branch: 'release', head_sha: 'abc' })])
    withBranch({ parent: 'main' })
    show({ lines: [line()], lines_total: 9 }, { url: OPEN })

    expect(await screen.findByText('Compared with main, but !10 merges into release')).toBeInTheDocument()
  })

  it('says they agree when they do — the control', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ target_branch: 'main', head_sha: 'abc' })])
    withBranch({ parent: 'main' })
    show({ lines: [line()], lines_total: 9 }, { url: OPEN })

    await screen.findByRole('link', { name: /^!10$/ })
    expect(screen.getByText('Compared with main, the merge target')).toBeInTheDocument()
    expect(screen.queryByText(/merges into/)).toBeNull()
  })
})

describe('what belongs to one change or project does not follow the reader to another', () => {
  // React Router RE-RENDERS this page when `?line=` or `:id` changes; it does not
  // remount it. So state held below it — a run's status, a chosen repository —
  // survives the switch unless it is keyed to what it belongs to.
  const withRepository = () =>
    mockProject.mockReturnValue({
      data: { id: 'p1', owner_id: 'u', mr_watch_enabled_at: null, repositories: [{ id: 'repo', name: 'service' }] },
    })

  it("a change's run status stays with the change it was started on", async () => {
    withRepository()
    vi.mocked(apiClient.post).mockResolvedValue({
      data: {
        run_id: '', state: 'FAILED', not_started: 'GRAPH_UNREADABLE',
        unavailable_reason: 'the refusal that belongs to feat/x',
      },
    } as never)
    show(
      { lines: [line(), line({ branch: 'feat/y' })], lines_total: 9 },
      { url: '/projects/p1/review?line=repo%2Ffeat%2Fx' },
    )
    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    await waitFor(() => expect(screen.getByText('the refusal that belongs to feat/x')).toBeInTheDocument())

    fireEvent.click(screen.getByRole('button', { name: /feat\/y/ }))

    await waitFor(() => expect(mockState).toHaveBeenLastCalledWith('p1', 'repo', 'feat/y'))
    expect(screen.queryByText('the refusal that belongs to feat/x')).toBeNull()
  })

  it('the entry starts over in another project', async () => {
    withRepository()
    // A navigation from INSIDE the router, the way a project switcher does it:
    // the page stays mounted and only `:id` changes.
    function GoToAnotherProject() {
      const navigate = useNavigate()
      return (
        <button type="button" onClick={() => navigate('/projects/p2/review')}>
          switch project
        </button>
      )
    }
    mockQueue.mockReturnValue({
      data: { lines: [], lines_total: 0, unavailable_reason: '' }, isLoading: false, error: null,
    })
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter initialEntries={['/projects/p1/review']}>
          <GoToAnotherProject />
          <Routes>
            <Route path="/projects/:id/review" element={<ReviewPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )
    expect(entryMounts).toBe(1)

    fireEvent.click(screen.getByRole('button', { name: 'switch project' }))

    await waitFor(() => expect(mockQueue).toHaveBeenLastCalledWith('p2'))
    expect(entryMounts).toBe(2)
  })
})

describe('what goes out is read where what was found is read', () => {
  // Measured 2026-09-23 in Chrome on git_test: a publish preview held in the
  // panel's PINNED footer took the card's height from the findings. The action now
  // scrolls with the findings, and the comment it would post opens in a dialog at
  // the moment of decision rather than sitting under the button.
  const JUDGEMENT = 'Caller-supplied name reaches a shell unquoted.'

  function withAPublishableReview() {
    withForgeRepository()
    const finding: ReviewFinding = {
      rule: 'no-shell-interpolation', judgement: JUDGEMENT, places: [],
      not_on_a_line_because: 'the code it quotes is on the removed side, so there is no new line to comment on',
      severity: 'critical', category: 'correctness',
      suggestion: '', reasoning: '', fingerprint: 'ab'.repeat(32), second_pass: 'performed',
      title: 'Name reaches a shell unquoted', excerpt: null, dismissal: null,
    }
    mockState.mockReturnValue({
      data: { coverage: coverage(), unavailable_reason: '', findings: [finding] },
      isLoading: false,
      error: null,
    })
    forgeAnswers([openMergeRequest()])
  }

  it('scrolls the publish action with the findings, and shows the comment only on demand', async () => {
    withAPublishableReview()
    show(
      { lines: [line({ finding_count: 1, by_severity: { critical: 1 } })], lines_total: 1 },
      { url: '/projects/p1/review?line=repo%2Ffeat%2Fx' },
    )

    // The button waits on four reads in a row (queue, state, merge requests, journal);
    // under a loaded parallel run the default second is not enough, and a flake here
    // reads as a missing button.
    const publish = await screen.findByRole('button', { name: /publish 1 to !10/i }, { timeout: 5000 })
    const findingsRegion = screen.getByText(JUDGEMENT, { selector: 'p' }).closest('.overflow-y-auto')
    expect(findingsRegion).not.toBeNull()
    expect(publish.closest('.overflow-y-auto')).toBe(findingsRegion)
    expect(screen.queryByText(/exactly what will be posted/)).toBeNull()

    fireEvent.click(publish)

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/exactly what will be posted/)).toBeInTheDocument()
    expect(vi.mocked(apiClient.post)).not.toHaveBeenCalled()
  })
})

describe('a merge request Council has not read is reviewed from its panel in one press', () => {
  // keycloak #53273, 2026-09-28: opened from a fork a minute after the hourly branch pass had
  // listed the forge. The panel offered Review; the service answered LINE_UNKNOWN, and the
  // page waited for "Re-read branches and review" — then for "Analyse and review".
  it('runs the branch pass itself and says it is reading the merge request', async () => {
    withForgeRepository()
    forgeAnswers([
      openMergeRequest({
        provider_mr_id: '53273', number: 53273, title: 'Fresh fork change', source_branch: 'issue-49787',
        source_is_fork: true, source_repository: 'abstractj/keycloak', line: 'pull/53273',
      }),
    ])
    mockState.mockReturnValue({
      data: { coverage: null, unavailable_reason: '', findings: [] },
      isLoading: false,
      error: null,
    })
    const mutate = vi.fn()
    mockSync.mockImplementation(() => ({
      mutate, reset: vi.fn(), isPending: mutate.mock.calls.length > 0, error: null, data: undefined,
    }))
    vi.mocked(apiClient.post).mockResolvedValue({
      data: {
        run_id: '', state: 'FAILED', not_started: 'LINE_UNKNOWN',
        unavailable_reason: 'Council has not read merge request !53273 yet: its analysis has been ordered.',
      },
    } as never)
    show({ lines: [], lines_total: 9 }, { url: '/projects/p1/review?line=repo%2Fpull%2F53273' })
    await screen.findByRole('heading', { name: 'Fresh fork change' })

    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))

    await waitFor(() => expect(mutate).toHaveBeenCalledOnce())
    expect(
      await screen.findByText(/Reading merge request !53273 from the forge and analysing it/),
    ).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Re-read branches and review' })).toBeNull()
  })
})


describe('a card says when a review is on its way (ADR-184)', () => {
  const requested = {
    state: 'open', requested_by: 'u', requested_at: '2026-09-29T06:47:06Z', attempts: 1,
    last_reason: 'its analysis has been ordered', closed_at: null, run_id: '',
  }

  it('marks a line with a run going as Reviewing, and one with a request as Review requested', async () => {
    withForgeRepository()
    forgeAnswers([
      openMergeRequest({ number: 12, title: 'Being reviewed', source_branch: 'feat/going' }),
      openMergeRequest({ number: 11, title: 'Waiting for analysis', source_branch: 'feat/asked' }),
      openMergeRequest({ number: 10, title: 'Nothing going on', source_branch: 'feat/quiet' }),
    ])
    mockActivity.mockReturnValue({
      data: {
        lines: [
          { repo_id: 'repo', branch: 'feat/going', activity: {
            run_id: 'run-9', calls_done: 1, calls_total: 4, request: null, request_unreadable_reason: '',
          } },
          { repo_id: 'repo', branch: 'feat/asked', activity: {
            run_id: '', calls_done: 0, calls_total: 0, request: requested, request_unreadable_reason: '',
          } },
        ],
        unavailable_reason: '',
      },
    })
    show({ lines: [] })

    const going = await screen.findByRole('button', { name: /Being reviewed/ })
    expect(within(going).getByText('Reviewing')).toBeVisible()
    const asked = screen.getByRole('button', { name: /Waiting for analysis/ })
    expect(within(asked).getByText('Review requested')).toBeVisible()
    // The mark stands apart from the verdict beside it, and reads in the tone of the other review
    // on its way. 2026-10-09: it wore the grey of "Not reviewed", and the card read as one state.
    const tone = (el: Element | null) =>
      [...(el?.classList ?? [])]
        .filter((c) => /^(dark:)?(bg|text)-[a-z]/.test(c) && !/^text-(xs|sm|base|lg)$/.test(c))
        .sort()
    const verdict = asked.querySelector('[data-status]')
    expect(verdict?.getAttribute('data-status')).toBe('not-reviewed')
    const requestMark = asked.querySelector('[data-activity="requested"]')
    expect(tone(requestMark).filter((c) => tone(verdict).includes(c))).toEqual([])
    expect(tone(requestMark)).toEqual(tone(going.querySelector('[data-activity="reviewing"]')))
    // The control: a line with nothing going on carries neither mark.
    const quiet = screen.getByRole('button', { name: /Nothing going on/ })
    expect(within(quiet).queryByText(/Reviewing|Review requested/)).toBeNull()
    expect(mockActivity).toHaveBeenCalledWith('p1')
  })

  it('says the marks may be missing requests when those could not be read', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ title: 'Some change' })])
    mockActivity.mockReturnValue({
      data: { lines: [], unavailable_reason: 'the review requests could not be read: down' },
    })
    show({ lines: [] })

    expect(await screen.findByText(/Review requests could not be read/)).toBeVisible()
  })
})

/**
 * Who opened a change and who is asked to review it — on the card, in the open panel, and as the
 * two filters over the list. The inputs are shaped from the forges' own listings (2026-09-30):
 * GitLab names a user by `username` and `name`; GitHub's listing carries a login and no name.
 */
describe('who opened a change and who reviews it', () => {
  const DI = { username: 'di', name: 'Дмитрий Иванов' }
  const AP = { username: 'ap', name: 'Артем Соколов' }
  const DZ = { username: 'dz', name: 'DimaZubakin' }

  /** Radix opens its dropdown on the pointer sequence, not on a bare click. */
  function openFilter(name: RegExp) {
    const trigger = screen.getByRole('button', { name })
    fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' })
    fireEvent.pointerUp(trigger, { button: 0, pointerType: 'mouse' })
    fireEvent.click(trigger, { button: 0 })
  }

  function twoMergeRequests(second: Record<string, unknown> = {}) {
    forgeAnswers([
      openMergeRequest({
        provider_mr_id: '10', number: 10, title: 'Export helper', source_branch: 'a',
        author: DI, reviewers: [AP],
      }),
      openMergeRequest({
        provider_mr_id: '11', number: 11, title: 'Import helper', source_branch: 'b',
        author: AP, reviewers: [], ...second,
      }),
    ])
  }

  function withGitHubRepository() {
    mockProject.mockReturnValue({
      data: {
        id: 'p1', owner_id: 'u', mr_watch_enabled_at: null,
        repositories: [
          { id: 'repo', name: 'keycloak', provider: 'github', provider_repo_id: 'keycloak/keycloak' },
        ],
      },
    })
  }

  it('names the author and the reviewer on the card, in GitLab\'s words', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ author: DI, reviewers: [AP] })])
    show({ lines: [] })

    const card = await screen.findByRole('button', { name: /Report export helper/ })
    expect(card).toHaveTextContent('by Дмитрий Иванов')
    expect(card).toHaveTextContent('reviewer Артем Соколов')
  })

  it('says "no reviewer" only where the forge said nobody', async () => {
    withForgeRepository()
    forgeAnswers([
      openMergeRequest({
        provider_mr_id: '10', number: 10, title: 'Nobody asked', source_branch: 'a',
        author: DI, reviewers: [],
      }),
      // No `reviewers` key: a forge (or a gateway) that did not answer the question.
      openMergeRequest({
        provider_mr_id: '11', number: 11, title: 'Never said', source_branch: 'b', author: DZ,
      }),
    ])
    show({ lines: [] })

    expect(await screen.findByRole('button', { name: /Nobody asked/ })).toHaveTextContent(
      'no reviewer',
    )
    const unsaid = screen.getByRole('button', { name: /Never said/ })
    expect(unsaid).toHaveTextContent('by DimaZubakin')
    expect(unsaid).not.toHaveTextContent(/reviewer/)
  })

  it('shortens a long list of reviewers and keeps every name one hover away', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ author: DI, reviewers: [AP, DZ, DI, { username: 'nk', name: 'Николай' }] })])
    show({ lines: [] })

    const card = await screen.findByRole('button', { name: /Report export helper/ })
    expect(card).toHaveTextContent('reviewers Артем Соколов, DimaZubakin +2')
    expect(within(card).getByTitle(/Николай/)).toBeInTheDocument()
  })

  it('speaks GitHub\'s words on a GitHub repository', async () => {
    withGitHubRepository()
    forgeAnswers([
      openMergeRequest({
        provider_mr_id: '1', number: 1, title: 'Export helper', source_branch: 'a',
        author: { username: 'shawkins', name: '' }, reviewers: [{ username: 'vmuzikar', name: '' }],
      }),
      openMergeRequest({
        provider_mr_id: '2', number: 2, title: 'Import helper', source_branch: 'b',
        author: { username: 'stianst', name: '' }, reviewers: [],
      }),
    ])
    show({ lines: [] })

    const asked = await screen.findByRole('button', { name: /Export helper/ })
    expect(asked).toHaveTextContent('by shawkins')
    expect(asked).toHaveTextContent('review requested vmuzikar')
    expect(screen.getByRole('button', { name: /Import helper/ })).toHaveTextContent(
      'no review requested',
    )
  })

  it('says in the reviewer filter what GitHub does not list', async () => {
    withGitHubRepository()
    forgeAnswers([openMergeRequest({ author: { username: 'shawkins', name: '' }, reviewers: [] })])
    show({ lines: [] })
    await screen.findByRole('button', { name: /Report export helper/ })

    openFilter(/^Reviewer/)

    expect(await screen.findByText(/GitHub lists a reviewer only while their review is requested/))
      .toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: /No review requested/ })).toBeInTheDocument()
  })

  it('filters by author, writes it into the address, and counts what is shown', async () => {
    withForgeRepository()
    twoMergeRequests()
    show({ lines: [] })
    await screen.findByRole('button', { name: /Import helper/ })

    openFilter(/^Author/)
    fireEvent.click(await screen.findByRole('menuitem', { name: /Дмитрий Иванов/ }))

    expect(searchParams().get('author')).toBe('di')
    expect(screen.getByRole('button', { name: /Export helper/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Import helper/ })).not.toBeInTheDocument()
    expect(screen.getByText(/1 of 2 changes/)).toBeInTheDocument()
  })

  it('filters to the merge requests nobody is asked to review', async () => {
    withForgeRepository()
    twoMergeRequests()
    show({ lines: [] }, { url: '/projects/p1/review?reviewer=-none' })

    expect(await screen.findByRole('button', { name: /Import helper/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Export helper/ })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Reviewer: No reviewer/ })).toBeInTheDocument()
  })

  it('keeps every author on the filter while it is set, counted within the other filter', async () => {
    withForgeRepository()
    twoMergeRequests()
    show({ lines: [] }, { url: '/projects/p1/review?author=di' })
    await screen.findByRole('button', { name: /Export helper/ })

    openFilter(/^Author/)

    // Artem's change is hidden by the author filter itself — he stays on the list, counted.
    expect(await screen.findByRole('menuitem', { name: /Артем Соколов/ })).toHaveTextContent('1')
  })

  it('opens a change without losing the filters, and closes it the same way', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ author: DI, reviewers: [AP] })])
    show({ lines: [] }, { url: '/projects/p1/review?author=di' })

    fireEvent.click(await screen.findByRole('button', { name: /Report export helper/ }))

    expect(searchParams().get('line')).toBe('repo/feat/x')
    expect(searchParams().get('author')).toBe('di')
  })

  it('keeps a filter that matches nothing on screen, with the way back', async () => {
    withForgeRepository()
    twoMergeRequests({ reviewers: [DZ] })
    show({ lines: [] }, { url: '/projects/p1/review?author=di&reviewer=dz' })

    expect(await screen.findByText('No changes match these filters.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Author: Дмитрий Иванов/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Reviewer: DimaZubakin/ })).toBeInTheDocument()

    fireEvent.click(screen.getAllByRole('button', { name: 'Clear filters' })[0])

    expect(searchParams().get('author')).toBeNull()
    expect(searchParams().get('reviewer')).toBeNull()
    expect(screen.getByRole('button', { name: /Import helper/ })).toBeInTheDocument()
  })

  it('keeps a person from an old link on the filter, at zero', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ author: DI, reviewers: [AP] })])
    show({ lines: [] }, { url: '/projects/p1/review?author=gone' })

    expect(await screen.findByRole('button', { name: /Author: gone/ })).toBeInTheDocument()
    expect(screen.getByText('No changes match these filters.')).toBeInTheDocument()
  })

  it('says how many changes a filter hides because nobody is known for them', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ author: DI, reviewers: [AP] })])
    show({ lines: [line({ branch: 'feat/no-mr' })] }, { url: '/projects/p1/review?author=di' })

    expect(await screen.findByText('1 change without a known author is not shown.'))
      .toBeInTheDocument()
  })

  it('offers no person filter where no change names anybody', () => {
    show({ lines: [line()] })

    expect(screen.queryByRole('button', { name: /^Author/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Reviewer/ })).not.toBeInTheDocument()
  })

  it('names the author and the reviewer in the open panel too', async () => {
    withForgeRepository()
    forgeAnswers([openMergeRequest({ author: DI, reviewers: [AP] })])
    show({ lines: [] }, { url: '/projects/p1/review?line=repo/feat/x' })

    const heading = await screen.findByRole('heading', { name: 'Report export helper' })
    const header = heading.parentElement as HTMLElement
    expect(within(header).getByText('Дмитрий Иванов')).toBeInTheDocument()
    expect(header).toHaveTextContent('reviewer Артем Соколов')
  })
})
