import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const mockGet = vi.fn()
const mockPost = vi.fn()
const mockDelete = vi.fn()

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
    delete: (...args: unknown[]) => mockDelete(...args),
  },
}))

import { useClearProjectData } from './use-clear-project-data'
import { useDeleteProject } from './use-delete-project'
import { useProject } from './use-project'
import { useProjects } from '@/features/dashboard/api/use-projects'
import { PURGE_POLL_MS } from '../lib/purge-state'
import { answeredNotFound } from '@/lib/api-errors'

let queryClient: QueryClient

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}

/** The observer option the hook set, read off the live query — the wiring, not a copy of it. */
function intervalOf(query: unknown): unknown {
  return (query as { options?: { refetchInterval?: unknown } } | undefined)?.options?.refetchInterval
}

const RUNNING = { kind: 'delete', requested_at: null, requested_by: null, error: null }
const STOPPED = { ...RUNNING, error: 'the graph purge ran out of time' }

beforeEach(() => {
  mockGet.mockReset()
  mockPost.mockReset()
  mockDelete.mockReset()
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
})

describe('asking for a deletion or a clear (ADR-180)', () => {
  it('a deletion answers what the server accepted, and refreshes the list and the project', async () => {
    mockDelete.mockResolvedValue({
      data: { kind: 'delete', workflow_id: 'project-purge-delete-p-1', started: true },
    })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const { result } = renderHook(() => useDeleteProject(), { wrapper })

    const accepted = await result.current.mutateAsync({ projectId: 'p-1', confirmName: 'alpha' })

    expect(mockDelete).toHaveBeenCalledWith('/projects/p-1', { data: { confirm_name: 'alpha' } })
    expect(accepted.started).toBe(true)
    const keys = invalidate.mock.calls.map(([filters]) => filters?.queryKey)
    expect(keys).toContainEqual(['projects'])
    expect(keys).toContainEqual(['project', 'p-1'])
  })

  it('a clear answers what the server accepted', async () => {
    mockPost.mockResolvedValue({
      data: { kind: 'clear', workflow_id: 'project-purge-clear-p-1', started: false },
    })
    const { result } = renderHook(() => useClearProjectData(), { wrapper })

    const accepted = await result.current.mutateAsync('p-1')

    expect(mockPost).toHaveBeenCalledWith('/projects/p-1/clear-data')
    expect(accepted).toEqual({
      kind: 'clear', workflow_id: 'project-purge-clear-p-1', started: false,
    })
  })
})

describe('reading a project that is going away', () => {
  it('the dashboard asks for projects being deleted; everyone else does not', async () => {
    mockGet.mockResolvedValue({ data: { projects: [], total: 0 } })
    renderHook(() => useProjects({ includeDeleting: true }), { wrapper })
    renderHook(() => useProjects(), { wrapper })
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2))

    const params = mockGet.mock.calls.map(([, config]) => config?.params?.include_deleting)
    expect(params.sort()).toEqual([true, undefined].sort())
  })

  it('polls while a purge runs, and stops when it stopped', async () => {
    mockGet.mockResolvedValueOnce({ data: { id: 'p-1', name: 'alpha', purge: RUNNING } })
    const { result } = renderHook(() => useProject('p-1'), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    const query = queryClient.getQueryCache().find({ queryKey: ['project', 'p-1'] })
    const interval = intervalOf(query)
    expect(typeof interval).toBe('function')
    if (typeof interval !== 'function' || !query) return
    expect(interval(query)).toBe(PURGE_POLL_MS)

    queryClient.setQueryData(['project', 'p-1'], { id: 'p-1', name: 'alpha', purge: STOPPED })
    expect(interval(query)).toBe(false)
  })

  it('stops polling once the deletion finished and the project answers 404', async () => {
    mockGet
      .mockResolvedValueOnce({ data: { id: 'p-1', name: 'alpha', purge: RUNNING } })
      .mockRejectedValueOnce(
        Object.assign(new Error('Project not found: p-1'), { response: { status: 404 } }),
      )
    const { result } = renderHook(() => useProject('p-1'), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    await result.current.refetch()
    await waitFor(() => expect(result.current.isError).toBe(true))

    const query = queryClient.getQueryCache().find({ queryKey: ['project', 'p-1'] })
    const interval = intervalOf(query)
    if (typeof interval !== 'function' || !query) throw new Error('no interval function')
    // The cached project still says "deleting"; the 404 is the newer fact.
    expect(query.state.data).toMatchObject({ purge: RUNNING })
    expect(interval(query)).toBe(false)
    // And a page reads BOTH through the hook — the last project it saw and the 404 — which is
    // what lets it say "deleted" rather than "failed to load" (ProjectUnavailable). Pinned here,
    // on the library itself, because the page tests stand the hook in with exactly this pair.
    expect(result.current.data).toMatchObject({ name: 'alpha', purge: RUNNING })
    expect(answeredNotFound(result.current.error)).toBe(true)
  })
})
