import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { useTicketPages } from './use-tickets'

/** The Tickets page keeps what it shows while a new search is answered (ADR-203). */

const get = vi.fn()
vi.mock('@/lib/api-client', () => ({ apiClient: { get: (...a: unknown[]) => get(...a) } }))

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

function page(numbers: number[]) {
  return {
    data: {
      tickets: numbers.map((n) => ({ fqn: `p::ticket/github/${n}`, external_id: String(n) })),
      total: numbers.length, offset: 0, limit: 100, has_more: false, base_total: 4126, statuses: [],
    },
  }
}

describe('useTicketPages', () => {
  beforeEach(() => {
    get.mockReset()
  })

  it('a new search keeps the last answer on screen until the next one lands', async () => {
    let release: (v: unknown) => void = () => {}
    get.mockResolvedValueOnce(page([90000]))
    get.mockImplementationOnce(() => new Promise((resolve) => { release = resolve }))
    const { result, rerender } = renderHook(
      ({ query }: { query: string }) => useTicketPages('p1', { query }),
      { wrapper, initialProps: { query: '' } },
    )
    await waitFor(() => expect(result.current.tickets).toHaveLength(1))

    rerender({ query: '#53368' })
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
    expect(result.current.isLoading).toBe(false)
    expect(result.current.first).toBeDefined()
    expect(result.current.isRefreshing).toBe(true)

    await act(async () => {
      release(page([53368]))
    })
    await waitFor(() => expect(result.current.tickets.map((t) => t.external_id)).toEqual(['53368']))
    expect(result.current.isRefreshing).toBe(false)
  })
})

describe('useTicketPages across projects', () => {
  beforeEach(() => {
    get.mockReset()
  })

  it('never shows another project’s tickets as a placeholder', async () => {
    get.mockResolvedValueOnce(page([1]))
    get.mockImplementationOnce(() => new Promise(() => {}))
    const { result, rerender } = renderHook(
      ({ projectId }: { projectId: string }) => useTicketPages(projectId, {}),
      { wrapper, initialProps: { projectId: 'p1' } },
    )
    await waitFor(() => expect(result.current.tickets).toHaveLength(1))
    rerender({ projectId: 'p2' })
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
    expect(result.current.tickets).toHaveLength(0)
    expect(result.current.isLoading).toBe(true)
  })
})
