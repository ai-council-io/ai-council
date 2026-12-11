import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Mock the api-client so the hook hits an in-test stub instead of a
// real network — same hoist trick `use-tasks.test.tsx` uses.
const { mockedGet } = vi.hoisted(() => ({
  mockedGet: vi.fn(),
}))

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: mockedGet,
  },
}))

import { useTaskDiff, useTaskDiffEnrichment } from './use-task-diff'


function makeWrapper() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  }
}


function diffResponse(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    raw_diff: 'diff --git a/x b/x\n@@ -1 +1 @@\n+new\n',
    files: [
      {
        path: 'x',
        old_path: '',
        change_type: 'MODIFIED',
        lines_added: 1,
        lines_removed: 0,
        is_untracked: false,
      },
    ],
    files_changed: 1,
    lines_added: 1,
    lines_removed: 0,
    head_sha: 'abc1234',
    working_tree_hash: 'wt5678',
    base_commit: 'deadbeef',
    etag: 'task_workspace:t1:abc1234:wt5678',
    not_modified: false,
    ...overrides,
  }
}


function enrichmentResponse(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    file_to_fqn: [{ path: 'x', fqns: ['p::module/x'], provisional: false }],
    head_sha: 'abc1234',
    working_tree_hash: 'wt5678',
    etag: 'task_workspace:t1:abc1234:wt5678:enrichment',
    not_modified: false,
    ...overrides,
  }
}


// The gateway's answer to an etag-cache hit: identity only, every body key
// present and empty. Producer side: knowledge/note/7edf9e3947784a98984ec5784a5278ff
function notModifiedEnrichmentResponse(overrides: Partial<Record<string, unknown>> = {}) {
  return enrichmentResponse({
    file_to_fqn: [],
    applicable_conventions: [],
    smells_delta: [],
    impact_summary: {
      affected_entities_count: 0,
      total_dependent_count: 0,
      max_transitive_dependents: 0,
    },
    degraded: [],
    not_modified: true,
    ...overrides,
  })
}


describe('useTaskDiff', () => {
  beforeEach(() => {
    mockedGet.mockReset()
  })
  afterEach(() => {
    mockedGet.mockReset()
  })

  it('returns the diff body on the first fetch', async () => {
    mockedGet.mockResolvedValueOnce({ data: diffResponse() })
    const { result } = renderHook(() => useTaskDiff('t1'), {
      wrapper: makeWrapper(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data?.raw_diff).toContain('diff --git')
    expect(result.current.data?.etag).toBe('task_workspace:t1:abc1234:wt5678')
    // First call has no If-None-Match header.
    expect(mockedGet).toHaveBeenCalledTimes(1)
    const opts = mockedGet.mock.calls[0][1]
    expect(opts?.headers?.['If-None-Match']).toBeUndefined()
  })

  it('threads include_untracked + base_commit through the URL', async () => {
    mockedGet.mockResolvedValueOnce({ data: diffResponse() })
    renderHook(
      () => useTaskDiff('t1', { includeUntracked: false, baseCommit: 'anchor' }),
      { wrapper: makeWrapper() },
    )
    await waitFor(() => expect(mockedGet).toHaveBeenCalled())
    const url = mockedGet.mock.calls[0][0] as string
    expect(url).toContain('include_untracked=false')
    expect(url).toContain('base_commit=anchor')
  })

  it('skips the fetch when enabled=false', () => {
    renderHook(() => useTaskDiff('t1', { enabled: false }), {
      wrapper: makeWrapper(),
    })
    expect(mockedGet).not.toHaveBeenCalled()
  })

  it('skips the fetch when taskId is missing', () => {
    renderHook(() => useTaskDiff(undefined), { wrapper: makeWrapper() })
    expect(mockedGet).not.toHaveBeenCalled()
  })
})


describe('useTaskDiffEnrichment', () => {
  beforeEach(() => {
    mockedGet.mockReset()
  })
  afterEach(() => {
    mockedGet.mockReset()
  })

  it('returns the enrichment body on the first fetch', async () => {
    mockedGet.mockResolvedValueOnce({ data: enrichmentResponse() })
    const { result } = renderHook(() => useTaskDiffEnrichment('t1'), {
      wrapper: makeWrapper(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data?.etag).toContain(':enrichment')
    expect(result.current.data?.file_to_fqn).toHaveLength(1)
  })

  it('keeps the body when the server answers not_modified', async () => {
    const first = enrichmentResponse({
      smells_delta: [
        {
          smell_type: 'long_method',
          severity: 'high',
          description: 'Long method: alpha',
          file_path: 'x',
          entity_fqn: 'p::module/x',
        },
      ],
      impact_summary: {
        affected_entities_count: 7,
        total_dependent_count: 1,
        max_transitive_dependents: 1,
      },
    })
    mockedGet.mockResolvedValueOnce({ data: first })
    // The second open of the tab hits the etag cache: the server says
    // not_modified and suppresses the body. The hook must keep the body
    // the caller already has, not spread the zeros over it.
    mockedGet.mockResolvedValueOnce({
      data: enrichmentResponse({
        head_sha: 'def5678',
        not_modified: true,
        smells_delta: [],
        impact_summary: {
          affected_entities_count: 0,
          total_dependent_count: 0,
          max_transitive_dependents: 0,
        },
      }),
    })

    const { result } = renderHook(() => useTaskDiffEnrichment('t1'), {
      wrapper: makeWrapper(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    // Read `data` BEFORE the refetch: TanStack v5 re-renders only on result
    // props already read (tracked props), so a `data` first read after the
    // refetch never reaches `result.current` whatever the hook returns.
    expect(result.current.data?.head_sha).toBe('abc1234')
    expect(result.current.data?.impact_summary?.affected_entities_count).toBe(7)
    await result.current.refetch()

    // head_sha proves the SECOND response was applied; only then is the
    // body assertion discriminating (the old data would also pass).
    await waitFor(() => expect(result.current.data?.head_sha).toBe('def5678'))
    expect(mockedGet).toHaveBeenCalledTimes(2)
    expect(
      (mockedGet.mock.calls[1][1] as { headers?: Record<string, string> })
        ?.headers?.['If-None-Match'],
    ).toBe(first.etag)
    expect(result.current.data?.smells_delta).toHaveLength(1)
    expect(result.current.data?.impact_summary?.affected_entities_count).toBe(7)
  })

  it('keeps the degraded markers of the body it shows', async () => {
    // An incomplete read: the smell fetch failed, so its empty list means
    // "not checked", and the marker is what says so.
    const marker = {
      kind: 'smells_delta',
      target: 'p',
      detail: 'graph-service unavailable',
    }
    mockedGet.mockResolvedValueOnce({
      data: enrichmentResponse({ smells_delta: [], degraded: [marker] }),
    })
    // The etag-cache answer carries `degraded: []`: taking the markers from it
    // would turn "not checked" into "clean".
    mockedGet.mockResolvedValueOnce({
      data: notModifiedEnrichmentResponse({ head_sha: 'def5678' }),
    })

    const { result } = renderHook(() => useTaskDiffEnrichment('t1'), {
      wrapper: makeWrapper(),
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(result.current.data?.degraded).toEqual([marker])
    await result.current.refetch()

    await waitFor(() => expect(result.current.data?.head_sha).toBe('def5678'))
    expect(result.current.data?.degraded).toEqual([marker])
  })

  it('skips the fetch when disabled', () => {
    renderHook(() => useTaskDiffEnrichment('t1', { enabled: false }), {
      wrapper: makeWrapper(),
    })
    expect(mockedGet).not.toHaveBeenCalled()
  })
})
