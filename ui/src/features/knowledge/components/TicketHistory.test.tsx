/**
 * R-KR-47 on the screen: an entry a ticket's distillation wrote reads as history — the ticket's
 * number and date — in the listing and above the body in the panel, and an entry a person wrote
 * carries neither. The history is the shape graph-service attaches (`claim_delivery.history_payload`).
 *
 * What turns these red: the badge or the notice missing on a ticket's entry; either shown on an
 * entry a person wrote; the notice below the body; a ticket link that is not the tracker's.
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import type { KnowledgeDetail, KnowledgeItem, TicketHistory } from '@/types/api'
import { DetailPanel } from './DetailPanel'
import { KnowledgeCard } from './KnowledgeCard'

const ONE: TicketHistory = {
  tickets: [{ number: '4412', url: 'https://tracker/issues/4412', date: '2026-09-14' }],
  written_at: '2026-09-20',
}

function item(history?: TicketHistory): KnowledgeItem {
  return {
    fqn: 'knowledge/note/fix',
    type: 'note',
    title: 'Ticket #4412: the import job',
    format: 'markdown',
    tags: [],
    linked_count: 0,
    created_at: null,
    updated_at: null,
    deleted_at: null,
    history,
  }
}

function detail(history?: TicketHistory): KnowledgeDetail {
  return {
    fqn: 'knowledge/note/fix',
    type: 'note',
    title: 'Ticket #4412: the import job',
    content: 'BODY of the note',
    format: 'markdown',
    tags: [],
    affected_patterns: [],
    created_at: null,
    updated_at: null,
    history,
  }
}

function renderPanel(d: KnowledgeDetail) {
  return render(
    <TooltipProvider>
      <DetailPanel
        detail={d}
        isLoading={false}
        isDeleted={false}
        editing={false}
        isSaving={false}
        onClose={() => {}}
        onStartEdit={() => {}}
        onCancelEdit={() => {}}
        onSave={() => {}}
        onDelete={() => {}}
        onRestore={() => {}}
      />
    </TooltipProvider>,
  )
}

describe('a ticket entry in the listing', () => {
  it('shows the tracker outcome and a stale note warning in the list and above the note', () => {
    const history = {
      ...ONE,
      tickets: [{
        ...ONE.tickets[0]!, status: 'Closed as not planned', ticket_newer: true,
        secondary: true, closed_with_proposed_tag: true,
      }],
    }
    const row = render(
      <TooltipProvider>
        <KnowledgeCard entry={item(history)} onDelete={() => {}} onEdit={() => {}} />
      </TooltipProvider>,
    )
    for (const text of ['Closed as not planned', 'ticket updated after note', 'not the primary note']) {
      expect(row.container.textContent).toContain(text)
    }
    row.unmount()
    const { container } = renderPanel(detail(history))
    expect(container.textContent).toContain('closed ticket still tagged proposed')
    expect(container.textContent).toMatch(/Closed as not planned.*ticket updated after note.*not the primary note.*BODY/)
  })

  it('carries its ticket as history', () => {
    render(
      <TooltipProvider>
        <KnowledgeCard entry={item(ONE)} onDelete={() => {}} onEdit={() => {}} />
      </TooltipProvider>,
    )
    expect(screen.getByText('history #4412')).toBeTruthy()
  })

  it('carries nothing when a person wrote the entry', () => {
    render(
      <TooltipProvider>
        <KnowledgeCard entry={item()} onDelete={() => {}} onEdit={() => {}} />
      </TooltipProvider>,
    )
    expect(screen.queryByText(/history/)).toBeNull()
  })
})

describe('a ticket entry in the panel', () => {
  it('says it is history, with the ticket and its date, above the body', () => {
    const { container } = renderPanel(detail(ONE))

    const notice = screen.getByText('Ticket history — not how the code works now')
    expect(screen.getByText(/Distilled from ticket #4412 \(updated 2026-09-14\), written 2026-09-20/)).toBeTruthy()
    const body = screen.getByText('BODY of the note')
    expect(notice.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    const link = container.querySelector('a[href="https://tracker/issues/4412"]')
    expect(link?.textContent).toBe('#4412')
  })

  it('says nothing of the kind for an entry a person wrote', () => {
    renderPanel(detail())
    expect(screen.queryByText(/Ticket history/)).toBeNull()
  })
})
