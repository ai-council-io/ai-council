/**
 * The panel has to keep three inactive states apart, and the trap is that
 * `deleted_at` survives a restore on purpose — it is history, not current state.
 *
 * Testing the stamp alone (`detail.deleted_at && …`) therefore left a red
 * "Deleted on …" card sitting on a convention that was live again, one click
 * after Restore. The badge got this right because it tests `!enabled`; the
 * notice did not. Nothing in the type system connects the two, so these tests
 * pin the pairing: the badge and the notice appear and disappear together, and
 * both key on `enabled`, never on the stamp alone.
 *
 * Found by clicking Restore in the browser, not by reading the JSX.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TooltipProvider } from '@/components/ui/tooltip'
import { ConventionDetailPanel } from './ConventionDetailPanel'
import type { ConventionItem } from '../api/use-conventions'

const BASE: ConventionItem = {
  fqn: 'p::convention/probe',
  name: 'Probe rule',
  description: 'Body text of the probe rule.',
  severity: 'note',
  category: 'architecture',
  scope: 'project',
  enabled: true,
  authors: [],
  bound_count: 0,
}

function renderPanel(detail: ConventionItem, onRestore?: () => void) {
  return render(
    <TooltipProvider>
      <ConventionDetailPanel
        detail={detail}
        isLoading={false}
        editing={false}
        isSaving={false}
        onClose={vi.fn()}
        onStartEdit={vi.fn()}
        onCancelEdit={vi.fn()}
        onSave={vi.fn()}
        onDelete={vi.fn()}
        onRestore={onRestore}
      />
    </TooltipProvider>,
  )
}

describe('ConventionDetailPanel deleted state', () => {
  it('shows the badge and the notice together while the rule is deleted', () => {
    renderPanel({ ...BASE, enabled: false, deleted_at: '2026-08-13T09:00:00Z' })

    expect(screen.getByText('deleted')).toBeInTheDocument()
    expect(screen.getByText(/Deleted on/)).toBeInTheDocument()
  })

  it('drops both the moment the rule is restored, even though the stamp remains', () => {
    // Exactly the state Restore leaves behind: enabled again, stamp kept as history.
    renderPanel({ ...BASE, enabled: true, deleted_at: '2026-08-13T09:00:00Z' })

    expect(screen.queryByText('deleted')).not.toBeInTheDocument()
    expect(screen.queryByText(/Deleted on/)).not.toBeInTheDocument()
  })

  it('does not call a deleted rule deleted when policy retired it', () => {
    renderPanel({
      ...BASE,
      enabled: false,
      retired_by: 'council-default@v4',
      deleted_at: '2026-08-13T09:00:00Z',
    })

    expect(screen.queryByText(/Deleted on/)).not.toBeInTheDocument()
    expect(screen.getByText('retired')).toBeInTheDocument()
  })

  it('does not offer Restore on a retired rule that happens to carry a stamp', () => {
    // Restoring a retired rule is undone by the next default-set re-sync, so the
    // button would promise something the system takes back. The condition here
    // originally omitted `!retired_by` and did exactly that.
    renderPanel(
      {
        ...BASE,
        enabled: false,
        retired_by: 'council-default@v4',
        deleted_at: '2026-08-13T09:00:00Z',
      },
      vi.fn(),
    )

    expect(screen.queryByRole('button', { name: /restore/i })).not.toBeInTheDocument()
  })

  it('offers Restore instead of Delete only while deleted', () => {
    const onRestore = vi.fn()
    const { unmount } = renderPanel(
      { ...BASE, enabled: false, deleted_at: '2026-08-13T09:00:00Z' },
      onRestore,
    )
    expect(screen.getByRole('button', { name: /restore/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /delete/i })).not.toBeInTheDocument()
    unmount()

    renderPanel(BASE, onRestore)
    expect(screen.queryByRole('button', { name: /restore/i })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /delete/i })).toBeInTheDocument()
  })
})
