import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactNode } from 'react'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const mockGet = vi.fn()
vi.mock('@/lib/api-client', () => ({
  apiClient: { get: (...args: unknown[]) => mockGet(...args) },
}))

import { useMeasures } from './use-measures'

function createWrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
}

beforeEach(() => mockGet.mockReset())

describe('useMeasures', () => {
  it('fetches project-level external measures', async () => {
    mockGet.mockResolvedValue({
      data: { by_source: { sonarqube: [{ metric_key: 'coverage', value: '73.5', unit: null }] }, total: 1 },
    })
    const { result } = renderHook(() => useMeasures('p1'), { wrapper: createWrapper() })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockGet).toHaveBeenCalledWith('/projects/p1/measures')
    expect(result.current.data?.total).toBe(1)
  })

  it('does not fetch when projectId is undefined', () => {
    renderHook(() => useMeasures(undefined), { wrapper: createWrapper() })
    expect(mockGet).not.toHaveBeenCalled()
  })
})
