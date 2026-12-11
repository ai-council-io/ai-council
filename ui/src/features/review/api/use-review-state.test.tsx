import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import { useReviewState } from './use-review-state'

/**
 * The open panel keeps asking about its line while something is going on there (ADR-184): a
 * request served after the person left becomes the run it started, and the run its review,
 * without a reload. And it stops asking when nothing is — the control, without which "asks
 * every 15 s" could be a query that asks forever.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}))

const mockedGet = vi.mocked(apiClient.get)

function wrapper({ children }: { children: ReactNode }) {
  // The app's own defaults: a five-minute staleTime, so any re-read below is the interval's.
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
    },
  })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

function stateWith(requestState: string | null) {
  return {
    coverage: null, unavailable_reason: '', findings: [], unmatched_dismissals: [],
    activity: {
      run_id: '', calls_done: 0, calls_total: 0, request_unreadable_reason: '',
      request: requestState === null ? null : {
        state: requestState, requested_by: 'u', requested_at: '2026-09-29T06:47:06Z',
        attempts: 1, last_reason: '', closed_at: null, run_id: '',
      },
    },
  }
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  mockedGet.mockReset()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('the line is asked again while something is going on', () => {
  it('re-reads a line whose request waits', async () => {
    mockedGet.mockResolvedValue({ data: stateWith('open') } as never)
    renderHook(() => useReviewState('p1', 'repo', 'pull/53279'), { wrapper })
    await waitFor(() => expect(mockedGet).toHaveBeenCalledTimes(1))

    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_000)
    })

    await waitFor(() => expect(mockedGet).toHaveBeenCalledTimes(2))
  })

  it('does not re-read a line whose request closed — the control', async () => {
    mockedGet.mockResolvedValue({ data: stateWith('expired') } as never)
    renderHook(() => useReviewState('p1', 'repo', 'pull/53279'), { wrapper })
    await waitFor(() => expect(mockedGet).toHaveBeenCalledTimes(1))

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000)
    })

    expect(mockedGet).toHaveBeenCalledTimes(1)
  })
})
