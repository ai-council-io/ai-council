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

import { useReassignProjectOwner } from './use-reassign-project-owner'

let queryClient: QueryClient

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}

beforeEach(() => {
  mockPost.mockReset()
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
})

describe('useReassignProjectOwner', () => {
  it('posts new_owner_id to the project owner endpoint', async () => {
    mockPost.mockResolvedValue({ data: { id: 'p-1', owner_id: 'u-2' } })

    const { result } = renderHook(() => useReassignProjectOwner('co-1'), { wrapper })
    result.current.mutate({ projectId: 'p-1', newOwnerId: 'u-2' })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(mockPost).toHaveBeenCalledWith('/projects/p-1/owner', {
      new_owner_id: 'u-2',
    })
  })

  it('invalidates the company-projects query on success', async () => {
    mockPost.mockResolvedValue({ data: {} })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    const { result } = renderHook(() => useReassignProjectOwner('co-1'), { wrapper })
    result.current.mutate({ projectId: 'p-1', newOwnerId: 'u-2' })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    const keys = invalidate.mock.calls.map((c) => c[0]?.queryKey)
    expect(keys).toContainEqual(['companies', 'co-1', 'projects'])
  })
})
