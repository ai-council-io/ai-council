import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import {
  EVERY_BRANCH,
  KNOWLEDGE_PAGE_SIZE,
  useKnowledgePages,
  useKnowledgeSummary,
  useMyDrafts,
  type KnowledgeListQuery,
} from './use-knowledge'

const get = vi.fn()
vi.mock('@/lib/api-client', () => ({ apiClient: { get: (...a: unknown[]) => get(...a) } }))

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

type Params = Record<string, string>

function sent(call = 0): { path: string; params: Params } {
  const [path, config] = get.mock.calls[call] as [string, { params: Params }]
  return { path, params: config.params }
}

function row(fqn: string) {
  return { fqn, type: 'note', title: fqn, format: 'markdown', tags: [], linked_count: 0 }
}

describe('useKnowledgePages — the page reads the base one page at a time (ADR-203)', () => {
  beforeEach(() => {
    get.mockReset()
    get.mockResolvedValue({ data: { entries: [], total: 0, by_type: {} } })
  })

  it('asks for one page, never the whole base', async () => {
    // The defect: the page asked with no limit and got 3 251 entries (3.36 MB) back.
    renderHook(() => useKnowledgePages('p1', {}), { wrapper })
    await waitFor(() => expect(get).toHaveBeenCalled())
    const { path, params } = sent()
    expect(path).toBe('/projects/p1/knowledge')
    expect(params.limit).toBe(String(KNOWLEDGE_PAGE_SIZE))
    expect(Number(params.limit)).toBeGreaterThan(0)
    expect('offset' in params).toBe(false)
  })

  it('sends the search over titles and tags, so the server answers both halves', async () => {
    renderHook(() => useKnowledgePages('p1', { search: 'k8s' }), { wrapper })
    await waitFor(() => expect(get).toHaveBeenCalled())
    expect(sent().params.name_match).toBe('k8s')
    expect(sent().params.match_tags).toBe('true')
  })

  it('omits the search entirely when nothing was typed', async () => {
    renderHook(() => useKnowledgePages('p1', { search: '' }), { wrapper })
    await waitFor(() => expect(get).toHaveBeenCalled())
    expect('name_match' in sent().params).toBe(false)
    expect('match_tags' in sent().params).toBe(false)
  })

  it('sends the order the person picked', async () => {
    renderHook(() => useKnowledgePages('p1', { sortBy: 'title', sortDesc: false }), { wrapper })
    await waitFor(() => expect(get).toHaveBeenCalled())
    expect(sent().params.sort_by).toBe('title')
    expect(sent().params.sort_desc).toBe('false')
  })

  it('asks for the next page from where the loaded rows end, and shows a moved row once', async () => {
    const firstPage = Array.from({ length: KNOWLEDGE_PAGE_SIZE }, (_, i) => row(`e${i}`))
    get.mockResolvedValueOnce({
      data: { entries: firstPage, total: 150, by_type: { note: 150 }, has_more: true },
    })
    // The second page repeats one row of the first — an entry edited between the two requests.
    get.mockResolvedValueOnce({
      data: { entries: [row('e99'), row('e100'), row('e101')], total: 150, by_type: {}, has_more: false },
    })
    const { result } = renderHook(() => useKnowledgePages('p1', {}), { wrapper })
    await waitFor(() => expect(result.current.entries).toHaveLength(KNOWLEDGE_PAGE_SIZE))
    expect(result.current.hasMore).toBe(true)
    expect(result.current.first?.total).toBe(150)

    await act(async () => {
      await result.current.loadMore()
    })
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
    expect(sent(1).params.offset).toBe(String(KNOWLEDGE_PAGE_SIZE))
    await waitFor(() => expect(result.current.entries).toHaveLength(KNOWLEDGE_PAGE_SIZE + 2))
    expect(result.current.hasMore).toBe(false)
  })

  it('gives two different questions two different cache slots', async () => {
    // Sharing one slot would show whichever answer arrived first — and the envelope that
    // explains an empty page belongs to the search that produced it.
    const { rerender } = renderHook(
      ({ q }: { q: KnowledgeListQuery }) => useKnowledgePages('p1', q),
      { wrapper, initialProps: { q: { search: 'k8s' } as KnowledgeListQuery } },
    )
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1))
    rerender({ q: { search: 'k8s', sortBy: 'title', sortDesc: false } })
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
    rerender({ q: { search: 'k8s', sortBy: 'title', sortDesc: false, onlyMyDrafts: true } })
    await waitFor(() => expect(get).toHaveBeenCalledTimes(3))
  })
})

