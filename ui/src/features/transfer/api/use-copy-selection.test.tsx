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

import { useCopyPreview, useCopySelection } from './use-copy-selection'
import { knowledgeImportRunKey } from './use-knowledge-import-run'

let queryClient: QueryClient
function wrapper({ children }: { children: ReactNode }) {
  queryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false } },
  })
  return (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
}

beforeEach(() => {
  mockPost.mockReset()
})

describe('useCopyPreview', () => {
  it('asks the source project where the selection would land', async () => {
    mockPost.mockResolvedValue({
      data: {
        conflicts: [],
        own_copy_source_fqns: [],
        clean_source_fqns: ['src::convention/a'],
        identical_source_fqns: [],
        repository_renames: { keycloak: 'keycloak-bench' },
        unmapped_repositories: [],
      },
    })

    const { result } = renderHook(() => useCopyPreview('src-1'), { wrapper })
    result.current.mutate({ target_project_id: 'tgt-1', convention_fqns: ['src::convention/a'] })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(mockPost).toHaveBeenCalledWith('/projects/src-1/copy-selection/preview', {
      target_project_id: 'tgt-1',
      convention_fqns: ['src::convention/a'],
    })
    expect(result.current.data?.repository_renames).toEqual({ keycloak: 'keycloak-bench' })
  })

  it('propagates server errors', async () => {
    mockPost.mockRejectedValue({
      response: { status: 400, data: { detail: 'Selection is empty' } },
    })
    const { result } = renderHook(() => useCopyPreview('src-3'), { wrapper })
    result.current.mutate({ target_project_id: 'tgt-3' })
    await waitFor(() => expect(result.current.isError).toBe(true))
  })
})

describe('useCopySelection', () => {
  it('starts the copy with the approved overwrites and seeds the run for the TARGET', async () => {
    const run = {
      run_id: 'run-9', state: 'RUNNING', kind: 'copy', phase: 'queued', entries_done: 0,
      entries_total: 0, result: null, copy: null, failure_reason: '',
    }
    mockPost.mockResolvedValue({ data: run })

    const { result } = renderHook(() => useCopySelection('src-2'), { wrapper })
    result.current.mutate({
      target_project_id: 'tgt-2',
      knowledge_fqns: ['src::knowledge/note/x'],
      overwrite_source_fqns: ['src::knowledge/note/x'],
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(mockPost).toHaveBeenCalledWith('/projects/src-2/copy-selection', {
      target_project_id: 'tgt-2',
      knowledge_fqns: ['src::knowledge/note/x'],
      overwrite_source_fqns: ['src::knowledge/note/x'],
    })
    expect(result.current.data?.run_id).toBe('run-9')
    // The poll reads the run from the target project, so the first reading is filed there.
    expect(queryClient.getQueryData(knowledgeImportRunKey('tgt-2', 'run-9'))).toEqual(run)
  })
})
