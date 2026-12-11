import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import type { BranchItem } from '@/features/branches/api/use-branches'
import type { ProjectRepository } from '@/types/api'
import type { LineAddress } from '../api/use-review-run'
import { ReviewBranchEntry } from './ReviewBranchEntry'

/**
 * The first review of a branch nobody has reviewed (ADR-146).
 *
 * Until this entry existed the only button that started a review sat inside a
 * line that ALREADY had review state, so a branch could be reviewed only after
 * it had been reviewed. What matters here is therefore the road, end to end
 * through the real hooks, with the HTTP client as the one mocked boundary:
 * which branches are offered, what address a press sends, and where a finished
 * run leads.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}))

let grants = new Set(['review:run', 'graph:edit'])
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => (_p: unknown, feature: string, action: string) =>
    grants.has(`${feature}:${action}`),
}))

const mockedPost = vi.mocked(apiClient.post)
const mockedGet = vi.mocked(apiClient.get)

const PROJECT = 'p1'

function repo(id: string, name: string): ProjectRepository {
  return { id, project_id: PROJECT, name, description: '', provider: 'gitlab', canonical_url: `https://git/${name}` }
}

function branch(overrides: Partial<BranchItem>): BranchItem {
  return {
    repo_id: 'repo-a',
    name: 'feat/x',
    tip_sha: 'abc',
    status: 'active',
    parent: 'main',
    parent_inferred: true,
    is_default: false,
    is_base: false,
    tip_committed_at: '2026-09-20T10:00:00Z',
    overlay: {
      computed_from: '', tip: '', base_computed_from: '', base_tip: '', base_branch: '',
      computed_at: '', is_base: 'false', reason: 'never_computed', stale: 'true',
    },
    merge_request: 0,
    merge_unproven: false,
    ...overrides,
  }
}

const LISTING = [
  branch({ name: 'feat/old', tip_committed_at: '2026-09-01T10:00:00Z' }),
  branch({ name: 'feat/new', tip_committed_at: '2026-09-23T10:00:00Z' }),
  // Each of these is left out for its own reason — see the test that names them.
  branch({ name: 'main', parent: '', is_default: true, is_base: true }),
  branch({ name: 'gone', status: 'deleted' }),
  branch({ name: 'landed', status: 'merged' }),
  branch({ name: 'orphan', parent: '' }),
  branch({ repo_id: 'repo-b', name: 'docs/fix' }),
]

/** GET answers by route: the branch listing, then a run's reads. */
function serve({ runState = 'RUNNING', listing = LISTING }: { runState?: string; listing?: BranchItem[] } = {}) {
  mockedGet.mockImplementation(async (url: string) => {
    if (url === `/projects/${PROJECT}/branches`) return { data: { branches: listing } }
    if (url.includes('/review-runs/')) return { data: { run_id: 'run-9', state: runState, failure_reason: '' } }
    throw new Error(`unexpected GET ${url}`)
  })
  mockedPost.mockResolvedValue({
    data: { run_id: 'run-9', state: 'RUNNING', unavailable_reason: '', not_started: '' },
  } as never)
}

function renderEntry({
  repositories = [repo('repo-a', 'service'), repo('repo-b', 'docs')],
  isReviewed = () => false,
  onOpen = vi.fn(),
}: {
  repositories?: ProjectRepository[]
  isReviewed?: (line: LineAddress) => boolean
  onOpen?: (line: LineAddress) => void
} = {}) {
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
      mutations: { retry: false },
    },
  })
  render(
    <QueryClientProvider client={client}>
      <ReviewBranchEntry
        projectId={PROJECT}
        project={{ id: PROJECT, owner_id: 'someone-else', repositories }}
        isReviewed={isReviewed}
        onOpen={onOpen}
      />
    </QueryClientProvider>,
  )
  return { onOpen }
}

const openForm = () => fireEvent.click(screen.getByRole('button', { name: 'Review a branch' }))
const branchInput = () => screen.getByLabelText('Branch') as HTMLInputElement
const offered = () =>
  Array.from(document.querySelectorAll('datalist option')).map((o) => (o as HTMLOptionElement).value)

