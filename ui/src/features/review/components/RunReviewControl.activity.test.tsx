import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import type { ReviewActivity, ReviewRequest } from '../api/use-review-state'
import { RunReviewControl } from './RunReviewControl'

/**
 * What the panel says about a line when it opens (ADR-184) — after a reload, or back from
 * another change — before this page has pressed anything.
 *
 * Measured on keycloak 2026-09-29: Review on !53279 ran the branch pass, the person moved to
 * another change, and on return the panel showed a plain Review button — nothing said a review
 * had been asked for, and nothing would ever start it. The server now keeps the press as the
 * person's request and names the run going for a line; these tests pin that the panel shows
 * both, in words a person acts on.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}))

let grants = new Set(['review:run', 'graph:edit'])
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => (_p: unknown, feature: string, action: string) =>
    grants.has(`${feature}:${action}`),
}))

// Who is looking: the request says "by you" only when it was the viewer's.
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({ userId: 'user-1' }),
}))

const mockedPost = vi.mocked(apiClient.post)
const mockedGet = vi.mocked(apiClient.get)

const PROJECT = '11111111-1111-1111-1111-111111111111'

function request(overrides: Partial<ReviewRequest> = {}): ReviewRequest {
  return {
    state: 'open',
    requested_by: 'user-1',
    requested_at: new Date(Date.now() - 4 * 60_000).toISOString(),
    attempts: 1,
    last_reason: 'its analysis has been ordered',
    closed_at: null,
    run_id: '',
    ...overrides,
  }
}

function activity(overrides: Partial<ReviewActivity> = {}): ReviewActivity {
  return {
    run_id: '',
    calls_done: 0,
    calls_total: 0,
    request: null,
    request_unreadable_reason: '',
    ...overrides,
  }
}

function renderWith(
  what: ReviewActivity | null,
  { branch = 'pull/53279', mergeRequest = 53279 }: { branch?: string; mergeRequest?: number } = {},
) {
  // The app's OWN query defaults (five-minute staleTime), as the neighbouring file explains.
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
      mutations: { retry: false },
    },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <RunReviewControl
          projectId={PROJECT}
          project={{ id: PROJECT, owner_id: 'someone-else' }}
          repoId="repo-7"
          branch={branch}
          autoRemedy
          mergeRequest={mergeRequest}
          activity={what}
        />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  grants = new Set(['review:run', 'graph:edit'])
})

describe('a run the server names for the line', () => {
  it('is followed after a reload: its model calls are shown and Review waits for it', async () => {
    mockedGet.mockResolvedValue({
      data: { run_id: 'run-9', state: 'RUNNING', failure_reason: '', calls_done: 5, calls_total: 14 },
    } as never)

    renderWith(activity({ run_id: 'run-9' }))

    expect(await screen.findByText(/5 of 14 model calls answered/)).toBeVisible()
    expect(screen.getByRole('button', { name: /reviewing/i })).toBeDisabled()
    expect(mockedGet).toHaveBeenCalledWith(`/projects/${PROJECT}/review-runs/run-9`)
    expect(mockedPost).not.toHaveBeenCalled()
    // This page did not see the run start, so it prints no clock it never measured.
    expect(screen.queryByText(/running for/)).toBeNull()
  })

  it('the control: with nothing going on, Review is offered and nothing is polled', () => {
    renderWith(activity())

    expect(screen.getByRole('button', { name: /^review$/i })).toBeEnabled()
    expect(mockedGet).not.toHaveBeenCalled()
  })
})

describe('a request waiting for its analysis', () => {
  it('says the review starts by itself, so the reader may leave', () => {
    renderWith(activity({ request: request() }))

    const note = screen.getByText(/Review requested by you/)
    expect(note.textContent).toMatch(/ago\. AI Council analyses !53279 first/)
    expect(note.textContent).toMatch(/the review starts by\s+itself — you can leave this page/)
    expect(screen.getByText('Last answer: its analysis has been ordered')).toBeVisible()
  })

  it('offers the pass now, for the line the request is about', async () => {
    mockedPost.mockImplementation(async (url: string) => {
      if (url.endsWith('/branches/sync')) {
        return {
          data: {
            repos_synced: 1, branches_upserted: 1, edges_written: 0, marked_deleted: 0,
            refused: [], errors: [], still_running: false, overlays_ordered: 1,
            overlays_rebuilt: 1, overlays_deferred: 0, overlays_dormant: 0,
            overlays_inactive: 0, nothing_to_sweep: false, run_id: 'pass-1', failed: false,
            failure: '',
          },
        }
      }
      return { data: { run_id: 'run-42', state: 'RUNNING', unavailable_reason: '', not_started: '' } }
    })
    mockedGet.mockResolvedValue({
      data: { run_id: 'run-42', state: 'RUNNING', failure_reason: '' },
    } as never)
    renderWith(activity({ request: request() }))

    fireEvent.click(screen.getByRole('button', { name: /analyse now/i }))

    await waitFor(() => expect(mockedPost).toHaveBeenCalledTimes(2))
    const [pass, review] = mockedPost.mock.calls.map(([url]) => String(url))
    expect(pass).toBe(`/projects/${PROJECT}/branches/sync`)
    // The review asked after the pass is THIS line's, although this page never pressed Review.
    expect(review).toBe(`/projects/${PROJECT}/repos/repo-7/branches/pull/53279/review-branch`)
  })

  it('a member who may not run the pass is not offered it, and still told what happens', () => {
    grants = new Set(['review:run'])
    renderWith(activity({ request: request() }))

    expect(screen.queryByRole('button', { name: /analyse now/i })).toBeNull()
    expect(screen.getByText(/starts by\s+itself/)).toBeVisible()
  })

  it('names a branch as this branch rather than as a merge request', () => {
    renderWith(activity({ request: request() }), { branch: 'feat/x', mergeRequest: 0 })

    expect(screen.getByText(/AI Council analyses this branch first/)).toBeVisible()
  })

  it('is not asked for twice: Review names the request and cannot be pressed', () => {
    renderWith(activity({ request: request() }))

    expect(screen.getByRole('button', { name: /review requested/i })).toBeDisabled()
    expect(screen.queryByRole('button', { name: /^review$/i })).toBeNull()
    // The way to hurry it stays: the pass, which asks for the review when it ends.
    expect(screen.getByRole('button', { name: /analyse now/i })).toBeEnabled()
  })

  it('holds Review whoever asked: a line has one request, and it is served for everyone', () => {
    renderWith(activity({ request: request({ requested_by: 'user-2' }) }))

    expect(screen.getByRole('button', { name: /review requested/i })).toBeDisabled()
    expect(screen.getByText(/^Review requested \d/)).toBeVisible()
  })

  it('gives way to the page’s own press', async () => {
    mockedPost.mockImplementation(async (url: string) => {
      if (url.endsWith('/branches/sync')) {
        return {
          data: {
            repos_synced: 1, branches_upserted: 1, edges_written: 0, marked_deleted: 0,
            refused: [], errors: [], still_running: false, overlays_ordered: 1,
            overlays_rebuilt: 1, overlays_deferred: 0, overlays_dormant: 0,
            overlays_inactive: 0, nothing_to_sweep: false, run_id: 'pass-1', failed: false,
            failure: '',
          },
        }
      }
      return { data: { run_id: 'run-42', state: 'RUNNING', unavailable_reason: '', not_started: '' } }
    })
    mockedGet.mockResolvedValue({
      data: { run_id: 'run-42', state: 'RUNNING', failure_reason: '' },
    } as never)
    renderWith(activity({ request: request() }))

    fireEvent.click(screen.getByRole('button', { name: /analyse now/i }))

    await waitFor(() => expect(screen.queryByText(/Review requested/)).toBeNull())
    expect(screen.getByRole('button', { name: /reviewing/i })).toBeDisabled()
  })
})

describe('a request that closed without a run', () => {
  it('refused: says why, in review-service’s words, as a stop', () => {
    renderWith(activity({
      request: request({
        state: 'refused', closed_at: new Date().toISOString(),
        last_reason: 'this line is the base of its repository',
      }),
    }))

    const said = screen.getByText(/did not start:/)
    expect(said.textContent).toMatch(/this line is the base of its repository/)
    expect(said.className).toMatch(/text-destructive/)
    // Closed: nothing is waiting any more, so Review is the reader's again.
    expect(screen.getByRole('button', { name: /^review$/i })).toBeEnabled()
  })

  it('expired: says nothing could serve it within a day, and what it last waited for', () => {
    renderWith(activity({
      request: request({ state: 'expired', closed_at: new Date().toISOString() }),
    }))

    expect(screen.getByText(/did not start within a day/).textContent).toMatch(
      /the last answer was: its analysis has been ordered/,
    )
    expect(screen.getByRole('button', { name: /^review$/i })).toBeEnabled()
  })

  it('dispatched: the run it started speaks, and the note says nothing', async () => {
    mockedGet.mockResolvedValue({
      data: { run_id: 'run-9', state: 'COMPLETED', failure_reason: '' },
    } as never)
    renderWith(activity({
      request: request({ state: 'dispatched', closed_at: new Date().toISOString(), run_id: 'run-9' }),
    }))

    expect(await screen.findByText(/Review finished/)).toBeVisible()
    expect(screen.queryByText(/requested/)).toBeNull()
  })

  it('dispatched while nobody looked, and the run failed: the panel says why', async () => {
    // keycloak !53281, 2026-09-29: the automatic review served the request, its run could not
    // fetch the repository, and the panel said only "Not reviewed".
    mockedGet.mockResolvedValue({
      data: {
        run_id: 'run-7', state: 'FAILED',
        failure_reason: 'Council could not build the review checkout: could not fetch the repository',
      },
    } as never)
    renderWith(activity({
      request: request({ state: 'dispatched', closed_at: new Date().toISOString(), run_id: 'run-7' }),
    }))

    const said = await screen.findByText(/could not build the review checkout/)
    expect(said.className).toMatch(/text-destructive/)
    expect(mockedGet).toHaveBeenCalledWith(`/projects/${PROJECT}/review-runs/run-7`)
    expect(mockedPost).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: /^review$/i })).toBeEnabled()
  })

  it('shows the interruption after reload, without a pending review request', async () => {
    mockedGet.mockResolvedValue({
      data: {
        run_id: 'interrupted-review', state: 'UNDETERMINED',
        failure_reason: "Review service restarted before recording the review's outcome.",
      },
    } as never)
    renderWith(activity({ incomplete_run_id: 'interrupted-review' }))

    expect(await screen.findByText(/review service restarted/i)).toBeVisible()
    expect(mockedGet).toHaveBeenCalledWith(`/projects/${PROJECT}/review-runs/interrupted-review`)
    expect(mockedPost).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: /^review$/i })).toBeEnabled()
  })

  it('does not follow a superseded request when the journal has a newer answer', () => {
    renderWith(activity({
      incomplete_run_id: '',
      request: request({ state: 'dispatched', closed_at: new Date().toISOString(), run_id: 'old-run' }),
    }))

    expect(mockedGet).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: /^review$/i })).toBeEnabled()
  })

  it('a run the registry no longer holds says nothing — the request is history', async () => {
    mockedGet.mockResolvedValue({ data: { run_id: 'run-7', state: 'UNKNOWN', failure_reason: '' } } as never)
    renderWith(activity({
      request: request({ state: 'dispatched', closed_at: new Date().toISOString(), run_id: 'run-7' }),
    }))

    await waitFor(() => expect(mockedGet).toHaveBeenCalled())
    // Let the answer land and render: asserting absence before it does passes on any page.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })
    expect(screen.queryByText(/no record of this run/)).toBeNull()
    expect(screen.getByRole('button', { name: /^review$/i })).toBeEnabled()
  })

  it('unreadable: says it could not be read, never that nobody asked', () => {
    renderWith(activity({ request_unreadable_reason: 'the review request could not be read: down' }))

    expect(screen.getByText(/could not be read — the review request could not be read: down/)).toBeVisible()
    // A request nobody could read is not claimed to be waiting: Review stays the reader's.
    expect(screen.getByRole('button', { name: /^review$/i })).toBeEnabled()
  })
})
