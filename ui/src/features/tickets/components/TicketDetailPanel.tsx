import { Link as RouterLink } from 'react-router'
import { BookOpen, ExternalLink, History, Loader2, Paperclip, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Markdown } from '@/components/common/Markdown'
import { StatusPill } from './ticket-presentation'
import { distillTone } from '../lib/ticket-presentation'
import { AttachmentImage } from './AttachmentImage'
import { TicketText } from './TicketText'
import { TicketEvidenceSection } from './TicketEvidenceSection'
import type { TicketDetail, TicketSummary } from '../api/use-tickets'
import { answeredNotFound, extractApiError } from '@/lib/api-errors'
import { ticketProvider, trackerName } from '../api/ticket-providers'
import { ticketRef } from '../lib/ticket-link'

const IMAGE_EXT_RE = /\.(png|jpe?g|gif|webp|svg|bmp|avif)$/i

// Stable empty array so absent journals/attachments never mint a new reference
// on every render (React 19 render-stability idiom).
const EMPTY: never[] = []

function MetaRow({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex items-baseline gap-3 text-sm">
      <span className="w-24 shrink-0 text-xs uppercase tracking-wide text-muted-foreground">
        {label}
      </span>
      <span className="min-w-0 flex-1 break-words text-foreground">{value || '—'}</span>
    </div>
  )
}

function SectionLabel({
  icon: Icon,
  children,
}: {
  icon: typeof Paperclip
  children: React.ReactNode
}) {
  return (
    <div className="mb-1.5 flex items-center gap-1.5 text-xs uppercase tracking-wide text-muted-foreground">
      <Icon className="h-3.5 w-3.5" />
      {children}
    </div>
  )
}

function formatDate(iso: string): string {
  if (!iso) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString(undefined, {
        year: 'numeric',
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      })
}

/** Bytes → a compact human size ("2.4 MB"), or an em dash when unknown. */
function formatBytes(n: number): string {
  if (!n || n <= 0) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = n
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${unit === 0 ? value : value.toFixed(1)} ${units[unit]}`
}

/** Hours string ("2.5") → "2.5h"; an em dash when zero/unset/unparseable. */
function formatHours(raw: string): string {
  const n = Number.parseFloat(raw)
  if (!Number.isFinite(n) || n <= 0) return '—'
  return `${n}h`
}

// Progress is the one field worth a glance, not a read — a thin bar makes done_ratio scannable at
// a distance. Drawn only for a tracker that keeps it (`reportsProgress`): the others send no
// percent, and a 0 beside "Done" would read as "nothing done".
function ProgressRow({ provider, percent }: { provider: string; percent: number }) {
  if (!ticketProvider(provider)?.reportsProgress) return null
  return (
    <div className="flex items-center gap-3 text-sm">
      <span className="w-24 shrink-0 text-xs uppercase tracking-wide text-muted-foreground">
        Progress
      </span>
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted">
          <div className="h-full rounded-full bg-emerald-500 transition-all" style={{ width: `${percent}%` }} />
        </div>
        <span className="shrink-0 tabular-nums text-xs text-muted-foreground">{percent}%</span>
      </div>
    </div>
  )
}

/** done_ratio string → an integer percent clamped to 0..100. */
function doneRatioPercent(raw: string): number {
  const n = Number.parseInt(raw, 10)
  if (!Number.isFinite(n)) return 0
  return Math.max(0, Math.min(100, n))
}

/**
 * The panel of a ticket the loaded pages do not hold — opened by a link (`/tickets/53368`,
 * ADR-203) — while its detail is on its way, or after the server said it is not there. Never a
 * blank: a link to a ticket must say what became of it.
 */
function TicketPlaceholder({
  externalId,
  isLoading,
  error,
  onClose,
}: Readonly<{
  externalId: string
  isLoading: boolean
  error: unknown
  onClose: () => void
}>) {
  let message = `Ticket #${externalId} could not be loaded.`
  if (answeredNotFound(error)) {
    message = `Ticket #${externalId} is not among this project's tickets.`
  } else if (error) {
    message = `Ticket #${externalId} could not be loaded: ${extractApiError(error)}`
  }
  return (
    <div className="flex h-full flex-col overflow-hidden rounded-lg border bg-card" role="status">
      <div className="flex items-start justify-between gap-3 border-b px-4 py-3">
        <span className="font-mono text-xs text-muted-foreground">{ticketRef(externalId)}</span>
        <Button variant="ghost" size="icon" className="hidden lg:inline-flex" onClick={onClose} aria-label="Close ticket detail">
          <X className="h-4 w-4" />
        </Button>
      </div>
      <div className="flex items-center gap-2 px-4 py-4 text-sm text-muted-foreground">
        {isLoading ? (
          <>
            <Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" />
            Loading ticket {ticketRef(externalId)}…
          </>
        ) : (
          message
        )}
      </div>
    </div>
  )
}

