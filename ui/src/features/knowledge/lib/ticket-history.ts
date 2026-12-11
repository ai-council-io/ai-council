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

/** "#4412 (updated 2026-09-14), #12" — or null when no ticket is known by number. */
export function ticketsPhrase(history: TicketHistory): string | null {
  const named = history.tickets
    .filter((t) => t.number)
    .map((t) => `#${t.number}${t.date ? ` (updated ${t.date})` : ''}`)
  return named.length > 0 ? named.join(', ') : null
}
