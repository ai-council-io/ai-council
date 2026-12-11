import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import type { KnowledgeItem, KnowledgeListResponse } from '@/types/api'

/**
 * The page survives its own loading branch — the render nothing else performs.
 *
 * Every existing KnowledgePage test answers the listing hook with `isLoading: false`,
 * so the `if (isLoading) return <spinner>` early return above the render is never
 * taken and the component is only ever mounted in ONE of its two shapes. A hook
 * placed below that return then runs on the loaded render and not on the loading
 * one — different hook counts across two renders of the same instance, which React
 * refuses with error #310.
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

/** Flipped between renders, exactly as a real query resolves under the component. */
let loading = true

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
} as KnowledgeListResponse

vi.mock('../api/use-knowledge', () => ({
  useKnowledgePages: () => ({
    first: loading ? undefined : LISTING,
    entries: loading ? [] : LISTING.entries,
    isLoading: loading,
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
  })

  it('renders loading, then loaded, on one mounted instance', () => {
    // React throws #310 during the SECOND render, so the failure surfaces as a
    // thrown error out of `rerender` rather than as a missing element. Caught and
    // re-reported by hand, because the bare stack says only "Minified React error".
    const { rerender } = render(<KnowledgePage />, { wrapper: wrapper() })

    loading = false
    expect(() => rerender(<KnowledgePage />)).not.toThrow()

    // The control: without this the test would pass against a component that
    // rendered nothing at all on the second pass, which is a different failure
    // wearing the same green.
    expect(screen.getByText('The one entry')).toBeInTheDocument()
  })
})
