import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { ConventionItem, ConventionListResponse } from '../api/use-conventions'

/**
 * The Drafts chip on the Conventions page, wired (ADR-167).
 *
 * The filter module's tests prove the arithmetic; this proves the page reads it: the chip
 * appears only when the rulebook holds a draft, pressing it leaves the viewer's drafts on
 * screen, the severity chips keep their places and count within the drafts, and the page
 * never strands a person on an empty list with an invisible filter.
 */

vi.mock('react-router', () => ({
  useParams: () => ({ id: 'p1' }),
}))

const noopMutation = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false })

let listing: ConventionListResponse

vi.mock('../api/use-conventions', () => ({
  useConventions: () => ({ data: listing, isLoading: false }),
  useConventionDetail: () => ({ data: undefined, isLoading: false }),
  useCreateConvention: noopMutation,
  useUpdateConvention: noopMutation,
  useDeleteConvention: noopMutation,
  useRebindConventions: noopMutation,
  useApproveConvention: noopMutation,
  isStaleEdit: () => false,
}))
vi.mock('./ConventionDetailPanel', () => ({ ConventionDetailPanel: () => null }))
vi.mock('./CreateConventionDialog', () => ({ CreateConventionDialog: () => null }))
vi.mock('@/features/transfer/components/CopyToProjectDialog', () => ({
  CopyToProjectDialog: () => null,
}))

const { ConventionsPage } = await import('./ConventionsPage')

function conv(name: string, over: Partial<ConventionItem> = {}): ConventionItem {
  return {
    fqn: `p1::convention/${name}`, name, description: `${name} body`, severity: 'must',
    category: 'architecture', scope: 'project', enabled: true, bound_count: 0, ...over,
  }
}

function page(conventions: ConventionItem[]): ConventionListResponse {
  return { conventions, total: conventions.length, total_bindings: 0 } as ConventionListResponse
}

const PUBLISHED_MUST = conv('Published must rule')
const PUBLISHED_NOTE = conv('Published note rule', { severity: 'note' })
const DRAFT_MUST = conv('Draft must rule', { is_draft: true })
const DRAFT_SHOULD = conv('Draft should rule', { severity: 'should', is_draft: true })

function draw() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrap = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>
      <TooltipProvider>{children}</TooltipProvider>
    </QueryClientProvider>
  )
  return render(<ConventionsPage />, { wrapper: wrap })
}

describe('ConventionsPage — the Drafts chip', () => {
  beforeEach(() => {
    listing = page([PUBLISHED_MUST, PUBLISHED_NOTE, DRAFT_MUST, DRAFT_SHOULD])
  })

  it('narrows the list to the viewer\'s drafts and keeps every severity chip, counted within them', () => {
    draw()
    // Control: before the press, published rules are listed.
    expect(screen.getByText('Published must rule')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '2 drafts' }))

    expect(screen.getByText('Draft must rule')).toBeInTheDocument()
    expect(screen.getByText('Draft should rule')).toBeInTheDocument()
    expect(screen.queryByText('Published must rule')).not.toBeInTheDocument()
    // `note` exists in the rulebook and not among the drafts: it stays, reading 0.
    expect(screen.getByText('0 note')).toBeInTheDocument()
    expect(screen.getByText('1 must')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '2 drafts' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('counts the drafts inside the chosen severity', () => {
    draw()
    fireEvent.click(screen.getByText('2 must'))
    expect(screen.getByRole('button', { name: '1 draft' })).toBeInTheDocument()
  })

  it('is absent from a rulebook without drafts', () => {
    listing = page([PUBLISHED_MUST, PUBLISHED_NOTE])
    draw()
    expect(screen.getByText('Published must rule')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /drafts?$/ })).not.toBeInTheDocument()
  })

  it('stays pressed at 0 after the last draft is approved, and the list leads back', () => {
    const { rerender } = draw()
    fireEvent.click(screen.getByRole('button', { name: '2 drafts' }))

    // Approval publishes both: they are no longer drafts.
    listing = page([PUBLISHED_MUST, PUBLISHED_NOTE,
      { ...DRAFT_MUST, is_draft: false }, { ...DRAFT_SHOULD, is_draft: false }])
    rerender(<ConventionsPage />)

    expect(screen.getByRole('button', { name: '0 drafts' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByText('No drafts left')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show all conventions' }))
    expect(screen.getByText('Draft must rule')).toBeInTheDocument()
    expect(screen.getByText('Published must rule')).toBeInTheDocument()
    // Nothing left to filter by, and not pressed: the chip leaves with the drafts.
    expect(screen.queryByRole('button', { name: /drafts?$/ })).not.toBeInTheDocument()
  })

  it('does not carry the filter into the deleted view', () => {
    listing = page([PUBLISHED_MUST, DRAFT_MUST,
      conv('Deleted rule', { enabled: false, deleted_at: '2026-09-20T09:00:00Z' })])
    draw()
    fireEvent.click(screen.getByRole('button', { name: '1 draft' }))
    fireEvent.click(screen.getByRole('button', { name: '1 deleted' }))
    expect(screen.getByText('Deleted rule')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Back to rulebook' }))
    // Back in the rulebook with the filter cleared: published rules are listed again.
    expect(screen.getByText('Published must rule')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '1 draft' })).toHaveAttribute('aria-pressed', 'false')
  })
})
