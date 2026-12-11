import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import type { AxiosResponse } from 'axios'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

// vi.mock must hoist above the import of `use-task-analysis.ts`.
const { mockedGet, mockedPost } = vi.hoisted(() => ({
  mockedGet: vi.fn(),
  mockedPost: vi.fn(),
}))

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: mockedGet, post: mockedPost },
}))

import { useRunTaskAnalysis, useTaskAnalysisReport } from './use-task-analysis'


function wrapperFactory() {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  })
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
}

function axiosErr(status: number): AxiosError {
  const response: AxiosResponse = {
    data: { detail: 'x' }, status, statusText: 'Error',
    headers: new AxiosHeaders(), config: { headers: new AxiosHeaders() },
  }
  return new AxiosError('failed', String(status), response.config, null, response)
}


describe('useTaskAnalysisReport', () => {
  beforeEach(() => {
    mockedGet.mockReset()
    mockedPost.mockReset()
  })

  it('hits GET /tasks/{id}/analysis and returns the report', async () => {
    mockedGet.mockResolvedValueOnce({
      data: {
        task_id: 't-1', status: 'completed', project_id: 'p-1',
        head_sha: 'abc', base_commit: 'b0',
        generated_at: 'g', computed_at: 'c',
        report: { summary: { smells: 1 } },
        delta: {
          added: [], resolved: [], unchanged_count: 0,
          main_smell_count: 0, task_smell_count: 0, delta_available: true,
        },
      },
    })
    const { result } = renderHook(() => useTaskAnalysisReport('t-1'), {
      wrapper: wrapperFactory(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockedGet).toHaveBeenCalledWith('/tasks/t-1/analysis')
    expect(result.current.data?.task_id).toBe('t-1')
  })

  it('maps a 404 to null (no analysis yet — not an error)', async () => {
    mockedGet.mockRejectedValueOnce(axiosErr(404))
    const { result } = renderHook(() => useTaskAnalysisReport('t-1'), {
      wrapper: wrapperFactory(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data).toBeNull()
    expect(result.current.isError).toBe(false)
  })

  it('passes a 200 status=failed body through (KI-13 — workflow failed)', async () => {
    // A failed workflow comes back as a 200 with status=failed (empty
    // report/delta), NOT a 404 — so the pane can stop the spinner. The
    // hook surfaces it as data so the consumer reads status.
    mockedGet.mockResolvedValueOnce({
      data: {
        task_id: 't-1', status: 'failed', project_id: 'p-1',
        head_sha: '', base_commit: '', generated_at: '', computed_at: '',
        report: {},
        delta: {
          added: [], resolved: [], unchanged_count: 0,
          main_smell_count: 0, task_smell_count: 0, delta_available: false,
        },
      },
    })
    const { result } = renderHook(() => useTaskAnalysisReport('t-1'), {
      wrapper: wrapperFactory(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data?.status).toBe('failed')
  })

  it('propagates non-404 errors', async () => {
    mockedGet.mockRejectedValueOnce(axiosErr(503))
    const { result } = renderHook(() => useTaskAnalysisReport('t-1'), {
      wrapper: wrapperFactory(),
    })
    await waitFor(() => expect(result.current.isError).toBe(true))
  })

  it('disables when enabled=false (no GET fires)', () => {
    renderHook(() => useTaskAnalysisReport('t-1', { enabled: false }), {
      wrapper: wrapperFactory(),
    })
    expect(mockedGet).not.toHaveBeenCalled()
  })

  it('url-encodes the task id', async () => {
    mockedGet.mockRejectedValueOnce(axiosErr(404))
    const { result } = renderHook(
      () => useTaskAnalysisReport('with space/slash'),
      { wrapper: wrapperFactory() },
    )
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockedGet).toHaveBeenCalledWith('/tasks/with%20space%2Fslash/analysis')
  })
})


describe('useRunTaskAnalysis', () => {
  beforeEach(() => {
    mockedGet.mockReset()
    mockedPost.mockReset()
  })

  it('POSTs to the analysis endpoint and returns the workflow id', async () => {
    mockedPost.mockResolvedValueOnce({ data: { workflow_id: 'task-analysis-t-1' } })
    const { result } = renderHook(() => useRunTaskAnalysis(), {
      wrapper: wrapperFactory(),
    })
    result.current.mutate({ task_id: 't-1' })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockedPost).toHaveBeenCalledWith('/tasks/t-1/analysis')
    expect(result.current.data?.workflow_id).toBe('task-analysis-t-1')
  })
})
