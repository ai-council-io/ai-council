import { AlertTriangle, Combine, History } from 'lucide-react'

import { formatAbsoluteDate } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import type { ContradictionItem, KnowledgeDetail, TicketHistory } from '@/types/api'
import { ticketsPhrase } from '../lib/ticket-history'
import type { ShownText } from '../lib/revision-marks'
import { LineMarksNotice } from './LineMarksNotice'
import { ReviewMarksNotice } from './ReviewMarks'
import { LineTextsList, RevisionConflictNotice, RevisionTextNotice } from './RevisionMarks'
import { UncommittedWorkNotice } from './UncommittedWorkNotice'

/**
 * An entry a ticket's distillation wrote, said for what it is (R-KR-47): what was done for the
 * ticket then, not how the code works now. Neutral rather than a warning — the entry is not wrong,
 * it is history — and above the body, where every caveat about an entry goes.
 */
function TicketHistoryNotice({ history }: { history: TicketHistory | null | undefined }) {
  if (!history) return null
  const named = ticketsPhrase(history)
  const linked = history.tickets.filter((t) => t.number && t.url)
  return (
    <div className="rounded-md border-l-2 border-l-foreground/40 bg-muted/40 px-3 py-2 text-sm">
      <p className="flex items-center gap-1.5 font-medium">
        <History className="h-4 w-4 shrink-0" />
        Ticket history — not how the code works now
      </p>
      <p className="mt-1 text-muted-foreground">
        Distilled from {named ? `ticket${history.tickets.length > 1 ? 's' : ''} ${named}` : 'a ticket'}
        {history.written_at ? `, written ${history.written_at}` : ''}. It records what was done then;
        read the code for how it works today.
      </p>
      {linked.length > 0 && (
        <p className="mt-1 flex flex-wrap gap-x-3 text-xs">
          {linked.map((t) => (
            <a
              key={t.number}
              href={t.url}
              target="_blank"
              rel="noopener noreferrer"
              className="font-mono text-muted-foreground underline underline-offset-2 hover:text-foreground"
            >
              #{t.number}
            </a>
          ))}
        </p>
      )}
    </div>
  )
}

/**
 * AF-232 — this entry was BUILT out of several entries, and nothing else says so.
 *
 * A merge keeps the surviving entry's own title and appends the others' bodies under
 * "Merged from …" headings; a source whose body was already contained in the target
 * leaves no heading at all. Measured on the live journal, 37 of 44 applied merges
 * destroyed the distinction between the entries they consumed — so a reader opening one
 * of them sees a title about one subject and prose about several, with nothing saying
 * that is what happened.
 */
function AssembledNotice({ count, at }: { count: number; at?: string | null }) {
  if (count <= 0) return null
  return (
    <div className="rounded-md border-l-2 border-l-violet-500 bg-violet-500/5 px-3 py-2 text-sm">
      <p className="flex items-center gap-1.5 font-medium text-violet-700 dark:text-violet-300">
        <Combine className="h-4 w-4 shrink-0" />
        Assembled from {count} other {count === 1 ? 'entry' : 'entries'}
        {at ? ` on ${formatAbsoluteDate(at)}` : ''}
      </p>
      <p className="mt-1 text-muted-foreground">
        The title above belongs to whichever entry survived the merge. The absorbed
        bodies follow under &ldquo;Merged from …&rdquo; headings, so a claim further down
        may have been written about something else.
      </p>
    </div>
  )
}


/**
 * Which side of a declared supersession this entry is on, and what to do about it (AF-134).
 *
 * Two shapes, and neither needs anybody to decide: the author who declared it named the side
 * to trust less. The undirected "read both" and "unresolved after N handovers" shapes belonged
 * to the contradiction judge and went with it (KC-2.21).
 */
function ContradictionNotice({ items }: { items: ContradictionItem[] }) {
  if (items.length === 0) return null
  return (
    <div className="space-y-2">
      {items.map((c) => {
        const superseded = c.direction === 'this_is_stale'
        return (
          <div
            key={c.fqn}
            className={cn(
              'rounded-md border-l-2 px-3 py-2 text-sm',
              superseded ? 'border-l-orange-500 bg-orange-500/5' : 'border-l-sky-500 bg-sky-500/5',
            )}
          >
            <p
              className={cn(
                'flex items-center gap-1.5 font-medium',
                superseded ? 'text-orange-700 dark:text-orange-300' : 'text-sky-700 dark:text-sky-300',
              )}
            >
              <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
              {superseded
                ? 'Superseded on this point — prefer the other entry'
                : 'The other entry still states the older claim'}
            </p>
            <p className="mt-1 text-muted-foreground">{c.reason}</p>
            {/* The stale reason is phrased ABOUT the out-of-date side, so it is shown only
                there. On the corrected entry it read as an accusation against the entry the
                reader is holding — seen on the live stand before it was narrowed. */}
            {superseded && c.stale_reason && (
              <p className="mt-1 text-xs text-muted-foreground">{c.stale_reason}</p>
            )}
            <p className="mt-1 text-xs text-muted-foreground">
              <span className="font-mono">{c.title || c.fqn}</span>
              {c.source === 'declared' ? ' · declared by an author' : ''}
            </p>
          </div>
        )
      })}
    </div>
  )
}

/**
 * Every caveat about the entry, ABOVE its body and never below it (AF-134): a reader who has gone
 * through a long decision record has made up their mind by the time a caveat arrives.
 */
export function EntryNotices({ detail, shown }: { detail: KnowledgeDetail; shown: ShownText }) {
  return (
    <>
      <RevisionTextNotice shown={shown} entryFqn={detail.fqn} />
      <RevisionConflictNotice entry={detail} />
      <LineTextsList detail={detail} shown={shown} />
      <TicketHistoryNotice history={detail.history} />
      <UncommittedWorkNotice mark={detail.uncommitted} />
      <LineMarksNotice entry={detail} />
      <AssembledNotice count={detail.assembled_from_count ?? 0} at={detail.assembled_at} />
      <ContradictionNotice items={detail.contradictions ?? []} />
      <ReviewMarksNotice claim={detail.claim} />
    </>
  )
}
