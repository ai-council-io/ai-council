import type { TicketHistory } from '@/types/api'

/**
 * What an entry a ticket's distillation wrote is (R-KR-47): history — what was done for a ticket
 * then, not how the code works now. graph-service attaches `history` to exactly those entries
 * (`claim_delivery.ticket_history`); every other entry carries none.
 *
 * The agent surfaces say it in one sentence (`formatters.history_sentence`, the Read hook's
 * `_history`); the screen splits it into a badge and a notice, with the same facts.
 */
export function ticketNumbers(history: TicketHistory | null | undefined): string[] | null {
  if (!history) return null
  return history.tickets.filter((t) => t.number).map((t) => t.number)
}

export function ticketsPhrase(history: TicketHistory, withDate = true): string | null {
  const named = history.tickets
    .filter((t) => t.number)
    .map((t) => {
      const facts = [
        t.status,
        withDate && t.date && `updated ${t.date}`,
        t.ticket_newer && 'ticket updated after note',
        t.secondary && 'not the primary note',
        t.closed_with_proposed_tag && 'closed ticket still tagged proposed',
        t.distill_state === 'pending' && 'note refresh pending',
        t.distill_state === 'stale' && 'ticket unavailable',
      ].filter(Boolean)
      return `#${t.number}${facts.length ? ` (${facts.join(', ')})` : ''}`
    })
  return named.length > 0 ? named.join(', ') : null
}
