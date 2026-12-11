import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const mockGet = vi.fn()
const mockPost = vi.fn()

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: (...args: unknown[]) => mockGet(...args),
    post: (...args: unknown[]) => mockPost(...args),
  },
}))

const saveBlob = vi.fn()
vi.mock('@/lib/download', async (original) => ({
  ...(await original<typeof import('@/lib/download')>()),
  saveBlob: (...args: unknown[]) => saveBlob(...args),
}))

import { useOrphanData, usePurgeOrphan } from './use-orphan-data'
import { useDownloadProjectArchive, useProjectArchives } from './use-project-archives'

let queryClient: QueryClient

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}

beforeEach(() => {
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
})

afterEach(() => {
  mockGet.mockReset()
  mockPost.mockReset()
  saveBlob.mockReset()
})

describe('the orphan report (ADR-180)', () => {
  it('reads the sweep report', async () => {
    mockGet.mockResolvedValue({ data: { swept: false, orphans: [] } })
    const { result } = renderHook(() => useOrphanData(), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockGet).toHaveBeenCalledWith('/admin/orphan-data')
    expect(result.current.data?.swept).toBe(false)
  })

  it('a purge is asked of the orchestrator and refreshes the report', async () => {
    mockPost.mockResolvedValue({ data: { workflow_id: 'orphan-purge-p', started: true } })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const { result } = renderHook(() => usePurgeOrphan(), { wrapper })

    const accepted = await result.current.mutateAsync('0a8f1c52-6b1e-4d0f-9d5e-3f9a1b2c4d5e')

    expect(mockPost).toHaveBeenCalledWith(
      '/admin/orphan-data/0a8f1c52-6b1e-4d0f-9d5e-3f9a1b2c4d5e/purge',
    )
    expect(accepted.started).toBe(true)
    expect(invalidate.mock.calls.map(([f]) => f?.queryKey)).toContainEqual(['orphan-data'])
  })
})

describe('the archives of deleted projects', () => {
  it('lists them', async () => {
    mockGet.mockResolvedValue({ data: { archives: [] } })
    const { result } = renderHook(() => useProjectArchives(), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(mockGet).toHaveBeenCalledWith('/admin/project-archives')
  })

  it('saves a bundle under the name the server gave it', async () => {
    const bundle = new Blob(['{}'])
    mockGet.mockResolvedValue({
      data: bundle,
      headers: {
        'content-disposition':
          "attachment; filename=\"ai-council-knowledge-keycloak-0a8f1c52-20260927.json\"; " +
          "filename*=UTF-8''ai-council-knowledge-keycloak-0a8f1c52-20260927.json",
      },
    })
    const { result } = renderHook(() => useDownloadProjectArchive(), { wrapper })

    await result.current.mutateAsync('arch-1')

    expect(mockGet).toHaveBeenCalledWith('/admin/project-archives/arch-1/download', {
      responseType: 'blob',
    })
    expect(saveBlob).toHaveBeenCalledWith(
      bundle, 'ai-council-knowledge-keycloak-0a8f1c52-20260927.json',
    )
  })
})
