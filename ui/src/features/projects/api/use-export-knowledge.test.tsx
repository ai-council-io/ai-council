import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const mockGet = vi.fn()

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: (...args: unknown[]) => mockGet(...args),
  },
}))

import { useExportKnowledge } from './use-export-knowledge'

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { mutations: { retry: false } },
  })
  return (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
}

// Stub DOM bits the hook reaches into.  jsdom provides
// `document.createElement` + `body.appendChild/removeChild` natively,
// but lacks `URL.createObjectURL` / `revokeObjectURL`.
const originalCreateObjectURL = URL.createObjectURL
const originalRevokeObjectURL = URL.revokeObjectURL
const createObjectURLCalls: Blob[] = []
const revokeObjectURLCalls: string[] = []

beforeEach(() => {
  mockGet.mockReset()
  createObjectURLCalls.length = 0
  revokeObjectURLCalls.length = 0
  URL.createObjectURL = vi.fn((blob: Blob) => {
    createObjectURLCalls.push(blob)
    return 'blob:mock-url'
  })
  URL.revokeObjectURL = vi.fn((url: string) => {
    revokeObjectURLCalls.push(url)
  })
})

afterEach(() => {
  URL.createObjectURL = originalCreateObjectURL
  URL.revokeObjectURL = originalRevokeObjectURL
})

describe('useExportKnowledge', () => {
  it('downloads the bundle and parses filename + counts from headers', async () => {
    const bundleText = '{"format_version":"1.0"}\n'
    const blob = new Blob([bundleText], { type: 'application/json' })
    mockGet.mockResolvedValue({
      data: blob,
      headers: {
        'content-disposition':
          'attachment; filename="ai-council-knowledge-test-12345678-20260526.json"',
        'x-ai-council-convention-count': '9',
        'x-ai-council-knowledge-count': '14',
        'x-ai-council-withheld':
          'convention_deleted_by_operator=2,knowledge_on_unlanded_branch=5',
      },
    })

    const { result } = renderHook(() => useExportKnowledge(), { wrapper })
    result.current.mutate({ projectId: 'proj-1' })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    // GET went to the canonical endpoint with blob responseType.
    expect(mockGet).toHaveBeenCalledWith(
      '/projects/proj-1/export-knowledge',
      expect.objectContaining({ responseType: 'blob' }),
    )

    // Result surfaces filename + counts.
    expect(result.current.data).toEqual({
      filename: 'ai-council-knowledge-test-12345678-20260526.json',
      conventionCount: 9,
      knowledgeCount: 14,
      byteSize: blob.size,
      withheld: [
        { reason: 'convention_deleted_by_operator', count: 2 },
        { reason: 'knowledge_on_unlanded_branch', count: 5 },
      ],
      // Absent header reads as "no", which is the safe direction: a bundle is
      // only announced as carrying everyone's drafts when the server says so.
      allDrafts: false,
    })

    // Download triggered: object URL created.
    expect(createObjectURLCalls).toHaveLength(1)
    expect(createObjectURLCalls[0]).toBe(blob)
    // Revoke is deferred via setTimeout (Safari cross-browser safe);
    // waitFor lets the macrotask fire before asserting cleanup.
    await waitFor(() =>
      expect(revokeObjectURLCalls).toEqual(['blob:mock-url']),
    )
  })

  it('falls back to default filename when Content-Disposition is missing', async () => {
    const blob = new Blob(['{}'], { type: 'application/json' })
    mockGet.mockResolvedValue({
      data: blob,
      headers: {
        // No content-disposition; counters default to 0.
      },
    })

    const { result } = renderHook(() => useExportKnowledge(), { wrapper })
    result.current.mutate({ projectId: 'proj-1' })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))

    expect(result.current.data?.filename).toBe('ai-council-knowledge.json')
    expect(result.current.data?.conventionCount).toBe(0)
    expect(result.current.data?.knowledgeCount).toBe(0)
  })

  it('propagates error when the request fails', async () => {
    mockGet.mockRejectedValue(new Error('network down'))

    const { result } = renderHook(() => useExportKnowledge(), { wrapper })
    result.current.mutate({ projectId: 'proj-1' })
    await waitFor(() => expect(result.current.isError).toBe(true))

    // Download was NOT triggered on failure.
    expect(createObjectURLCalls).toHaveLength(0)
  })

  it('revokes object URL only AFTER triggering the click (Safari order pin)', async () => {
    /*
     * Self-review pin: synchronous URL.revokeObjectURL BEFORE
     * link.click() would race with Safari's deferred download fetch
     * (empty download bug).  Pin chronological order via spies: the
     * revoke MUST come after createObjectURL + click.  Defended by
     * `setTimeout(..., 0)` in the implementation; this test would
     * fail if a future refactor moved revoke up the call stack.
     */
    const callOrder: string[] = []
    URL.createObjectURL = vi.fn((blob: Blob) => {
      callOrder.push('createObjectURL')
      createObjectURLCalls.push(blob)
      return 'blob:mock-url'
    })
    URL.revokeObjectURL = vi.fn((url: string) => {
      callOrder.push('revokeObjectURL')
      revokeObjectURLCalls.push(url)
    })
    // Spy on anchor click so we can record its position in the order.
    const realCreate = document.createElement.bind(document)
    vi.spyOn(document, 'createElement').mockImplementation((tag: string) => {
      const el = realCreate(tag) as HTMLAnchorElement
      if (tag === 'a') {
        const realClick = el.click.bind(el)
        el.click = () => {
          callOrder.push('click')
          realClick()
        }
      }
      return el
    })

    const blob = new Blob(['{}'], { type: 'application/json' })
    mockGet.mockResolvedValue({
      data: blob,
      headers: {
        'content-disposition': 'attachment; filename="x.json"',
      },
    })

    const { result } = renderHook(() => useExportKnowledge(), { wrapper })
    result.current.mutate({ projectId: 'proj-1' })
    await waitFor(() =>
      expect(revokeObjectURLCalls).toHaveLength(1),
    )

    // Chronological invariant: revoke comes AFTER click + createObjectURL.
    expect(callOrder).toEqual([
      'createObjectURL',
      'click',
      'revokeObjectURL',
    ])
  })
})

it('reports nothing withheld when the header is absent', async () => {
  // The header only appears when the policy actually discarded something, and a
  // 1.0-era gateway never sends it. Absent has to read as "nothing withheld"
  // rather than break the download.
  const blob = new Blob(['{}'], { type: 'application/json' })
  mockGet.mockResolvedValue({
    data: blob,
    headers: {
      'content-disposition': 'attachment; filename="b.json"',
      'x-ai-council-convention-count': '1',
      'x-ai-council-knowledge-count': '1',
    },
  })
  const { result } = renderHook(() => useExportKnowledge(), { wrapper })
  result.current.mutate({ projectId: 'proj-1' })
  await waitFor(() => expect(result.current.isSuccess).toBe(true))
  expect(result.current.data?.withheld).toEqual([])
})
