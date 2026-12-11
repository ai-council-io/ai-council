import { describe, it, expect, vi, beforeEach } from 'vitest'
import type { ReactNode } from 'react'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const mockGet = vi.fn()
vi.mock('@/lib/api-client', () => ({
  apiClient: { get: (...args: unknown[]) => mockGet(...args) },
}))

import { useFindings } from './use-findings'

function createWrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
}

beforeEach(() => mockGet.mockReset())

describe('useFindings', () => {
  it('fetches external findings for a project', async () => {
    mockGet.mockResolvedValue({
      data: {
        findings: [
          { source: 'sonarqube', rule_id: 'python:S1', rule_name: null, severity: 'high',
            category: 'bug', message: 'x', file_path: 'a.py', line: 5 },
        ],
        total: 1, by_source: { sonarqube: 1 }, by_severity: { high: 1 },
      },
    })
    const { result } = renderHook(() => useFindings('p1'), { wrapper: createWrapper() })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    // The base: no branch named, so none is sent.
    expect(mockGet).toHaveBeenCalledWith('/projects/p1/findings', { params: undefined })
    expect(result.current.data?.by_source).toEqual({ sonarqube: 1 })
  })

  it('reads on the branch it is given, by name alone (ADR-162)', async () => {
    mockGet.mockResolvedValue({ data: { findings: [], total: 0, by_source: {}, by_severity: {} } })
    const { result } = renderHook(() => useFindings('p1', 'review/x'), { wrapper: createWrapper() })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockGet).toHaveBeenCalledWith('/projects/p1/findings', { params: { branch: 'review/x' } })
  })

  it('does not fetch when projectId is undefined', () => {
    renderHook(() => useFindings(undefined), { wrapper: createWrapper() })
    expect(mockGet).not.toHaveBeenCalled()
  })
})
