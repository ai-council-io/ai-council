import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { KnowledgeItem, KnowledgeListResponse } from '@/types/api'
import type { KnowledgeListQuery } from '../api/use-knowledge'

/**
 * The page leads a person to the drafts they wrote, wherever they wrote them (ADR-167).
 *
 * 2026-09-25: a client wrote six entries in Draft Mode from a task branch and found none of
 * them — the page opens on the default branch, and nothing on it said drafts existed
 * anywhere else. The hook test proves `useMyDrafts` asks for every branch; this one proves
 * the page asks the same question when the person presses the button, and that the button
 * is there on the two screens it is needed on: a populated list, and an empty one.
 *
 * The listing mock answers with drafts ONLY for the exact question — every branch, only
 * mine. A page that kept the picked branch, or dropped the owner filter, gets the ordinary
 * listing back, and the draft rows never appear.
 */

vi.mock('react-router', () => ({
  // The page reads `id`; an open entry would be the route's `entryType`/`entryId` (none here).
  useParams: () => ({ id: 'p1' }),
  useSearchParams: () => [new URLSearchParams(), () => {}],
  useNavigate: () => () => {},
  Navigate: () => null,
}))

const noopMutation = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false })

let ordinary: KnowledgeListResponse
let mine: KnowledgeListResponse
let myCount: KnowledgeListResponse | undefined
/** Every listing question the page asked, in order. */
const asked: { branch: string; showDrafts: boolean; onlyMyDrafts: boolean }[] = []

vi.mock('../api/use-knowledge', async (importOriginal) => {
  // The constant is the real one: the question under test is "every branch", and restating
  // its spelling here would let the page and this file agree on a wrong one.
  const { EVERY_BRANCH } = await importOriginal<typeof import('../api/use-knowledge')>()
  return {
    EVERY_BRANCH,
    useKnowledgePages: (_p: string, q: KnowledgeListQuery) => {
      const branch = q.branch ?? ''
      const onlyMyDrafts = q.onlyMyDrafts ?? false
      asked.push({ branch, showDrafts: q.includeDrafts ?? false, onlyMyDrafts })
      const exact = branch === EVERY_BRANCH && onlyMyDrafts
      const data = exact ? mine : ordinary
      return {
        first: data, entries: data.entries, isLoading: false,
        hasMore: false, isLoadingMore: false, loadMore: vi.fn(),
      }
    },
    useMyDrafts: () => ({ data: myCount }),
    useKnowledgeDetail: () => ({ data: undefined, isLoading: false }),
    useCreateKnowledge: noopMutation,
    useDeleteKnowledge: noopMutation,
    useUpdateKnowledge: noopMutation,
    useRestoreKnowledge: noopMutation,
    useRevalidateKnowledge: noopMutation,
    useApproveKnowledge: noopMutation,
  }
})

// Rendered as a marker, so the test can see it give way to "All branches".
vi.mock('@/features/branches/components/BranchPicker', () => ({
  BranchPicker: () => <div>branch picker</div>,
}))
vi.mock('./SeedPanel', () => ({ SeedPanel: () => null }))
vi.mock('./CreateKnowledgeDialog', () => ({ CreateKnowledgeDialog: () => null }))
vi.mock('@/features/telemetry/components/MostReadKnowledgePanel', () => ({
  MostReadKnowledgePanel: () => null,
}))
vi.mock('@/features/transfer/components/CopyToProjectDialog', () => ({
  CopyToProjectDialog: () => null,
}))

const { KnowledgePage } = await import('./KnowledgePage')

function item(fqn: string, title: string, over: Partial<KnowledgeItem> = {}): KnowledgeItem {
  return {
    fqn, type: 'note', title, format: 'markdown', tags: [], authors: [], linked_count: 0,
    created_at: null, updated_at: null, deleted_at: null, ...over,
  } as KnowledgeItem
}

function listing(entries: KnowledgeItem[]): KnowledgeListResponse {
  return { entries, total: entries.length, by_type: { note: entries.length } } as KnowledgeListResponse
}