beforeEach(() => {
  vi.clearAllMocks()
  grants = new Set(['review:run', 'graph:edit'])
})

describe('the entry', () => {
  it('stays a single button until someone asks for it', () => {
    serve()
    renderEntry()
    expect(screen.getByRole('button', { name: 'Review a branch' })).toBeVisible()
    expect(screen.queryByLabelText('Branch')).toBeNull()
  })

  it('offers the branches of the chosen repository that can be reviewed, newest first', async () => {
    serve()
    renderEntry()
    openForm()

    await waitFor(() => expect(offered()).toEqual(['feat/new', 'feat/old']))
    // Left out, each for a reason a reviewer would give: the base line has
    // nothing to be compared against, a root has no base, a deleted branch has
    // no code, a merged one is no longer a change anyone is making.
    for (const name of ['main', 'orphan', 'gone', 'landed']) expect(offered()).not.toContain(name)

    fireEvent.change(screen.getByLabelText('Repository'), { target: { value: 'repo-b' } })
    await waitFor(() => expect(offered()).toEqual(['docs/fix']))
  })

  it('does not offer the lines of merge requests from forks, and still takes one typed', async () => {
    // ADR-181: keycloak has ~510 of them; offered, they would bury its branches. The merge
    // request's card reviews them — and a merge request the list does not show is still
    // reviewable by typing its line.
    serve({
      listing: [
        ...LISTING,
        branch({
          name: 'pull/53258', parent: 'main', merge_request: 53258,
          tip_committed_at: '2099-01-01T00:00:00Z',
        }),
      ],
    })
    renderEntry()
    openForm()

    await waitFor(() => expect(offered()).toEqual(['feat/new', 'feat/old']))
    fireEvent.change(branchInput(), { target: { value: 'pull/53258' } })
    expect(branchInput().value).toBe('pull/53258')
  })

  it('is not offered at all on a project with no repository to review', () => {
    serve()
    renderEntry({ repositories: [] })
    expect(screen.queryByRole('button', { name: 'Review a branch' })).toBeNull()
  })

  it('asks for no repository when the project has one', () => {
    serve()
    renderEntry({ repositories: [repo('repo-a', 'service')] })
    openForm()
    expect(screen.queryByLabelText('Repository')).toBeNull()
  })

  it('cannot start a review of nothing', () => {
    serve()
    renderEntry()
    openForm()
    expect(screen.getByRole('button', { name: 'Review' })).toBeDisabled()
    fireEvent.change(branchInput(), { target: { value: 'feat/new' } })
    expect(screen.getByRole('button', { name: 'Review' })).toBeEnabled()
  })
})

