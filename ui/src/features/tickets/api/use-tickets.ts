import { useMemo } from 'react'
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

// Reads the ``:Ticket`` graph projection back for the Tickets page (ADR-056).
// ticketing-service writes the nodes; these endpoints are a thin read over them.
// Every field crosses the graph query wire as a string (the servicer projects a
// map<string, string>), so all fields are optional strings and callers must
// guard for absent/empty values.

// distill_state vocabulary (knowledge/note/1149a495468347efa78da9a106d06e8a :Ticket):
//   "pending" | "distilled" | "failed" | "stale"
export type TicketDistillState =
  | 'pending'
  | 'distilled'
  | 'failed'
  | 'stale'
  | string

export interface TicketSummary {
  fqn: string
  external_id: string
  source_id: string
  tracker: string
  subject: string
  status: string
  priority: string
  assignee: string
  author: string
  url: string
  created_on: string
  updated_on: string
  distill_state: TicketDistillState
}

// One entry in a ticket's change history (a Redmine journal). The api-gateway
// parses the ``journals`` JSON node prop back into an array before returning.
export interface TicketJournal {
  author: string
  notes: string
  changes: string[] // canonical "field: old -> new" lines
  created_on: string // ISO-8601 UTC, or "" when the source omitted it
}

// A file attached to a ticket. The api-gateway parses the ``attachments`` JSON
// node prop back into an array. ``filesize`` is bytes (a real number here).
export interface TicketAttachment {
  filename: string
  filesize: number
  content_url: string
  description: string
  author: string
  created_on: string
}

// Detail adds the heavy ``description`` + ``content_hash`` fields, the display
// metadata (scalars still cross the wire as strings) and the full change
// history + attachments (arrays, parsed server-side from JSON node props).
export interface TicketDetail extends TicketSummary {
  description: string
  content_hash: string
  category: string
  done_ratio: string // percent complete as a string, e.g. "50"
  estimated_hours: string // hours as a string, e.g. "2.5" ("0.0" = unset)
  spent_hours: string
  start_date: string // Redmine date-only string, e.g. "2026-07-07"
  due_date: string
  journals: TicketJournal[]
  attachments: TicketAttachment[]
  // The distilled note folded in from (:KnowledgeEntry)-[:DISTILLED_FROM]->(:Ticket),
  // so the insight reads inline on the ticket. Null/absent until the ticket is
  // distilled (or if the linked note was removed).
  knowledge_fqn: string | null
  knowledge_title: string | null
  knowledge_content: string | null
  knowledge_format: string | null
}

/** One tracker status of the base, and how many of its tickets the search keeps (zero included). */
export interface TicketStatusCount {
  status: string
  tickets: number
}

/** One page of the listing, and what the whole filter holds (ADR-203). */
export interface TicketListResponse {
  tickets: TicketSummary[]
  /** Tickets the search and the status leave. */
  total: number
  offset: number
  limit: number
  has_more: boolean
  /** Tickets before any search or status — the M of "N of M". */
  base_total: number
  /** Every status of the base, in the base's order: chips neither move nor vanish. */
  statuses: TicketStatusCount[]
}

/** What the Tickets page asks the server: a ticket number or text, and a status. */
export interface TicketListQuery {
  /** `53368`, `#53368` (that ticket first, then numbers starting with it), or subject/assignee text. */
  query?: string
  status?: string | null
}

/** Tickets per page. A source holds tens of thousands (keycloak/keycloak: 20 545 issues): the
 *  page reads them a hundred at a time and the server searches all of them (ADR-203). */
export const TICKET_PAGE_SIZE = 100

const NO_TICKETS: TicketSummary[] = []

/**
 * The project's tickets, newest first, a page at a time, searched and filtered by the SERVER.
 *
 * Until ADR-203 the page read the newest 200 once and searched those in the browser, so a ticket
 * below them — keycloak #53368, 235th — could be neither scrolled to nor found.
 */
export function useTicketPages(projectId: string | undefined, q: TicketListQuery) {
  const search = (q.query ?? '').trim()
  const status = q.status ?? ''
  const query = useInfiniteQuery({
    // `['project', projectId, 'tickets']` first, so an invalidation of the project's tickets reaches it.
    queryKey: ['project', projectId, 'tickets', 'pages', search, status],
    queryFn: async ({ pageParam }) => {
      const params: Record<string, string | number> = { limit: TICKET_PAGE_SIZE, offset: pageParam }
      if (search) params.q = search
      if (status) params.status = status
      const resp = await apiClient.get<TicketListResponse>(`/projects/${projectId}/tickets`, { params })
      return resp.data
    },
    initialPageParam: 0,
    // A new search keeps the last answer on screen until its own lands: without it the new key
    // has no data, the page drops to a full-page spinner and unmounts the very box being typed
    // into (seen in Chrome, 2026-10-13).
    // Another project's answer is never a placeholder for this one's.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === projectId ? keepPreviousData(previous) : undefined,
    // The next page starts where the loaded rows end — counted, not assumed to be full pages.
    getNextPageParam: (last, pages) =>
      last.has_more ? pages.reduce((n, page) => n + page.tickets.length, 0) : undefined,
    enabled: Boolean(projectId),
    staleTime: 15_000,
  })
  const pages = query.data?.pages
  const tickets = useMemo(() => {
    if (!pages) return NO_TICKETS
    const seen = new Set<string>()
    const out: TicketSummary[] = []
    for (const page of pages) {
      for (const ticket of page.tickets) {
        const key = ticket.fqn || ticket.external_id
        if (seen.has(key)) continue
        seen.add(key)
        out.push(ticket)
      }
    }
    return out
  }, [pages])
  return {
    first: pages?.[0],
    tickets,
    isLoading: query.isLoading,
    /** The rows shown belong to the previous search; the new answer is on its way. */
    isRefreshing: query.isPlaceholderData,
    hasMore: query.hasNextPage,
    isLoadingMore: query.isFetchingNextPage,
    loadMore: query.fetchNextPage,
  }
}

export function useTicketDetail(
  projectId: string | undefined,
  externalId: string | null,
) {
  return useQuery<TicketDetail>({
    queryKey: ['project', projectId, 'ticket', externalId],
    queryFn: async () => {
      const resp = await apiClient.get(
        `/projects/${projectId}/tickets/${encodeURIComponent(externalId as string)}`,
      )
      return resp.data
    },
    enabled: Boolean(projectId) && Boolean(externalId),
  })
}
