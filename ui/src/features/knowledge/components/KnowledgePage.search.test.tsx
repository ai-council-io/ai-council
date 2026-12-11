import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import type { KnowledgeItem, KnowledgeListResponse } from '@/types/api'
import type { KnowledgeListQuery } from '../api/use-knowledge'

/**
 * The wire between the search box and the server's answer (AF-118).
 *
 * Every other test in this change proves a half: that the hook sends
 * `name_match`, that the explainer reads the envelope, that the notice renders
 * it. This one proves the page joins them — that what the box asks is what the
 * page shows, and that a title match the server found is a row a person sees.
 * Without it the three halves can each be perfect while the page renders the
 * unfiltered listing.
 */

vi.mock('react-router', () => ({
  // The page reads `id`; an open entry would be the route's `entryType`/`entryId` (none here).
  useParams: () => ({ id: 'p1' }),
  useSearchParams: () => [new URLSearchParams(), () => {}],
  useNavigate: () => () => {},
  Navigate: () => null,
}))

const noopMutation = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false })

/** What each listing question is answered with, keyed by its search. */
const answers = new Map<string, KnowledgeListResponse>()
/** Every search the page asked the server, in order. */
const asked: string[] = []
const NO_ENTRIES: KnowledgeItem[] = []

// The loading->loaded transition (React #310) is NOT tested here: it lives in
// `KnowledgePage.loading-transition.test.tsx`, written by the session that caught
// the defect live and carrying a control this file would have to duplicate. Two
// files asserting one property is how they drift.
vi.mock('../api/use-knowledge', () => ({
  useKnowledgePages: (_p: string, q: KnowledgeListQuery) => {
    asked.push(q.search ?? '')
    const data = answers.get(q.search ?? '')
    return {
      first: data, entries: data?.entries ?? NO_ENTRIES, isLoading: false,
      hasMore: false, isLoadingMore: false, loadMore: vi.fn(),
    }
  },
  useKnowledgeDetail: () => ({ data: undefined, isLoading: false }),
  // The viewer's own drafts (ADR-167) have a test of their own: KnowledgePage.my-drafts.test.tsx.
  useMyDrafts: () => ({ data: undefined }),
  EVERY_BRANCH: '*',
  useCreateKnowledge: noopMutation,
  useDeleteKnowledge: noopMutation,
  useUpdateKnowledge: noopMutation,
  useRestoreKnowledge: noopMutation,
  useRevalidateKnowledge: noopMutation,
  useApproveKnowledge: noopMutation,
}))

// Panels with their own data hooks — out of scope here, and each would drag in
// a second query client's worth of mocking for nothing this test asserts.
vi.mock('@/features/branches/components/BranchPicker', () => ({ BranchPicker: () => null }))
vi.mock('./SeedPanel', () => ({ SeedPanel: () => null }))
vi.mock('./CreateKnowledgeDialog', () => ({ CreateKnowledgeDialog: () => null }))
vi.mock('@/features/telemetry/components/MostReadKnowledgePanel', () => ({
  MostReadKnowledgePanel: () => null,
}))
vi.mock('@/features/transfer/components/CopyToProjectDialog', () => ({
  CopyToProjectDialog: () => null,
}))

const { KnowledgePage } = await import('./KnowledgePage')

function item(fqn: string, title: string, tags: string[] = []): KnowledgeItem {
  return {
    fqn, type: 'note', title, format: 'markdown', tags, authors: [], linked_count: 0,
    // Required on KnowledgeItem, and `null` is the honest fixture value: these tests
    // drive title/tag matching and read no timestamp. Omitting them made the cast a
    // lie that the strict production build rejects and `tsc --noEmit` does not.
    created_at: null, updated_at: null, deleted_at: null,
  } as KnowledgeItem
}

function listing(entries: KnowledgeItem[], over: Partial<KnowledgeListResponse> = {}) {
  return { entries, total: entries.length, by_type: { note: entries.length }, ...over }
}

function draw() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrap = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  )
  return render(<KnowledgePage />, { wrapper: wrap })
}

/** The box debounces, so the committed query lands a tick later. */
async function typeSearch(text: string) {
  fireEvent.change(screen.getByPlaceholderText(/search titles or tags/i), {
    target: { value: text },
  })
}

describe('KnowledgePage — the search box asks the server', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    answers.clear()
    asked.length = 0
  })

  it('shows what the SERVER matched, not what the browser could match itself', async () => {
    // The acceptance case of the whole item: a person types `k8s` and reaches
    // an entry titled `kubernetes`. No client-side filter can produce this row
    // — the string is not in the title — so seeing it proves the page is
    // rendering the server's answer.
    answers.set('', listing([item('a', 'Kubernetes rollout'), item('b', 'Unrelated')]))
    answers.set('k8s', listing([item('a', 'Kubernetes rollout')]))
    draw()
    await typeSearch('k8s')
    // Waited on the DISAPPEARANCE, not the appearance. `Kubernetes rollout` is
    // in the base listing too, so waiting for it is satisfied before the search
    // has run at all — a vacuous control, and it passed on the first attempt
    // here while the page was still showing everything.
    await waitFor(() => {
      expect(screen.queryByText('Unrelated')).not.toBeInTheDocument()
    })
    expect(screen.getByText('Kubernetes rollout')).toBeInTheDocument()
    // The pair discriminates in both directions: a client-side substring filter
    // on `k8s` would have dropped BOTH rows, since neither title carries the
    // string the person typed.
  })

  it('shows a tag-only match the server answered, the box asking for titles AND tags', async () => {
    // `name_match` reads titles; the box reads "titles or tags". The tag half used to be
    // computed here over the whole base the page held. The base now stays on the server
    // (ADR-203), so the server answers both halves and the page must show what it said.
    answers.set('', listing([
      item('a', 'Telemetry ingest gap'),
      item('b', 'Weekly report coverage', ['telemetry']),
      item('c', 'Curation settling window', ['curation']),
    ]))
    answers.set('telemetry', listing([
      item('a', 'Telemetry ingest gap'),
      item('b', 'Weekly report coverage', ['telemetry']),
    ]))
    draw()
    await typeSearch('telemetry')
    // The third row is the one that must GO — without it this test is satisfied
    // before the search runs, because both survivors are in the base listing.
    await waitFor(() => {
      expect(screen.queryByText('Curation settling window')).not.toBeInTheDocument()
    })
    expect(screen.getByText('Telemetry ingest gap')).toBeInTheDocument()
    expect(screen.getByText('Weekly report coverage')).toBeInTheDocument()
    expect(asked).toContain('telemetry')
  })

  it('prints the server’s account of an empty page instead of “try another term”', async () => {
    answers.set('', listing([item('a', 'Something'), item('b', 'Else')]))
    answers.set('disk cleanup', {
      entries: [], total: 0, by_type: {},
      name_words: ['disk', 'cleanup'],
      partial_total: 14,
      word_hits: [{ word: 'disk', entries: 13 }, { word: 'cleanup', entries: 1 }],
    })
    draw()
    await typeSearch('disk cleanup')
    await waitFor(() => {
      expect(screen.getByTestId('search-notice')).toBeInTheDocument()
    })
    expect(screen.getByText(/disk, cleanup/)).toBeInTheDocument()
    expect(screen.getByText(/14 entries match at least one/)).toBeInTheDocument()
    expect(screen.getByText(/Narrowest of your words: .cleanup./)).toBeInTheDocument()
  })

  it('says nothing about a search nobody ran', async () => {
    answers.set('', listing([item('a', 'Something')]))
    draw()
    expect(screen.queryByTestId('search-notice')).not.toBeInTheDocument()
  })
})
