import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useEffect } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router'
import type { KnowledgeItem, KnowledgeListResponse } from '@/types/api'

/**
 * The Knowledge page stays responsive whatever the base's size (ADR-203).
 *
 * Measured 2026-10-12 on keycloak (3 251 listed entries) in Chromium: every keystroke in the
 * search box blocked the page ~1.1 s and a click on an entry ~3.5 s. Three causes, one test each:
 *
 * - every entry was in the DOM at once — now one page of 100, the rest behind "Show more";
 * - every keystroke re-rendered every card — the box now keeps its own state;
 * - opening an entry switched the list into another branch of the JSX, so React unmounted and
 *   mounted every card again — the list is now one element in both layouts.
 *
 * Cards are counted through `AuthorBadges`, a child every card here renders: its renders are the
 * card's renders, its mounts the card's mounts. This is a property of rendering, so it is held
 * here; the time it costs a real browser is measured by `e2e/knowledge-responsiveness.spec.ts`.
 */

/** Ten times the largest measured base (`tests/scale_profile.py`: 3 350 on 2026-10-12). */
const BASE = 33_500
const PAGE = 100

let renders = 0
let mounts = 0
vi.mock('@/components/common/AuthorBadges', () => ({
  AuthorBadges: () => {
    renders += 1
    useEffect(() => {
      mounts += 1
    }, [])
    return null
  },
}))

// A REAL router: an opened entry is written into the address as its own path (ADR-203), so a page
// rendered without one could not open anything — and the no-op setter this file used to mock
// would have measured a page that never changes, exactly where the properties below are decided.

// One object per hook, as TanStack Query's own `mutate` is stable across renders (`useCallback`
// over its observer): a fresh one per render would hand every card new callbacks and measure the
// mock instead of the page.
const stableMutation = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false }
const noopMutation = () => stableMutation
const loadMore = vi.fn()

function item(i: number): KnowledgeItem {
  return {
    fqn: `p1::knowledge/note/e${i}`, type: 'note', title: `Entry ${i}`, format: 'markdown',
    tags: [], authors: [{ id: 'u1', name: 'A' }], linked_count: 0,
    created_at: null, updated_at: null, deleted_at: null,
  } as unknown as KnowledgeItem
}

/** One answer per search, built once: the page must not be handed a new array per render. */
const firstPage = Array.from({ length: PAGE }, (_, i) => item(i))
const envelope: KnowledgeListResponse = {
  entries: firstPage, total: BASE, base_total: BASE, by_type: { note: BASE }, has_more: true,
}
const answer = { first: envelope, entries: firstPage, isLoading: false, hasMore: true, isLoadingMore: false, loadMore }

vi.mock('../api/use-knowledge', () => ({
  useKnowledgePages: () => answer,
  useKnowledgeDetail: () => ({ data: undefined, isLoading: true }),
  useMyDrafts: () => ({ data: undefined }),
  EVERY_BRANCH: '*',
  KNOWLEDGE_PAGE_SIZE: 100,
  useCreateKnowledge: noopMutation,
  useDeleteKnowledge: noopMutation,
  useUpdateKnowledge: noopMutation,
  useRestoreKnowledge: noopMutation,
  useRevalidateKnowledge: noopMutation,
  useApproveKnowledge: noopMutation,
}))

vi.mock('@/features/branches/components/BranchPicker', () => ({ BranchPicker: () => null }))
vi.mock('./SeedPanel', () => ({ SeedPanel: () => null }))
vi.mock('./CreateKnowledgeDialog', () => ({ CreateKnowledgeDialog: () => null }))
vi.mock('./RequirementCoveragePanel', () => ({ RequirementCoveragePanel: () => null }))
vi.mock('@/features/telemetry/components/MostReadKnowledgePanel', () => ({
  MostReadKnowledgePanel: () => null,
}))
vi.mock('@/features/transfer/components/CopyToProjectDialog', () => ({
  CopyToProjectDialog: () => null,
}))

const { KnowledgePage } = await import('./KnowledgePage')

function draw() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/projects/p1/knowledge']}>
        <Routes>
          <Route path="/projects/:id/knowledge/:entryType?/:entryId?" element={<KnowledgePage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('KnowledgePage — responsive whatever the base size', () => {
  beforeEach(() => {
    renders = 0
    mounts = 0
    loadMore.mockReset()
    vi.useFakeTimers({ shouldAdvanceTime: false })
  })

  it('holds one page in the DOM and says how much of the base it shows', () => {
    draw()
    expect(screen.getAllByRole('heading', { level: 3 })).toHaveLength(PAGE)
    expect(screen.getByText(`Showing ${PAGE} of ${BASE}`)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /show 100 more/i }))
    expect(loadMore).toHaveBeenCalledTimes(1)
  })

  it('does not re-render the cards on a keystroke', () => {
    draw()
    const before = renders
    expect(before).toBeGreaterThanOrEqual(PAGE)
    const box = screen.getByPlaceholderText(/search titles or tags/i)
    for (const text of ['g', 'gz', 'gzi', 'gzip']) {
      fireEvent.change(box, { target: { value: text } })
    }
    expect(box).toHaveValue('gzip')
    expect(renders - before).toBe(0)
  })

  it('opens an entry without mounting the list again', () => {
    draw()
    expect(mounts).toBe(PAGE)
    act(() => {
      fireEvent.click(screen.getByText('Entry 7'))
    })
    // The panel is up at once — here in its loading state.
    expect(screen.getByTestId('knowledge-detail')).toBeInTheDocument()
    expect(mounts, 'every card was unmounted and mounted again').toBe(PAGE)
    // Only the card whose `selected` changed is drawn again.
    expect(renders).toBeLessThanOrEqual(PAGE + 2)
  })
})