describe('useKnowledgePages — entries whose writer\'s branch was not measured (HK-D25 rule 8)', () => {
  beforeEach(() => {
    get.mockReset()
    get.mockResolvedValue({ data: { entries: [], total: 0, by_type: {} } })
  })

  it('asks for the unmeasured entries and the held ones with them, as the agent\'s filter does', async () => {
    renderHook(() => useKnowledgePages('p1', { onlyLineUnmeasured: true }), { wrapper })
    await waitFor(() => expect(get).toHaveBeenCalled())
    const { params } = sent()
    expect(params.only_line_unmeasured).toBe('true')
    expect(params.include_held).toBe('true')
  })

  it('leaves an ordinary listing without them, and without the held layer', async () => {
    renderHook(() => useKnowledgePages('p1', {}), { wrapper })
    await waitFor(() => expect(get).toHaveBeenCalled())
    expect('only_line_unmeasured' in sent().params).toBe(false)
    expect('include_held' in sent().params).toBe(false)
  })

  it('asks again when the filter turns on — the filter is part of the cache identity', async () => {
    const { rerender } = renderHook(
      ({ q }: { q: KnowledgeListQuery }) => useKnowledgePages('p1', q),
      { wrapper, initialProps: { q: {} as KnowledgeListQuery } },
    )
    await waitFor(() => expect(get).toHaveBeenCalledTimes(1))
    rerender({ q: { onlyLineUnmeasured: true } })
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
  })
})

describe('useKnowledgeSummary — counts without rows', () => {
  beforeEach(() => {
    get.mockReset()
    get.mockResolvedValue({ data: { entries: [], total: 0, by_type: {}, base_total: 0 } })
  })

  it('asks for a single entry: the counts are the server\'s', async () => {
    renderHook(() => useKnowledgeSummary('p1'), { wrapper })
    await waitFor(() => expect(get).toHaveBeenCalled())
    expect(sent().params.limit).toBe('1')
  })
})

describe('useMyDrafts — the caller\'s own drafts, from every branch', () => {
  beforeEach(() => {
    get.mockReset()
    get.mockResolvedValue({ data: { entries: [], total: 0, by_type: {} } })
  })

  it('asks for only the caller\'s drafts, across every branch, as a count', async () => {
    // The 2026-09-25 report: six drafts sat on a feature branch while the page read the
    // default one. The count is only honest if it is asked of every branch.
    renderHook(() => useMyDrafts('p1'), { wrapper })
    await waitFor(() => expect(get).toHaveBeenCalled())
    const { path, params } = sent()
    expect(path).toBe('/projects/p1/knowledge')
    expect(params.only_my_drafts).toBe('true')
    expect(params.branch).toBe(EVERY_BRANCH)
    expect(params.limit).toBe('1')
    // The machine-written layer is a different thing and is not asked for here.
    expect('include_drafts' in params).toBe(false)
  })

  it('leaves an ordinary listing un-narrowed', async () => {
    // Control: the narrowing is sent only when asked for.
    renderHook(() => useKnowledgePages('p1', {}), { wrapper })
    await waitFor(() => expect(get).toHaveBeenCalled())
    expect('only_my_drafts' in sent().params).toBe(false)
  })
})

describe('useKnowledgePages — a new search keeps the page on screen (ADR-203)', () => {
  beforeEach(() => {
    get.mockReset()
  })

  it('keeps the last answer while the next one is on its way', async () => {
    // Seen in Chrome 2026-10-13: a committed search changed the query key, the new key had no
    // data, and the page swapped itself — search box included — for a full-page spinner. Letters
    // typed in that moment went nowhere.
    let release: (v: unknown) => void = () => {}
    get.mockResolvedValueOnce({ data: { entries: [row('a')], total: 1, by_type: {}, has_more: false } })
    get.mockImplementationOnce(() => new Promise((resolve) => { release = resolve }))
    const { result, rerender } = renderHook(
      ({ search }: { search: string }) => useKnowledgePages('p1', { search }),
      { wrapper, initialProps: { search: '' } },
    )
    await waitFor(() => expect(result.current.entries).toHaveLength(1))

    rerender({ search: 'gzip' })
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
    expect(result.current.isLoading).toBe(false)
    expect(result.current.first).toBeDefined()
    expect(result.current.isRefreshing).toBe(true)

    await act(async () => {
      release({ data: { entries: [row('g')], total: 1, by_type: {}, has_more: false } })
    })
    await waitFor(() => expect(result.current.entries.map((e) => e.fqn)).toEqual(['g']))
    expect(result.current.isRefreshing).toBe(false)
  })
})
