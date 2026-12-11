import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

// The advice report for one ticket (AF-70). Computed by rag-service from the graph —
// no LLM — and rendered here in the same shape the `recommend_for_ticket` MCP tool
// renders, because a signal computed once and worded twice is how two surfaces start
// disagreeing about the same ticket.

/** One resolved code entity the ticket touched, via a `:MENTIONS` edge (AF-69). */
export interface TicketCodeArea {
  external_id: string
  fqn: string
  name: string
  kind: string
  file_path: string
  /** Which evidence produced the link — "distilled" today. */
  source: string
  /** FQN of the knowledge entry that justifies the link. */
  via: string
}

/**
 * Why a ticket links to no code. Four causes that used to look identical from
 * outside, each needing a different fix — see `graph_service.domain.ticket_links`.
 */
export type TicketEmptinessReason =
  | 'linked'
  | 'not_distilled'
  | 'no_patterns'
  | 'topic_word'
  | 'no_match'
  | 'ticket_not_found'
  | 'unread'
  | 'unknown'
  | string

export interface TicketEmptiness {
  reason: TicketEmptinessReason
  /** The sentence a person can act on. Empty when there is nothing to act on. */
  what_to_do: string
  patterns: string[]
  /** How many entities each unresolved pattern matched — 0 vs "too many". */
  pattern_matches: Record<string, number>
  distill_state: string
}

export interface TicketConvention {
  fqn: string
  name: string
  severity: string
  description: string
  files: string[]
}

export interface TicketRisk {
  severity: string
  type?: string
  kind?: string
  source?: string
  description?: string
  message?: string
  file_path: string
  origin: string
}

export interface RelatedTicket {
  external_id: string
  subject: string
  status: string
  url: string
  /** How many of this ticket's code areas the other one also touched. */
  shared: number
}

export interface AdviceStep {
  severity: string
  title: string
  detail: string
}

/** A read that failed, declared rather than rendered as absence (AM-1.6.b). */
export interface DegradedSource {
  kind: string
  target: string
  detail: string
}

export interface TicketAdvice {
  ticket: { external_id: string; subject: string; status: string; url: string } | null
  code: TicketCodeArea[]
  files_enriched: number
  files_total: number
  emptiness: TicketEmptiness
  conventions: TicketConvention[]
  risks: TicketRisk[]
  knowledge: { fqn: string; title: string }[]
  co_change: { file_path?: string; fqn?: string }[]
  related_tickets: RelatedTicket[]
  advice: AdviceStep[]
  degraded?: DegradedSource[]
}

/**
 * Advice for one ticket. Enabled only once a ticket is selected; kept fresh for a
 * minute because the underlying links only move when the ticket sweep reconciles them.
 */
export function useTicketAdvice(projectId: string, externalId: string | null) {
  return useQuery<TicketAdvice>({
    queryKey: ['projects', projectId, 'tickets', externalId, 'advice'],
    queryFn: async () => {
      const resp = await apiClient.get(
        `/projects/${projectId}/tickets/${encodeURIComponent(externalId ?? '')}/advice`,
      )
      return resp.data
    },
    enabled: Boolean(projectId && externalId),
    staleTime: 60_000,
  })
}
