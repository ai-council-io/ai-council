import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import type { KnowledgeItem, KnowledgeListResponse } from '@/types/api'

/**
 * The page survives its own loading branch — the render nothing else performs.
 *
 * The page used to exit early while the list loaded. A hook placed below that
 * return ran only on the loaded render, which React refuses with error #310.
 * The list now owns the spinner, so the surrounding layout can render both states.
 *
 * Measured 2026-08-26, and this is why the test exists rather than a reviewer's
 * note: with the defect present the whole `src/features/knowledge` suite — 54 tests
 * over 10 files — stayed GREEN, while the deployed Knowledge page went to its error
 * boundary ("Something went wrong · Minified React error #310") on every visit, for
 * every project. The failing frame in the browser was a `useMemo` in the
 * KnowledgePage chunk; nothing in-process could see it because nothing in-process
 * had ever rendered the loading branch.
 *
 * So the assertion is not about the spinner. It is that BOTH renders happen on ONE
 * mounted instance, in the order a real visit produces: loading first, loaded
 * second.
 */

vi.mock('react-router', () => ({
  // The page reads `id`; an open entry would be the route's `entryType`/`entryId` (none here).
  useParams: () => ({ id: 'p1' }),
  useSearchParams: () => [new URLSearchParams(), () => {}],
  useNavigate: () => () => {},
  Navigate: () => null,
}))

const RELEASE_BRANCH = 'release-2026-11-13-2015-x86-64-v2'

/** Flipped between renders, exactly as a real query resolves under the component. */
let loading = true
let refreshing = false

const noopMutation = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false })

const LISTING: KnowledgeListResponse = {
  entries: [
    {
      fqn: 'p1::knowledge/note/one',
      type: 'note',
      title: 'The one entry',
      format: 'markdown',
      tags: [],
      authors: [],
      linked_count: 0,
      created_at: null,
      updated_at: null,
      deleted_at: null,
    } as KnowledgeItem,
  ],
  total: 1,
  by_type: { note: 1 },
  out_of_scope: { total: 21, branches: [RELEASE_BRANCH] },
} as KnowledgeListResponse

vi.mock('../api/use-knowledge', () => ({
  useKnowledgePages: (_project: string, { branch }: { branch?: string }) => ({
    first: loading ? undefined : branch === RELEASE_BRANCH && !refreshing
      ? { ...LISTING, out_of_scope: { total: 356 } }
      : LISTING,
    entries: loading ? [] : LISTING.entries,
    isLoading: loading,
    isRefreshing: refreshing,
    hasMore: false,
    isLoadingMore: false,
    loadMore: vi.fn(),
  }),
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

// Panels with data hooks of their own: each would drag in a second query client's
// worth of mocking, and none of them is what this test is about.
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

function wrapper() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  )
}

describe('KnowledgePage across its own loading branch', () => {
  beforeEach(() => {
    loading = true
    refreshing = false
  })

  it('renders loading, then loaded, on one mounted instance', () => {
    // React throws #310 during the SECOND render, so the failure surfaces as a
    // thrown error out of `rerender` rather than as a missing element. Caught and
    // re-reported by hand, because the bare stack says only "Minified React error".
    const { rerender } = render(<KnowledgePage />, { wrapper: wrapper() })
    const list = screen.getByRole('region', { name: 'Knowledge entries' })
    expect(list).toHaveAttribute('aria-busy', 'true')

    loading = false
    expect(() => rerender(<KnowledgePage />)).not.toThrow()

    // The control: without this the test would pass against a component that
    // rendered nothing at all on the second pass, which is a different failure
    // wearing the same green.
    expect(screen.getByText('The one entry')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Knowledge entries' })).toBe(list)
    expect(list).not.toHaveAttribute('aria-busy')
  })

  it('labels the hidden count for the selected branch after its listing arrives', () => {
    loading = false
    const { rerender } = render(<KnowledgePage />, { wrapper: wrapper() })
    expect(screen.getByText('default-branch view')).toBeInTheDocument()
    expect(screen.getByText('21 entries')).toBeInTheDocument()

    refreshing = true
    fireEvent.click(screen.getByRole('button', { name: RELEASE_BRANCH }))
    expect(screen.getByText('The one entry')).toBeInTheDocument()
    expect(screen.queryByText('21 entries')).not.toBeInTheDocument()

    refreshing = false
    rerender(<KnowledgePage />)
    expect(screen.getByText(`view of ${RELEASE_BRANCH}`)).toBeInTheDocument()
    expect(screen.getByText('356 entries')).toBeInTheDocument()
  })
})
