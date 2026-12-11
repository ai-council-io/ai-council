import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TooltipProvider } from '@/components/ui/tooltip'
import { ConventionCard } from './ConventionCard'
import type { ConventionItem } from '../api/use-conventions'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

function convention(overrides: Partial<ConventionItem> = {}): ConventionItem {
  return {
    fqn: 'p1::convention/test-driven-development',
    name: 'Test-driven development',
    description: 'Write the failing test first.',
    severity: 'must',
    category: 'code',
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
 * The badge is the ONLY place that explains why a rule stops receiving updates
 * from Council's default set: someone reworded it, so Council refuses to
 * overwrite it. Without it, the admin sees an old wording and no reason — the
 * fact would live only in a container log.
 */
describe('ConventionCard — overrides-default badge', () => {
  it('badges a rule whose text diverged from the Council default', () => {
    renderCard(convention({ is_default_slot: true, overrides_default: true }))
    expect(screen.getByText('overrides default')).toBeInTheDocument()
  })

  it('does not badge an untouched default — nothing to explain', () => {
    renderCard(convention({ is_default_slot: true, overrides_default: false }))
    expect(screen.queryByText('overrides default')).not.toBeInTheDocument()
  })

  it('does not badge an ordinary convention that occupies no default slot', () => {
    renderCard(convention())
    expect(screen.queryByText('overrides default')).not.toBeInTheDocument()
  })
})
