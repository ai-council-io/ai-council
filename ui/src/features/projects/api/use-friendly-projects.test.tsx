import { describe, it, expect, vi, beforeEach } from 'vitest'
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

import {
  useAddFriendlyProject,
  useFriendlyProjects,
  useRemoveFriendlyProject,
} from './use-friendly-projects'

let queryClient: QueryClient

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}

beforeEach(() => {
  mockGet.mockReset()
  mockPost.mockReset()
  mockDelete.mockReset()
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
})

describe('useFriendlyProjects', () => {
  it('fetches the friend list under the project-friends key', async () => {
    mockGet.mockResolvedValue({ data: { friends: [{ id: 'p-2', name: 'web' }] } })

    const { result } = renderHook(() => useFriendlyProjects('p-1'), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(mockGet).toHaveBeenCalledWith('/projects/p-1/friends')
    expect(result.current.data?.friends).toEqual([{ id: 'p-2', name: 'web' }])
    expect(
      queryClient.getQueryData(['project-friends', 'p-1']),
    ).toEqual({ friends: [{ id: 'p-2', name: 'web' }] })
  })

  it('stays disabled without a project id', () => {
    const { result } = renderHook(() => useFriendlyProjects(undefined), {
      wrapper,
    })
    expect(result.current.fetchStatus).toBe('idle')
    expect(mockGet).not.toHaveBeenCalled()
  })
})

describe('useAddFriendlyProject', () => {
  it('posts friend_project_id and invalidates both sides of the symmetric link', async () => {
    mockPost.mockResolvedValue({ data: {} })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    const { result } = renderHook(() => useAddFriendlyProject('p-1'), { wrapper })
    result.current.mutate('p-2')
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(mockPost).toHaveBeenCalledWith('/projects/p-1/friends', {
      friend_project_id: 'p-2',
    })
    const keys = invalidate.mock.calls.map((c) => c[0]?.queryKey)
    expect(keys).toEqual([
      ['project-friends', 'p-1'],
      ['project-friends', 'p-2'],
      ['projects'],
    ])
  })

  it('propagates the API error instead of swallowing it', async () => {
    mockPost.mockRejectedValue({ response: { status: 409 } })

    const { result } = renderHook(() => useAddFriendlyProject('p-1'), { wrapper })
    result.current.mutate('p-2')
    await waitFor(() => expect(result.current.isError).toBe(true))
  })
})

describe('useRemoveFriendlyProject', () => {
  it('deletes the friend and invalidates both sides', async () => {
    mockDelete.mockResolvedValue({ data: undefined })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    const { result } = renderHook(() => useRemoveFriendlyProject('p-1'), {
      wrapper,
    })
    result.current.mutate('p-2')
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(mockDelete).toHaveBeenCalledWith('/projects/p-1/friends/p-2')
    const keys = invalidate.mock.calls.map((c) => c[0]?.queryKey)
    expect(keys).toEqual([
      ['project-friends', 'p-1'],
      ['project-friends', 'p-2'],
      ['projects'],
    ])
  })
})
