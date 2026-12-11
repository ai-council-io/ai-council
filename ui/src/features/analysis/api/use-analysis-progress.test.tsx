import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import { useAnalysisProgress } from './use-analysis-progress'

/**
 * The progress poll keeps reading while the tab is in the background.
 *
 * TanStack Query PAUSES `refetchInterval` on a hidden document unless
 * `refetchIntervalInBackground` is set, and the default is false. An analysis
 * takes from twenty seconds to eleven minutes on this project's own
 * measurements, so switching away is what a person actually does.
 *
 * What that costs here is worse than a stale number, and worse than the same
 * defect on the review-run control next door. That screen at least had a clock
 * that kept moving — it lied. This one has no clock at all: the progress bar
 * simply FREEZES. A person who comes back to an unchanged 61% sees exactly what
 * they would see if the analysis had wedged — and this project has a recorded
 * incident of rows sitting at `ANALYZING` 61% for three days, plus another of an
 * analysis running 31 minutes in silence. So the honest state and the known
 * failure render identically, and the reasonable response — restart the analysis
 * — is the wrong one.
 *
 * Not lying is quieter than lying, and therefore lives longer.
 *
 * Found by the peer session `ai-council-f1` sweeping every `refetchInterval` in
 * `ui/src` after the same default was measured live on the review-run poll: 22
 * files name the option, 2 set the flag.
 */

vi.mock('@/lib/api-client', () => ({ apiClient: { get: vi.fn() } }))
const mockedGet = vi.mocked(apiClient.get)

function wrapper({ children }: { children: ReactNode }) {
  // The app's own defaults. A test client with the library's `staleTime: 0`
  // judges an application that does not ship — measured next door, where that
  // difference hid a live defect from twenty-one green tests.
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
    },
  })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

beforeEach(() => {
  vi.clearAllMocks()
  mockedGet.mockResolvedValue({ data: { status: 'ANALYZING', progress: 61 } } as never)
})

describe('the analysis progress poll', () => {
  it('keeps reading while the tab is in the background', async () => {
    const original = Object.getOwnPropertyDescriptor(
      Document.prototype, 'visibilityState',
    )
    Object.defineProperty(document, 'visibilityState', {
      value: 'hidden', configurable: true,
    })
    document.dispatchEvent(new Event('visibilitychange'))
    try {
      renderHook(() => useAnalysisProgress('job-1'), { wrapper })
      await waitFor(() => expect(mockedGet).toHaveBeenCalled())

      const afterFirst = mockedGet.mock.calls.length
      await waitFor(
        () => expect(mockedGet.mock.calls.length).toBeGreaterThan(afterFirst),
        { timeout: 8000 },
      )
    } finally {
      if (original) Object.defineProperty(document, 'visibilityState', original)
      else Reflect.deleteProperty(document, 'visibilityState')
      document.dispatchEvent(new Event('visibilitychange'))
    }
  }, 15000)

  it('stops reading once the job reaches a terminal status', async () => {
    // The control. Without it "keep polling in the background" is satisfied by a
    // poll that never stops at all — which would read a finished job forever.
    mockedGet.mockResolvedValue({ data: { status: 'COMPLETED', progress: 100 } } as never)
    renderHook(() => useAnalysisProgress('job-1'), { wrapper })
    await waitFor(() => expect(mockedGet).toHaveBeenCalled())

    const afterFirst = mockedGet.mock.calls.length
    await new Promise((r) => setTimeout(r, 3000))
    expect(mockedGet.mock.calls.length).toBe(afterFirst)
  }, 15000)
})
