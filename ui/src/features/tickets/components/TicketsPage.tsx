import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { Navigate, useNavigate, useParams, useSearchParams } from 'react-router'
import { ArrowLeft, Settings2, Ticket } from 'lucide-react'
import { ListPane } from '@/components/common/ListPane'
import { SplitView, WorkPage, WorkPageHeader } from '@/components/common/WorkPage'
import { useListReturn } from '@/components/common/use-list-return'
import { useMediaQuery } from '@/lib/use-media-query'
import { Button } from '@/components/ui/button'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { EmptyState } from '@/components/common/EmptyState'
import { ShowMoreRows } from '@/components/common/ShowMoreRows'
import { DebouncedSearchBox } from '@/components/common/DebouncedSearchBox'
import { cn } from '@/lib/utils'
import {
  useTicketDetail,
  useTicketPages,
  type TicketStatusCount,
  type TicketSummary,
} from '../api/use-tickets'
import { TicketSourcesSection } from './TicketSourcesSection'
import { TicketDetailPanel } from './TicketDetailPanel'
import { StatusPill } from './ticket-presentation'
import { distillTone } from '../lib/ticket-presentation'
import { TICKET_PARAM, ticketHref, ticketRef } from '../lib/ticket-link'
import { bindableSources } from '../api/ticket-providers'
import { useNamedTrackers } from '../api/use-ticket-providers'

const NO_STATUSES: TicketStatusCount[] = []

