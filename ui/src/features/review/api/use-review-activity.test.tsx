import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import { useReviewActivity } from './use-review-activity'
import type { ReviewActivity, ReviewState } from './use-review-state'

/**
 * Reading the project's listing marks stale every cached line it contradicts (ADR-184).
 *
 * The line's state is heavy — the stored review with its findings — and cached for five minutes;
 * the listing is light and read every half minute. These pin what counts as a contradiction: only
 * what a later read of the line would show differently (a run going, a request waiting), never the
 * progress counters, and never a request the listing could not read.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}))

const mockedGet = vi.mocked(apiClient.get)

const P = 'p1'
const NOTHING: ReviewActivity = {
  run_id: '', calls_done: 0, calls_total: 0, request: null, request_unreadable_reason: '',
}

function waiting(attempts = 1): ReviewActivity {
  return {
    ...NOTHING,
    request: {
      state: 'open', requested_by: 'u', requested_at: '2026-09-29T09:32:16Z', attempts,
      last_reason: 'not analysed yet', closed_at: null, run_id: '',
    },
  }
}

function lineState(activity: ReviewActivity | null | undefined): ReviewState {
  return { coverage: null, unavailable_reason: '', findings: [], unmatched_dismissals: [], activity }
}

function setup(listing: { lines: { repo_id: string; branch: string; activity: ReviewActivity }[]; unavailable_reason?: string }) {
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
    },
  })
  mockedGet.mockResolvedValue({ data: { unavailable_reason: '', ...listing } } as never)
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return { client, wrapper }
}

function cache(client: QueryClient, branch: string, activity: ReviewActivity | null | undefined) {
  client.setQueryData(['review-state', P, 'repo', branch], lineState(activity))
}

function stale(client: QueryClient, branch: string): boolean | undefined {
  return client.getQueryState(['review-state', P, 'repo', branch])?.isInvalidated
}

beforeEach(() => {
  mockedGet.mockReset()
})

describe('a cached line the listing contradicts is marked stale', () => {
  it('a request the listing has and the cached line does not', async () => {
    const { client, wrapper } = setup({ lines: [{ repo_id: 'repo', branch: 'pull/1', activity: waiting() }] })
    cache(client, 'pull/1', NOTHING)

    const { result } = renderHook(() => useReviewActivity(P), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(stale(client, 'pull/1')).toBe(true)
  })

  it('a run the cached line saw going that the listing no longer has — and the cards with it', async () => {
    const { client, wrapper } = setup({ lines: [] })
    cache(client, 'pull/1', { ...NOTHING, run_id: 'run-9' })
    client.setQueryData(['review-queue', P], { lines: [], lines_total: 0, unavailable_reason: '' })
    // The listing read before, as the page last saw it — old enough to be read again on mount.
    client.setQueryData(['review-activity', P], {
      lines: [{ repo_id: 'repo', branch: 'pull/1', activity: { ...NOTHING, run_id: 'run-9' } }],
      unavailable_reason: '',
    }, { updatedAt: 0 })

    const { result } = renderHook(() => useReviewActivity(P), { wrapper })
    await waitFor(() => expect(mockedGet).toHaveBeenCalled())
    await waitFor(() => expect(result.current.data?.lines).toEqual([]))

    expect(stale(client, 'pull/1')).toBe(true)
    // The run ended while nobody followed it: its card's verdict is the queue's to say again.
    expect(client.getQueryState(['review-queue', P])?.isInvalidated).toBe(true)
  })

  it('a request whose attempts moved: the panel says what the automatic review last heard', async () => {
    const { client, wrapper } = setup({ lines: [{ repo_id: 'repo', branch: 'pull/1', activity: waiting(2) }] })
    cache(client, 'pull/1', waiting(1))

    const { result } = renderHook(() => useReviewActivity(P), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(stale(client, 'pull/1')).toBe(true)
  })
})

describe('what is not a contradiction', () => {
  it('the same run with more model calls answered — the run poll follows progress', async () => {
    const { client, wrapper } = setup({
      lines: [{ repo_id: 'repo', branch: 'pull/1', activity: { ...NOTHING, run_id: 'run-9', calls_done: 5, calls_total: 9 } }],
    })
    cache(client, 'pull/1', { ...NOTHING, run_id: 'run-9', calls_done: 1, calls_total: 9 })

    const { result } = renderHook(() => useReviewActivity(P), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(stale(client, 'pull/1')).toBe(false)
  })

  it('a closed request the listing never carries — history, not a change', async () => {
    const { client, wrapper } = setup({ lines: [] })
    const closed = waiting()
    cache(client, 'pull/1', { ...closed, request: { ...closed.request!, state: 'refused', closed_at: '2026-09-29T09:40:00Z' } })

    const { result } = renderHook(() => useReviewActivity(P), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(stale(client, 'pull/1')).toBe(false)
  })

  it('a waiting request, when the listing could not read requests at all', async () => {
    const { client, wrapper } = setup({ lines: [], unavailable_reason: 'the review requests could not be read: down' })
    cache(client, 'pull/1', waiting())

    const { result } = renderHook(() => useReviewActivity(P), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(stale(client, 'pull/1')).toBe(false)
  })

  it('a cached line whose service did not say what is going on', async () => {
    const { client, wrapper } = setup({ lines: [{ repo_id: 'repo', branch: 'pull/1', activity: waiting() }] })
    cache(client, 'pull/1', null)

    const { result } = renderHook(() => useReviewActivity(P), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(stale(client, 'pull/1')).toBe(false)
  })

  it('the queue is left alone when nothing ended', async () => {
    const { client, wrapper } = setup({ lines: [{ repo_id: 'repo', branch: 'pull/1', activity: { ...NOTHING, run_id: 'run-9' } }] })
    client.setQueryData(['review-queue', P], { lines: [], lines_total: 0, unavailable_reason: '' })
    client.setQueryData(['review-activity', P], { lines: [], unavailable_reason: '' }, { updatedAt: 0 })

    const { result } = renderHook(() => useReviewActivity(P), { wrapper })
    await waitFor(() => expect(mockedGet).toHaveBeenCalled())
    await waitFor(() => expect(result.current.data?.lines).toHaveLength(1))

    expect(client.getQueryState(['review-queue', P])?.isInvalidated).toBe(false)
  })
})
