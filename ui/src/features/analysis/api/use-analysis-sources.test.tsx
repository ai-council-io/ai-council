import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactNode } from 'react'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const mockGet = vi.fn()
vi.mock('@/lib/api-client', () => ({
  apiClient: { get: (...args: unknown[]) => mockGet(...args) },
}))

import { useAnalysisSources } from './use-analysis-sources'

function createWrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
}

beforeEach(() => {
  mockGet.mockReset()
})

describe('useAnalysisSources', () => {
  it('fetches analysis sources for a project', async () => {
    mockGet.mockResolvedValue({
      data: {
        sources: [
          { source_id: 'ai-council', name: 'AI Council', kind: 'native', finding_count: 0 },
          { source_id: 'sonarqube', name: 'SonarQube', kind: 'external', finding_count: 5 },
        ],
        total: 2,
      },
    })
    const { result } = renderHook(() => useAnalysisSources('p1'), { wrapper: createWrapper() })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockGet).toHaveBeenCalledWith('/projects/p1/analysis-sources')
    expect(result.current.data?.total).toBe(2)
  })

  it('does not fetch when projectId is undefined (dialog closed)', () => {
    renderHook(() => useAnalysisSources(undefined), { wrapper: createWrapper() })
    expect(mockGet).not.toHaveBeenCalled()
  })
})