/**
 * Right-hand drill-down for one ticket. The list row carries the summary; this
 * panel loads the full node (description included). ``fallback`` is the summary
 * row we already have, shown while the detail request is in flight so the panel
 * never blanks out on selection. A ticket opened by its link may have no row:
 * then the panel says it is loading it, or that it is not there.
 */
export function TicketDetailPanel({
  projectId,
  externalId,
  detail,
  fallback,
  isLoading,
  error = null,
  onClose,
}: {
  projectId: string
  externalId: string
  detail: TicketDetail | undefined
  fallback: TicketSummary | null
  isLoading: boolean
  error?: unknown
  onClose: () => void
}) {
  const t = detail ?? fallback
  if (!t) {
    return (
      <TicketPlaceholder
        externalId={externalId}
        isLoading={isLoading}
        error={error}
        onClose={onClose}
      />
    )
  }

  // Journals + attachments live only on the full detail node (the summary row
  // has neither); default to a stable empty array while detail is in flight.
  const journals = detail?.journals ?? EMPTY
  const attachments = detail?.attachments ?? EMPTY
  const attachmentNames = attachments.map((a) => a.filename)
  const estimated = detail ? formatHours(detail.estimated_hours) : '—'
  const spent = detail ? formatHours(detail.spent_hours) : '—'
  const doneRatio = detail ? doneRatioPercent(detail.done_ratio) : 0

  return (
    <div className="h-full min-w-0 overflow-y-auto rounded-lg border bg-card [overflow-wrap:anywhere]">
      <div className="flex items-start justify-between gap-3 border-b px-4 py-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <span className="font-mono">{ticketRef(t.external_id)}</span>
            {t.tracker && <span>· {t.tracker}</span>}
          </div>
          <h2 className="mt-0.5 text-lg font-semibold leading-snug break-words">
            {t.subject || '(no subject)'}
          </h2>
        </div>
        <Button variant="ghost" size="icon" className="hidden lg:inline-flex" onClick={onClose} aria-label="Close ticket detail">
          <X className="h-4 w-4" />
        </Button>
      </div>

      <div className="min-w-0 space-y-4 px-4 py-4">
        <div className="flex flex-wrap items-center gap-2">
          {t.status && (
            <StatusPill
              tone={{
                label: t.status,
                cls: 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300',
              }}
            />
          )}
          <StatusPill tone={distillTone(t.distill_state)} />
          {t.url && (
            <Button variant="outline" size="sm" asChild className="ml-auto gap-1">
              <a href={t.url} target="_blank" rel="noopener noreferrer">
                <ExternalLink className="h-3.5 w-3.5" />
                Open in {trackerName(t.source_id)}
              </a>
            </Button>
          )}
        </div>

        <div className="space-y-1.5">
          <MetaRow label="Priority" value={t.priority} />
          <MetaRow label="Assignee" value={t.assignee} />
          <MetaRow label="Author" value={t.author} />
          <MetaRow label="Created" value={formatDate(t.created_on)} />
          <MetaRow label="Updated" value={formatDate(t.updated_on)} />
        </div>

        {detail && (
          <div className="space-y-1.5 border-t pt-3">
            {detail.category && <MetaRow label="Category" value={detail.category} />}
            <ProgressRow provider={t.source_id} percent={doneRatio} />
            {estimated !== '—' && <MetaRow label="Estimated" value={estimated} />}
            {spent !== '—' && <MetaRow label="Spent" value={spent} />}
            {detail.start_date && <MetaRow label="Start" value={detail.start_date} />}
            {detail.due_date && <MetaRow label="Due" value={detail.due_date} />}
          </div>
        )}

        <div>
          <div className="mb-1.5 text-xs uppercase tracking-wide text-muted-foreground">
            Description
          </div>
          {isLoading && !detail ? (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" /> Loading description…
            </div>
          ) : detail && detail.description ? (
            <TicketText
              text={detail.description}
              provider={t.source_id}
              projectId={projectId}
              externalId={t.external_id}
              attachmentFilenames={attachmentNames}
              className="whitespace-pre-wrap break-words text-sm leading-relaxed text-foreground/90"
            />
          ) : (
            <p className="text-sm text-muted-foreground">No description.</p>
          )}
        </div>

        {attachments && attachments.length > 0 && (
          <div>
            <SectionLabel icon={Paperclip}>
              Attachments ({attachments.length})
            </SectionLabel>
            <ul className="space-y-2">
              {attachments.map((a, i) => (
                <li key={`${a.filename}-${i}`}>
                  <div className="flex items-baseline justify-between gap-3 text-sm">
                    <span
                      title={a.description || a.filename}
                      className="min-w-0 flex-1 truncate text-foreground"
                    >
                      {a.filename || '(unnamed file)'}
                    </span>
                    <span className="shrink-0 tabular-nums text-xs text-muted-foreground">
                      {formatBytes(a.filesize)}
                    </span>
                  </div>
                  {IMAGE_EXT_RE.test(a.filename) && (
                    <AttachmentImage
                      projectId={projectId}
                      externalId={t.external_id}
                      filename={a.filename}
                      className="mt-1 max-h-64 max-w-full rounded border border-border"
                    />
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}

        {journals && journals.length > 0 && (
          <div>
            <SectionLabel icon={History}>History ({journals.length})</SectionLabel>
            <ol className="space-y-3">
              {journals.map((j, i) => (
                <li key={i} className="border-l-2 border-border pl-3">
                  <div className="flex items-baseline justify-between gap-2 text-xs">
                    <span className="font-medium text-foreground/80">
                      {j.author || 'Unknown'}
                    </span>
                    <span className="shrink-0 text-muted-foreground">
                      {formatDate(j.created_on)}
                    </span>
                  </div>
                  {j.changes && j.changes.length > 0 && (
                    <ul className="mt-1 space-y-0.5">
                      {j.changes.map((c, ci) => (
                        <li
                          key={ci}
                          className="font-mono text-xs break-words text-muted-foreground"
                        >
                          {c}
                        </li>
                      ))}
                    </ul>
                  )}
                  {j.notes && (
                    <div className="mt-1">
                      <TicketText
                        text={j.notes}
                        provider={t.source_id}
                        projectId={projectId}
                        externalId={t.external_id}
                        attachmentFilenames={attachmentNames}
                        className="whitespace-pre-wrap break-words text-sm text-foreground/90"
                      />
                    </div>
                  )}
                </li>
              ))}
            </ol>
          </div>
        )}

        {/* What the ticket touched, and what that implies (AF-69/AF-70). Placed above
            the distilled note because it is what a person opens a ticket to find out;
            the note is the prose behind it. */}
        <TicketEvidenceSection projectId={projectId} externalId={t.external_id} />

        {/* The distilled note, folded in via (:KnowledgeEntry)-[:DISTILLED_FROM]->(:Ticket),
            read inline so the analyst gets the durable insight on the ticket itself. */}
        {t.distill_state === 'distilled' && <DistilledKnowledge projectId={projectId} detail={detail} />}
      </div>
    </div>
  )
}

/**
 * The note the ticket's distillation wrote. It asks no review marks on purpose: that note is the ticket's
 * history, which knowledge review never takes (R-KR-46), so it holds no review position — see
 * knowledge/decision/1d890983d15640a8bafbde5cf8a1004f.
 */
function DistilledKnowledge({ projectId, detail }: { projectId: string; detail: TicketDetail | undefined }) {
  return (
    <div data-testid="distilled-knowledge" className="rounded-md border border-emerald-500/30 bg-emerald-500/5 p-3">
      <div className="flex items-center gap-2 text-sm font-medium">
        <BookOpen className="h-4 w-4 text-emerald-600" />
        Distilled knowledge
      </div>
      {detail?.knowledge_content ? (
        <DistilledNote projectId={projectId} detail={detail} />
      ) : (
        <p className="mt-1 text-sm text-muted-foreground">
          This ticket has been distilled into the project&apos;s{' '}
          <RouterLink to={`/projects/${projectId}/knowledge`} className="underline">
            knowledge base
          </RouterLink>
          .
        </p>
      )}
    </div>
  )
}

/** The distilled note's title, the note itself and the way to the knowledge base. */
function DistilledNote({ projectId, detail }: { projectId: string; detail: TicketDetail }) {
  return (
    <>
      {detail.status && (
        <p className="mt-1 text-sm text-muted-foreground [overflow-wrap:anywhere]">
          Tracker status is {detail.status}. This note may describe an earlier status.
        </p>
      )}
      {detail.knowledge_title && (
        <p className="mt-2 text-sm font-medium text-foreground/90 [overflow-wrap:anywhere]">
          {detail.knowledge_title}
        </p>
      )}
      <Markdown
        content={detail.knowledge_content ?? ''}
        className="mt-1 text-sm [&_p]:mb-2.5 [&_p]:leading-relaxed [&_strong]:text-foreground [&_li]:leading-relaxed"
      />
      <RouterLink to={`/projects/${projectId}/knowledge`} className="mt-2 inline-block text-xs text-muted-foreground underline">
        Open in knowledge base
      </RouterLink>
    </>
  )
}