const TicketRow = memo(function TicketRow({
  ticket,
  selected,
  onSelect,
}: Readonly<{
  ticket: TicketSummary
  selected: boolean
  onSelect: (externalId: string) => void
}>) {
  return (
    <button
      type="button"
      data-list-entry={ticket.external_id}
      aria-current={selected || undefined}
      onClick={() => onSelect(ticket.external_id)}
      className={`w-full rounded-md border p-3 text-left transition-colors ${
        selected
          ? 'border-primary bg-accent ring-2 ring-primary/40'
          : 'border-border hover:bg-accent/50'
      }`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <span className="font-mono">{ticketRef(ticket.external_id)}</span>
            {ticket.tracker && <span>· {ticket.tracker}</span>}
          </div>
          <div className="mt-0.5 truncate font-medium">{ticket.subject || '(no subject)'}</div>
        </div>
        <StatusPill tone={distillTone(ticket.distill_state)} />
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        {ticket.status && (
          <span className="rounded bg-muted px-1.5 py-0.5 text-[11px]">{ticket.status}</span>
        )}
        {ticket.assignee && <span>· {ticket.assignee}</span>}
      </div>
    </button>
  )
})

/**
 * The loaded pages of the list — ONE element whether or not a ticket is open beside it (ADR-203),
 * so opening a ticket changes the classes around it and `selected` on two rows, never remounts
 * the rows.
 */
const TicketList = memo(function TicketList({
  tickets,
  selectedId,
  total,
  hasMore,
  isLoadingMore,
  onShowMore,
  onSelect,
}: Readonly<{
  tickets: TicketSummary[]
  selectedId: string | null
  total: number
  hasMore: boolean
  isLoadingMore: boolean
  onShowMore: () => void
  onSelect: (externalId: string) => void
}>) {
  return (
    <div className="space-y-2">
      {tickets.map((t) => (
        <TicketRow
          key={t.fqn || t.external_id}
          ticket={t}
          selected={t.external_id === selectedId}
          onSelect={onSelect}
        />
      ))}
      {/* A page that is a part of the filter says so, and offers the next one. */}
      <ShowMoreRows
        shown={tickets.length}
        total={total}
        hidden={hasMore ? Math.max(total - tickets.length, 1) : 0}
        onShowMore={onShowMore}
        loading={isLoadingMore}
      />
    </div>
  )
})

/** Keyed by the project: a search typed in one project does not follow the reader into another. */
// Names only the trackers this installation reads (ADR-230).
function BindUnderManageSources() {
  const sources = bindableSources(useNamedTrackers())
  return <>Bind {sources} under &quot;Manage sources&quot; and its tickets appear here once the poll runs.</>
}

export function TicketsPage() {
  // `/projects/<id>/tickets/<external-id>` — the last segment is the open ticket (ADR-203).
  const { id: projectId, ticketId } = useParams<{ id: string; ticketId?: string }>()
  return <TicketsBrowser key={projectId} projectId={projectId} ticketId={ticketId} />
}

function TicketsBrowser({
  projectId,
  ticketId,
}: Readonly<{ projectId: string | undefined; ticketId?: string }>) {
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState<string | null>(null)
  const [showSources, setShowSources] = useState(false)

  // The open ticket lives in the address, so a ticket is a link (ADR-203) — and it opens whether
  // or not the pages loaded so far hold it: the detail is read by its number. An old
  // `?ticket=<id>` link still opens and is redirected to the path below.
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const legacyTicket = searchParams.get(TICKET_PARAM)
  const selectedId = ticketId || legacyTicket || null
  // `useNavigate` is stable under the data router the app runs on, but not under `MemoryRouter`
  // (this page's tests), where its identity follows the pathname. Refs keep `selectTicket` — and
  // every memoised row's `onSelect` — stable across a selection.
  const navigateRef = useRef(navigate)
  const searchParamsRef = useRef(searchParams)
  useEffect(() => {
    navigateRef.current = navigate
    searchParamsRef.current = searchParams
  }, [navigate, searchParams])
  const selectTicket = useCallback(
    (externalId: string | null) => {
      const base = `/projects/${projectId}/tickets`
      const next = new URLSearchParams(searchParamsRef.current)
      next.delete(TICKET_PARAM)
      const queryString = next.toString()
      const withQuery = (path: string) => (queryString ? `${path}?${queryString}` : path)
      navigateRef.current(
        externalId ? withQuery(ticketHref(projectId, externalId)) : withQuery(base),
        { replace: true },
      )
    },
    [projectId],
  )

  const { first, tickets, isLoading, isRefreshing, hasMore, isLoadingMore, loadMore } = useTicketPages(
    projectId,
    { query, status: statusFilter },
  )
  const {
    data: detail,
    isLoading: detailLoading,
    error: detailError,
  } = useTicketDetail(projectId, selectedId)

  const showMore = useCallback(() => {
    void loadMore()
  }, [loadMore])

  const total = first?.total ?? 0
  const baseTotal = first?.base_total ?? total
  const statuses = first?.statuses ?? NO_STATUSES
  const narrowed = Boolean(query) || statusFilter !== null
  const fallbackSummary = selectedId
    ? tickets.find((t) => t.external_id === selectedId) ?? null
    : null
  const wide = useMediaQuery('(min-width: 64rem)', true)
  const { viewportRef, headingRef, detailRef } = useListReturn(selectedId, wide, isLoading || isRefreshing)

  // An old link (`?ticket=<id>`) is replaced by the ticket's own path; other parameters are kept.
  if (legacyTicket) {
    const target = ticketHref(projectId, legacyTicket)
    const rest = new URLSearchParams(searchParams)
    rest.delete(TICKET_PARAM)
    const queryString = rest.toString()
    return <Navigate to={queryString ? `${target}?${queryString}` : target} replace />
  }

  const tools = (
    <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
      <DebouncedSearchBox
        query={query}
        onCommit={setQuery}
        // Fits the field (w-80 less its icon and clear button, 254 px): the longer
        // "Search by #number or key, …" measured 299 px in Chrome and was cut.
        placeholder="Key, #number, subject or assignee…"
        className="w-full sm:w-80"
      />
      <Button
        variant={showSources ? 'secondary' : 'outline'}
        size="sm"
        onClick={() => setShowSources((v) => !v)}
        className="gap-1"
      >
        <Settings2 className="h-3.5 w-3.5" />
        Manage sources
      </Button>
    </div>
  )
  const header = (
    <WorkPageHeader title="Tickets" icon={<Ticket className="h-5 w-5 shrink-0" />}
      detailOpen={!!selectedId} focusRef={headingRef} tools={tools}>

        {/* Counts + status chips, all counted by the server over every ticket of the project.
            The chips are the base's statuses in the base's order with the search's counts, so
            none moves or vanishes while the reader types or clicks (zero is shown, not hidden).
            There is no per-source filter: a ticket node records its tracker, not its binding
            (ADR-112), so a filter by binding could only ever match nothing. */}
        {baseTotal > 0 && (
          <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
            <span className="tabular-nums">
              {narrowed
                ? `${total.toLocaleString()} of ${baseTotal.toLocaleString()} tickets`
                : `${baseTotal.toLocaleString()} tickets`}
            </span>

            <Button
              size="sm"
              aria-pressed={statusFilter === null}
              variant={statusFilter === null ? 'default' : 'outline'}
              className="h-7 px-2 text-xs"
              onClick={() => setStatusFilter(null)}
            >
              All
            </Button>
            {statuses.map((s) => (
              <Button
                key={s.status}
                size="sm"
                aria-pressed={statusFilter === s.status}
                variant={statusFilter === s.status ? 'default' : 'outline'}
                className={cn(
                  'h-7 gap-1.5 px-2 text-xs',
                  s.tickets === 0 && statusFilter !== s.status && 'opacity-60',
                )}
                onClick={() => setStatusFilter(statusFilter === s.status ? null : s.status)}
              >
                {s.status}
                <span className="tabular-nums opacity-70">{s.tickets.toLocaleString()}</span>
              </Button>
            ))}
          </div>
        )}

        {/* Sources management — bounded so a long binding list doesn't crowd
            out the ticket browser below. */}
        {showSources && projectId && (
          <div className="max-h-[45vh] overflow-y-auto">
            <TicketSourcesSection projectId={projectId} />
          </div>
        )}
    </WorkPageHeader>
  )

  const clearFilters = () => {
    setQuery('')
    setStatusFilter(null)
  }
  const list = (
    <ListPane label="Tickets list" viewportRef={viewportRef} busy={isLoading || isRefreshing}>
      {isLoading && !first ? <LoadingSpinner /> : tickets.length === 0 ? (
        <EmptyState
          icon={<Ticket className="h-12 w-12" />}
          title={baseTotal === 0 ? 'No tickets yet' : 'No matching tickets'}
          description={baseTotal === 0 ? <BindUnderManageSources />
            : 'Search by number, key, subject or assignee, or clear the filters.'}
          action={narrowed && <Button variant="outline" onClick={clearFilters}>Clear filters</Button>}
        />
      ) : (
        <TicketList tickets={tickets} selectedId={selectedId} total={total} hasMore={hasMore}
          isLoadingMore={isLoadingMore} onShowMore={showMore} onSelect={selectTicket} />
      )}
    </ListPane>
  )
  const detailPane = selectedId && (
    <div ref={detailRef} tabIndex={-1} className="flex h-full min-h-0 flex-col gap-2">
      <Button variant="ghost" size="sm" onClick={() => selectTicket(null)} aria-label="Back to tickets"
        data-list-back className="h-10 shrink-0 self-start lg:hidden">
        <ArrowLeft className="h-4 w-4" /> Tickets
      </Button>
      <div className="min-h-0 flex-1">
        <TicketDetailPanel projectId={projectId ?? ''} externalId={selectedId} detail={detail}
          fallback={fallbackSummary} isLoading={detailLoading} error={detailError}
          onClose={() => selectTicket(null)} />
      </div>
    </div>
  )
  return <WorkPage header={header}><SplitView list={list} detail={detailPane} /></WorkPage>
}

export default TicketsPage