describe('a press', () => {
  it('sends the address of the chosen line, slashes kept', async () => {
    serve()
    renderEntry()
    openForm()
    fireEvent.change(screen.getByLabelText('Repository'), { target: { value: 'repo-b' } })
    fireEvent.change(branchInput(), { target: { value: 'docs/fix' } })
    fireEvent.click(screen.getByRole('button', { name: 'Review' }))

    await waitFor(() => expect(mockedPost).toHaveBeenCalledOnce())
    expect(mockedPost.mock.calls[0][0]).toBe(
      `/projects/${PROJECT}/repos/repo-b/branches/docs/fix/review-branch`,
    )
  })

  it('takes a name the listing does not carry: the service says whether it knows it', async () => {
    // A branch pushed a minute ago is not in the listing until the next pass.
    // Refusing to send it would make "Council has not read it yet" look like
    // "it does not exist"; the service answers that question, with a remedy.
    serve()
    renderEntry()
    openForm()
    fireEvent.change(branchInput(), { target: { value: 'pushed/just-now' } })
    fireEvent.click(screen.getByRole('button', { name: 'Review' }))

    await waitFor(() => expect(mockedPost).toHaveBeenCalledOnce())
    expect(mockedPost.mock.calls[0][0]).toContain('/branches/pushed/just-now/review-branch')
  })

  it('locks the form while the review runs, so the status always describes what is in it', async () => {
    serve({ runState: 'RUNNING' })
    renderEntry()
    openForm()
    fireEvent.change(branchInput(), { target: { value: 'feat/new' } })
    fireEvent.click(screen.getByRole('button', { name: 'Review' }))

    await waitFor(() => expect(screen.getByText(/asks the model about each group/i)).toBeVisible())
    expect(branchInput()).toBeDisabled()
  })

  it('a refusal a pass repairs waits for its button: a name typed by hand runs no pass on its own', async () => {
    // A typo is the likelier story for a name typed here, and a branch pass takes minutes on
    // a large project. A change's panel runs the pass itself — its line came from the forge
    // or from Council — and this entry must not inherit that.
    serve()
    mockedPost.mockResolvedValue({
      data: {
        run_id: '', state: 'FAILED', not_started: 'LINE_UNKNOWN',
        unavailable_reason: "Council's graph knows no branch 'feat/typo' in this repository",
      },
    } as never)
    renderEntry()
    openForm()
    fireEvent.change(branchInput(), { target: { value: 'feat/typo' } })
    fireEvent.click(screen.getByRole('button', { name: 'Review' }))

    await screen.findByRole('button', { name: 'Re-read branches and review' })
    expect(mockedPost).toHaveBeenCalledOnce()
  })

  it('forgets a refusal once a different branch is chosen', async () => {
    serve()
    mockedPost.mockResolvedValue({
      data: {
        run_id: '', state: 'FAILED', not_started: 'LINE_NOT_ANALYSED',
        unavailable_reason: 'this line has not been analysed yet',
      },
    } as never)
    renderEntry()
    openForm()
    fireEvent.change(branchInput(), { target: { value: 'feat/new' } })
    fireEvent.click(screen.getByRole('button', { name: 'Review' }))
    await waitFor(() => expect(screen.getByText(/has not been analysed yet/)).toBeVisible())
    expect(screen.getByRole('button', { name: 'Analyse and review' })).toBeVisible()

    fireEvent.change(branchInput(), { target: { value: 'feat/old' } })

    expect(screen.queryByText(/has not been analysed yet/)).toBeNull()
  })
})

describe('a finished review', () => {
  async function finish(isReviewed: (line: LineAddress) => boolean) {
    serve({ runState: 'COMPLETED' })
    const onOpen = vi.fn()
    renderEntry({ isReviewed, onOpen })
    openForm()
    fireEvent.change(branchInput(), { target: { value: 'feat/new' } })
    fireEvent.click(screen.getByRole('button', { name: 'Review' }))
    // The branch is an identifier and sits in its own element, so the sentence
    // is read whole rather than matched inside one text node.
    await waitFor(() =>
      expect(screen.getByText(/finished\./)).toHaveTextContent('Review of feat/new finished.'),
    )
    return onOpen
  }

  it('opens its line once the queue lists it', async () => {
    const onOpen = await finish(() => true)
    fireEvent.click(screen.getByRole('button', { name: 'Open the review' }))
    expect(onOpen).toHaveBeenCalledWith({ repoId: 'repo-a', branch: 'feat/new' })
  })

  it('does not offer to open a line the queue has not listed yet — the control', async () => {
    // Opening it early would land on the page's stale-link fallback, which shows
    // the FIRST line: another branch's findings under this one's run.
    await finish(() => false)
    expect(screen.queryByRole('button', { name: 'Open the review' })).toBeNull()
    expect(screen.getByText(/adding it to the list/i)).toBeVisible()
  })

  it('does not point at a panel that is not there', async () => {
    await finish(() => true)
    expect(screen.queryByText(/in the panel above/)).toBeNull()
  })
})

describe('who may start one', () => {
  it('names the grant rather than offering a button that answers 403', () => {
    grants = new Set(['graph:edit'])
    serve()
    renderEntry()
    openForm()
    fireEvent.change(branchInput(), { target: { value: 'feat/new' } })

    expect(screen.getByRole('button', { name: 'Review' })).toBeDisabled()
    expect(screen.getByText(/Starting a review needs/)).toHaveTextContent('Start a run')
  })
})
