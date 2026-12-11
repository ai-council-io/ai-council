import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const mockPost = vi.fn()

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    post: (...args: unknown[]) => mockPost(...args),
  },
}))

import { knowledgeImportRunKey } from '@/features/transfer/api/use-knowledge-import-run'

import { useImportKnowledge } from './use-import-knowledge'

let queryClient: QueryClient
function wrapper({ children }: { children: ReactNode }) {
  queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false } },
  })
  return (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
}

function bundleFile(text = '{"format_version":"1.3"}') {
  return new File([text], 'bundle.json', { type: 'application/json' })
}

const STARTED = {
  run_id: 'run-1', state: 'RUNNING', kind: 'import', phase: 'queued', entries_done: 0,
  entries_total: 0, result: null, copy: null, failure_reason: '',
}

beforeEach(() => {
  mockPost.mockReset()
})

describe('useImportKnowledge', () => {
  it('posts the file body and answers with the run the server started', async () => {
    mockPost.mockResolvedValue({ data: STARTED })

    const { result } = renderHook(() => useImportKnowledge('proj-1'), { wrapper })
    result.current.mutate(bundleFile('{"a":1}'))
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(mockPost).toHaveBeenCalledWith(
      '/projects/proj-1/import-knowledge',
      '{"a":1}',
      expect.objectContaining({
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    expect(result.current.data).toEqual(STARTED)
    // The start's own answer is the run's first reading, filed where the poll reads it.
    expect(queryClient.getQueryData(knowledgeImportRunKey('proj-1', 'run-1'))).toEqual(STARTED)
  })

  it('propagates error when the request fails', async () => {
    mockPost.mockRejectedValue({
      response: { status: 400, data: { detail: 'UnsupportedFormatVersion' } },
    })

    const { result } = renderHook(() => useImportKnowledge('proj-1'), { wrapper })
    result.current.mutate(bundleFile())
    await waitFor(() => expect(result.current.isError).toBe(true))
  })
})
