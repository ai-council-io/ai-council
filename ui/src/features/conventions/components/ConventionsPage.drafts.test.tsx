import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router'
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

const noopMutation = () => ({ mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false })
const readDetail = vi.fn((_projectId: string, fqn: string | null) => ({
  data: listing.conventions.find((item) => item.fqn === fqn),
  isLoading: false,
}))

let listing: ConventionListResponse

vi.mock('../api/use-conventions', () => ({
  useConventions: () => ({ data: listing, isLoading: false }),
  useConventionDetail: readDetail,
  useCreateConvention: noopMutation,
  useUpdateConvention: noopMutation,
  useDeleteConvention: noopMutation,
  useRebindConventions: noopMutation,
  useApproveConvention: noopMutation,
  isStaleEdit: () => false,
}))
vi.mock('./ConventionDetailPanel', () => ({
  ConventionDetailPanel: ({ onClose, onDelete }: { onClose: () => void; onDelete: () => void }) => (
    <>
      <button onClick={onClose}>Close convention</button>
      <button onClick={onDelete}>Open delete confirmation</button>
    </>
  ),
}))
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

function draw(path = '/projects/p1/conventions') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrap = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>
      <TooltipProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="/projects/:id/conventions/:conventionSlug?" element={children} />
          </Routes>
        </MemoryRouter>
      </TooltipProvider>
    </QueryClientProvider>
  )
  return render(<ConventionsPage />, { wrapper: wrap })
}

it('opens and closes a directly addressed convention even when the list is empty', () => {
  listing = page([])
  draw('/projects/p1/conventions/older-rule')
  expect(readDetail).toHaveBeenLastCalledWith('p1', 'p1::convention/older-rule')
  fireEvent.click(screen.getByRole('button', { name: 'Close convention' }))
  expect(readDetail).toHaveBeenLastCalledWith('p1', null)
})

describe('ConventionsPage — delete confirmation', () => {
  it.each([0, 2])('explains how to restore a published rule with %i bindings', (boundCount) => {
    listing = page([{ ...PUBLISHED_MUST, bound_count: boundCount }])
    draw('/projects/p1/conventions/Published%20must%20rule')
    fireEvent.click(screen.getByRole('button', { name: 'Open delete confirmation' }))

    const dialog = within(screen.getByRole('dialog', { name: 'Delete this convention?' }))
    expect(dialog.getByText('The convention will stop reaching agents. You can restore it from the deleted list.')).toBeInTheDocument()
    expect(dialog.queryByText(/permanently|cannot be undone|unbound/i)).not.toBeInTheDocument()
  })

  it('warns that deleting a draft is permanent', () => {
    listing = page([DRAFT_MUST])
    draw('/projects/p1/conventions/Draft%20must%20rule')
    fireEvent.click(screen.getByRole('button', { name: 'Open delete confirmation' }))

    const dialog = within(screen.getByRole('dialog', { name: 'Delete this convention?' }))
    expect(dialog.getByText('The draft will be permanently removed from the project.')).toBeInTheDocument()
    expect(dialog.getByText('This cannot be undone.')).toBeInTheDocument()
  })
})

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

  it('uses a native pressed button and restores the original rows when toggled off', () => {
    draw()
    const must = screen.getByRole('button', { name: '2 must' })
    expect(must.tagName).toBe('BUTTON')
    expect(must).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(must)
    expect(must).toHaveAttribute('aria-pressed', 'true')
    expect(screen.queryByText('Published note rule')).not.toBeInTheDocument()
    fireEvent.click(must)
    expect(must).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByText('Published note rule')).toBeInTheDocument()
  })

  it('retains the same list row and returns focus to it after closing the detail', () => {
    draw()
    const rule = screen.getByRole('button', { name: 'Published must rule' })
    fireEvent.click(rule)
    expect(screen.getByRole('button', { name: 'Published must rule' })).toBe(rule)
    fireEvent.click(screen.getByRole('button', { name: 'Close convention' }))
    expect(rule).toHaveFocus()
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
