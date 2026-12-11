import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const mockGet = vi.fn()
const mockPost = vi.fn()

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
  },
}))

import { useConnectionCheck, useHostProcesses } from './use-host-processes'

let queryClient: QueryClient

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] })
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  mockGet.mockResolvedValue({ data: { reachable: true, unreachable_reason: '', processes: [] } })
  mockPost.mockResolvedValue({
    data: {
      verdict: 'not_answered', reason: 'API Error: 400', answered_by: [], base_url: '',
      cli_version: '', cli_version_problem: '', seconds: 2, process: 'agent-job-worker',
    },
  })
})

afterEach(() => {
  vi.useRealTimers()
  mockGet.mockReset()
  mockPost.mockReset()
})

describe('«Check now» and the process rows', () => {
  it('reads the rows again once Prometheus has scraped the call the check made', async () => {
    // Prometheus scrapes the host worker every 15 s, so right after the check the rows still
    // hold the counts from before it. Live 2026-10-30: the panel said «did not answer» while
    // the worker's row said «No claude call since it started» until the 30 s poll came round.
    const { result } = renderHook(
      () => ({ rows: useHostProcesses(), check: useConnectionCheck() }),
      { wrapper },
    )
    await act(() => vi.advanceTimersByTimeAsync(0))
    expect(mockGet).toHaveBeenCalledTimes(1)

    await act(() => result.current.check.mutateAsync())
    await act(() => vi.advanceTimersByTimeAsync(0))
    const readsRightAfter = mockGet.mock.calls.length

    await act(() => vi.advanceTimersByTimeAsync(20_000))

    expect(mockGet.mock.calls.length).toBeGreaterThan(readsRightAfter)
  })
})