const PUBLISHED = item('p1::knowledge/note/published', 'Published on the default branch')
const DRAFT_ON_TASK = item('p1::knowledge/note/d1', 'Draft written on a task branch', {
  is_draft: true, branches: ['PROJ-10722'],
})
const DRAFT_ON_MAIN = item('p1::knowledge/note/d2', 'Draft written on main', {
  is_draft: true, branches: ['main'],
})

function draw() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // A draft card carries tooltips (its badge and approval), provided at the app root.
  const wrap = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>
      <TooltipProvider>{children}</TooltipProvider>
    </QueryClientProvider>
  )
  return render(<KnowledgePage />, { wrapper: wrap })
}

describe('KnowledgePage — my drafts', () => {
  beforeEach(() => {
    asked.length = 0
    ordinary = listing([PUBLISHED])
    mine = listing([DRAFT_ON_TASK, DRAFT_ON_MAIN])
    myCount = listing([DRAFT_ON_TASK, DRAFT_ON_MAIN])
  })

  it('offers them with their count and lists them from every branch', () => {
    draw()
    // Control: before the press the page shows the ordinary view and no draft.
    expect(screen.getByText('Published on the default branch')).toBeInTheDocument()
    expect(screen.queryByText('Draft written on a task branch')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Show my drafts (2)' }))

    expect(screen.getByText('Draft written on a task branch')).toBeInTheDocument()
    expect(screen.getByText('Draft written on main')).toBeInTheDocument()
    expect(screen.queryByText('Published on the default branch')).not.toBeInTheDocument()
    // Each card names where its draft lives — the answer to "where did it go?".
    expect(screen.getByText('PROJ-10722')).toBeInTheDocument()
    // A branch cannot be picked while the listing spans them all, and the page says so.
    expect(screen.getByText('All branches')).toBeInTheDocument()
    expect(screen.queryByText('branch picker')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Hide my drafts' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('stays silent for a viewer with no drafts', () => {
    myCount = listing([])
    draw()
    expect(screen.getByText('Published on the default branch')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /my drafts/i })).not.toBeInTheDocument()
  })

  it('still leads to them when the default view is empty', () => {
    // The client's shape: nothing on the default branch, drafts on a task branch. The
    // toolbar hides with an empty view, so the empty state has to carry the way.
    ordinary = listing([])
    myCount = listing([DRAFT_ON_TASK])
    mine = listing([DRAFT_ON_TASK])
    draw()
    expect(screen.getByText('No knowledge entries')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Show my drafts (1)' }))

    expect(screen.getByText('Draft written on a task branch')).toBeInTheDocument()
  })

  it('says when the last one is approved, and leads back to the ordinary view', () => {
    const { rerender } = draw()
    fireEvent.click(screen.getByRole('button', { name: 'Show my drafts (2)' }))
    expect(screen.getByText('Draft written on main')).toBeInTheDocument()

    // Approval publishes the entry: it leaves the drafts listing and the count.
    mine = listing([])
    myCount = listing([])
    rerender(<KnowledgePage />)

    expect(screen.getByText('No drafts left')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show all entries' }))
    expect(screen.getByText('Published on the default branch')).toBeInTheDocument()
    expect(screen.getByText('branch picker')).toBeInTheDocument()
  })

  it('shows one kind of draft at a time', () => {
    // "Unreviewed" is the machine-written layer, a different listing. Pressing it while
    // my drafts are shown must leave my-drafts mode, not combine the two filters.
    draw()
    fireEvent.click(screen.getByRole('button', { name: 'Show my drafts (2)' }))
    fireEvent.click(screen.getByRole('button', { name: 'Show unreviewed' }))

    const last = asked[asked.length - 1]
    expect(last).toEqual({ branch: '', showDrafts: true, onlyMyDrafts: false })
    expect(screen.getByText('branch picker')).toBeInTheDocument()
  })
})
