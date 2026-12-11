import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import {
  useApproveKnowledge,
  useCreateKnowledge,
  useDeleteKnowledge,
  useKnowledgeDetail,
  useRestoreKnowledge,
  useUpdateKnowledge,
  type WriterLine,
} from './use-knowledge'

/**
 * A write from the Knowledge page goes out from the writer's line (BR-1.4): the branch the page
 * reads, in the query parameter a read states it in. graph-service judges a write by an existing
 * entry from that line and refuses one the line cannot see (BR-1.2) — so a write that leaves
 * without it is judged from the default branch, whatever the person picked.
 */

const http = {
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  delete: vi.fn(),
}
vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: (...a: unknown[]) => http.get(...a),
    post: (...a: unknown[]) => http.post(...a),
    put: (...a: unknown[]) => http.put(...a),
    delete: (...a: unknown[]) => http.delete(...a),
  },
}))

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

const FQN = 'p1::knowledge/note/a'
const ON_FEAT_B: WriterLine = { branch: 'feat-b' }
const NO_BRANCH: WriterLine = { branch: '' }

/** Each write the page makes, the HTTP verb it goes out on, and how to make it. */
const WRITES = [
  {
    name: 'update',
    verb: 'put' as const,
    run: async (line: WriterLine) => {
      const { result } = renderHook(() => useUpdateKnowledge('p1', line), { wrapper })
      await act(() => result.current.mutateAsync({ fqn: FQN, data: { title: 't' } }))
    },
  },
  {
    name: 'delete',
    verb: 'delete' as const,
    run: async (line: WriterLine) => {
      const { result } = renderHook(() => useDeleteKnowledge('p1', line), { wrapper })
      await act(() => result.current.mutateAsync(FQN))
    },
  },
  {
    name: 'restore',
    verb: 'post' as const,
    run: async (line: WriterLine) => {
      const { result } = renderHook(() => useRestoreKnowledge('p1', line), { wrapper })
      await act(() => result.current.mutateAsync(FQN))
    },
  },
  {
    name: 'approve',
    verb: 'post' as const,
    run: async (line: WriterLine) => {
      const { result } = renderHook(() => useApproveKnowledge('p1', line), { wrapper })
      await act(() => result.current.mutateAsync(FQN))
    },
  },
  {
    name: 'create',
    verb: 'post' as const,
    run: async (line: WriterLine) => {
      const { result } = renderHook(() => useCreateKnowledge('p1', line), { wrapper })
      await act(() =>
        result.current.mutateAsync({
          type: 'note', title: 't', content: 'c', format: 'markdown', tags: [], affected_patterns: [],
        }),
      )
    },
  },
]

/** The request config the write went out with — the last argument of the call. */
function configOf(verb: 'get' | 'post' | 'put' | 'delete'): { params?: Record<string, string> } {
  const call = http[verb].mock.calls[0] as unknown[]
  return (call[call.length - 1] ?? {}) as { params?: Record<string, string> }
}

beforeEach(() => {
  for (const fn of Object.values(http)) {
    fn.mockReset()
    fn.mockResolvedValue({ data: {} })
  }
})

describe('a knowledge write carries the writer\'s line (BR-1.4)', () => {
  it.each(WRITES)('$name sends the branch the page reads', async ({ verb, run }) => {
    await run(ON_FEAT_B)
    expect(http[verb]).toHaveBeenCalledTimes(1)
    expect(configOf(verb).params).toEqual({ branch: 'feat-b' })
  })

  it.each(WRITES)('$name from the default view names no branch, as its read does', async ({ verb, run }) => {
    await run(NO_BRANCH)
    expect(http[verb]).toHaveBeenCalledTimes(1)
    expect(configOf(verb).params ?? {}).toEqual({})
  })

  it.each(WRITES)('$name keeps its address and body whatever the line', async ({ verb, run }) => {
    await run(ON_FEAT_B)
    const [path] = http[verb].mock.calls[0] as [string]
    expect(path.startsWith('/projects/p1/knowledge')).toBe(true)
    // The line travels in the query string, never inside the entry's address.
    expect(path).not.toContain('feat-b')
  })
})

/**
 * The open entry is read from the same line (BR-4.7): the branch decides which text of the entry comes back — its
 * own or a branch's revision (ADR-233) — and the `content_hash` an edit then sends is the one that line read.
 */
describe('the open entry is read from the writer\'s line', () => {
  it('sends the branch the page reads, in the query string', async () => {
    const { result } = renderHook(() => useKnowledgeDetail('p1', FQN, ON_FEAT_B), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(configOf('get').params).toEqual({ branch: 'feat-b' })
    const [path] = http.get.mock.calls[0] as [string]
    expect(path).not.toContain('feat-b')
  })

  it('names no branch from the default view', async () => {
    const { result } = renderHook(() => useKnowledgeDetail('p1', FQN, NO_BRANCH), { wrapper })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(configOf('get').params ?? {}).toEqual({})
  })

  it('reads again when the branch changes — each line has a text of its own', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const own = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    const { result, rerender } = renderHook(({ line }) => useKnowledgeDetail('p1', FQN, line), {
      wrapper: own,
      initialProps: { line: NO_BRANCH },
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    rerender({ line: ON_FEAT_B })
    await waitFor(() => expect(http.get).toHaveBeenCalledTimes(2))
  })
})
