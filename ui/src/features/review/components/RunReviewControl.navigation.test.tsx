import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import { useReviewActivity } from '../api/use-review-activity'
import type { ReviewActivity, ReviewState } from '../api/use-review-state'
import { useReviewState } from '../api/use-review-state'
import { RunReviewControl } from './RunReviewControl'

/**
 * The panel says what is going on with its line WITHOUT a reload (ADR-184).
 *
 * Measured on keycloak 2026-09-29, 09:32: Review on !53284 was refused (not analysed yet) and kept
 * as the person's request; they opened !53282 and came back two seconds later, and the panel showed
 * a plain Review button — the line's state came from the page's cache, read four seconds BEFORE the
 * press and fresh for five minutes. Only a reload showed the request. The same cache hid a run the
 * automatic review started while the panel was open.
 *
 * The real hooks run here under the app's own query defaults, against a double of the HTTP boundary
 * that answers as the server did: the line's state and the project's listing both say what the
 * press left behind.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}))
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => () => true,
}))
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({ userId: 'user-1' }),
}))

const mockedGet = vi.mocked(apiClient.get)
const mockedPost = vi.mocked(apiClient.post)

const PROJECT = '11111111-1111-1111-1111-111111111111'
const REPO = 'repo-7'
const PRESSED = 'pull/53284'
const OTHER = 'pull/53282'

const NOTHING: ReviewActivity = {
  run_id: '', calls_done: 0, calls_total: 0, request: null, request_unreadable_reason: '',
}

function requested(): ReviewActivity {
  return {
    ...NOTHING,
    request: {
      state: 'open', requested_by: 'user-1', requested_at: new Date().toISOString(), attempts: 0,
      last_reason: 'this line has not been analysed yet', closed_at: null, run_id: '',
    },
  }
}

function state(activity: ReviewActivity): ReviewState {
  return { coverage: null, unavailable_reason: '', findings: [], unmatched_dismissals: [], activity }
}

/** What the server holds, per line: the press and the automatic review change it. */
let server: Record<string, ReviewActivity>

function answerAsTheServer() {
  mockedGet.mockImplementation(async (url: string) => {
    if (url === `/projects/${PROJECT}/review-activity`) {
      const lines = Object.entries(server)
        .filter(([, a]) => a.run_id !== '' || a.request !== null)
        .map(([branch, activity]) => ({ repo_id: REPO, branch, activity }))
      return { data: { lines, unavailable_reason: '' } }
    }
    for (const branch of Object.keys(server)) {
      if (url === `/projects/${PROJECT}/repos/${REPO}/branches/${branch}/review-state`) {
        return { data: state(server[branch]) }
      }
    }
    if (url.startsWith(`/projects/${PROJECT}/review-runs/`)) {
      const runId = url.split('/').pop()
      return { data: { run_id: runId, state: 'RUNNING', failure_reason: '', calls_done: 1, calls_total: 3 } }
    }
    throw new Error(`unexpected GET ${url}`)
  })
  mockedPost.mockImplementation(async (url: string) => {
    if (url === `/projects/${PROJECT}/repos/${REPO}/branches/${PRESSED}/review-branch`) {
      // Refused and kept, as review-service answers a line not analysed yet.
      server[PRESSED] = requested()
      return {
        data: {
          run_id: '', state: 'FAILED', not_started: 'LINE_NOT_ANALYSED',
          unavailable_reason: 'this line has not been analysed yet',
        },
      }
    }
    throw new Error(`unexpected POST ${url}`)
  })
}

/** The review page's shape: the listing lives on the page, the panel is keyed by the selection. */
function Page({ line }: { line: string }) {
  useReviewActivity(PROJECT)
  const { data } = useReviewState(PROJECT, REPO, line)
  return (
    <RunReviewControl
      key={line}
      projectId={PROJECT}
      project={{ id: PROJECT, owner_id: 'someone-else' }}
      repoId={REPO}
      branch={line}
      autoRemedy={false}
      mergeRequest={Number(line.split('/')[1])}
      activity={data?.activity}
    />
  )
}

function mount(line: string) {
  // The app's OWN defaults: a five-minute staleTime is the whole of this defect.
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
      mutations: { retry: false },
    },
  })
  const view = (l: string) => (
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <Page line={l} />
      </QueryClientProvider>
    </MemoryRouter>
  )
  const rendered = render(view(line))
  return { open: (l: string) => rendered.rerender(view(l)) }
}

function readsOf(branch: string): number {
  const url = `/projects/${PROJECT}/repos/${REPO}/branches/${branch}/review-state`
  return mockedGet.mock.calls.filter(([u]) => u === url).length
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  mockedGet.mockReset()
  mockedPost.mockReset()
  server = { [PRESSED]: NOTHING, [OTHER]: NOTHING }
  answerAsTheServer()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('back on a line after pressing Review, with no reload', () => {
  it('shows the request the press left, not the state read before it', async () => {
    const page = mount(PRESSED)
    await waitFor(() => expect(readsOf(PRESSED)).toBe(1))

    fireEvent.click(screen.getByRole('button', { name: /^review$/i }))
    await waitFor(() => expect(mockedPost).toHaveBeenCalledTimes(1))

    page.open(OTHER)
    await waitFor(() => expect(readsOf(OTHER)).toBe(1))
    page.open(PRESSED)

    expect(await screen.findByText(/Review requested by you/)).toBeVisible()
    // The press is kept as the line's request, so a second one would ask for it again.
    expect(screen.getByRole('button', { name: /review requested/i })).toBeDisabled()
  })

  it('does not re-read a line whose state the listing agrees with — the control', async () => {
    const page = mount(PRESSED)
    await waitFor(() => expect(readsOf(PRESSED)).toBe(1))

    page.open(OTHER)
    await waitFor(() => expect(readsOf(OTHER)).toBe(1))
    page.open(PRESSED)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(31_000)
    })

    // Nothing changed on the server, so the heavy state is not asked for again.
    expect(readsOf(PRESSED)).toBe(1)
  })
})

describe('a change the page did not make', () => {
  it('a run the automatic review started while the panel is open is followed', async () => {
    mount(PRESSED)
    await waitFor(() => expect(readsOf(PRESSED)).toBe(1))
    expect(screen.getByRole('button', { name: /^review$/i })).toBeEnabled()

    // The MR sweep served a request: the run is going, and only the listing's poll can tell.
    server[PRESSED] = { ...NOTHING, run_id: 'run-9' }
    await act(async () => {
      await vi.advanceTimersByTimeAsync(31_000)
    })

    expect(await screen.findByText(/1 of 3 model calls answered/)).toBeVisible()
    expect(screen.getByRole('button', { name: /reviewing/i })).toBeDisabled()
  })
})
