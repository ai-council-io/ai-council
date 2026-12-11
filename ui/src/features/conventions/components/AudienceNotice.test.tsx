import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TooltipProvider } from '@/components/ui/tooltip'
import { ConventionCard } from './ConventionCard'
import type { ConventionItem } from '../api/use-conventions'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

function convention(overrides: Partial<ConventionItem> = {}): ConventionItem {
  return {
    fqn: 'p1::convention/no-smart-api-gateway',
    name: 'No smart API gateway',
    description: 'The gateway is a thin proxy.',
    severity: 'must',
    category: 'architecture',
    scope: 'project',
    enabled: true,
    bound_count: 0,
    ...overrides,
  }
}

function renderCard(c: ConventionItem) {
  return render(
    <TooltipProvider>
      <ConventionCard
        convention={c}
        onSelect={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
      />
    </TooltipProvider>,
  )
}

/**
 * A review rule is withheld from every authoring turn, so in a list that shows
 * nothing about audience it looks exactly like a rule the agent receives on
 * every prompt — and its absence from an author's context reads as a bug in
 * delivery rather than as the rule's own setting.
 */
describe('ConventionCard — audience badge', () => {
  it('marks a rule that only automatic review reads', () => {
    renderCard(convention({ audience: 'review' }))
    expect(screen.getByText('review only')).toBeInTheDocument()
  })

  it('marks a rule that both readers get', () => {
    renderCard(convention({ audience: 'both' }))
    expect(screen.getByText('review + authoring')).toBeInTheDocument()
  })

  it('says nothing about the ordinary case', () => {
    renderCard(convention({ audience: 'authoring' }))
    expect(screen.queryByText(/review/)).not.toBeInTheDocument()
  })

  /**
   * The discriminating input for the fallback: a server older than this axis
   * sends no `audience` at all, and the value it behaves as is `authoring`. A
   * component that rendered `undefined` as "review only" — or crashed — would
   * pass every test above.
   */
  it('reads a missing audience as authoring rather than as unknown', () => {
    renderCard(convention())
    expect(screen.queryByText(/review/)).not.toBeInTheDocument()
    expect(screen.getByText('No smart API gateway')).toBeInTheDocument()
  })
})
