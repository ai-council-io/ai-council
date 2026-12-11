import type { ProjectClearOutcome } from '@/types/api'
import { formatAbsoluteDate, formatRelativeTime } from '@/lib/format-date'

/**
 * The receipt of the last finished clear (ADR-180): what it removed, and what it kept.
 *
 * Shaped as a receipt rather than stat tiles, because that is what it is — line items and their
 * disposition, issued after an irreversible act. Every figure sits in ONE right-aligned
 * tabular-numeric column, so the states differ by glyph rather than by layout: `289,731`, a real
 * `0`, and an em dash for a figure the wire did not carry. The kept half is the point: a clear
 * takes only what the analysis built, and this is where a person sees that what people wrote is
 * still there.
 *
 * State is never carried by colour alone: each figure has a plain-words note under its label.
 */

const FIGURE = new Intl.NumberFormat('en-US')

/**
 * `undefined` is handled on purpose, and it is not defensive clutter. Every count is declared a
 * number, but nothing enforces a type across the wire: a gateway older than the field, a schema
 * that drops it, or a proxy that rewrites the body all deliver `undefined`. That once reached
 * `Intl.NumberFormat.format` and rendered **NaN** labelled "removed" — a non-number presented as
 * a measurement (`knowledge/note/8c14d48b0e2d41e4b7208db2394ab68f`).
 */
type Reported = number | null | undefined

const NOT_REPORTED = 'not reported by this server'

function figure(value: Reported): string {
  return typeof value === 'number' ? FIGURE.format(value) : '—'
}

function Line({
  label,
  value,
  note,
  testId,
  nested = false,
}: {
  label: string
  value: Reported
  /** What the figure means; only asked for when there is a figure. */
  note: (value: number) => string
  testId: string
  nested?: boolean
}) {
  const known = typeof value === 'number'
  return (
    <div className={`flex items-baseline justify-between gap-4 py-1.5 ${nested ? 'pl-4' : ''}`}>
      <div className={`min-w-0 ${nested ? 'border-l border-border pl-3' : ''}`}>
        <div className="text-sm text-foreground">{label}</div>
        <div className="text-xs text-muted-foreground" data-testid={`${testId}-note`}>
          {known ? note(value) : NOT_REPORTED}
        </div>
      </div>
      <div
        className={`shrink-0 font-mono text-base tabular-nums ${
          known ? 'text-foreground' : 'text-muted-foreground'
        }`}
        data-testid={`${testId}-figure`}
      >
        {figure(value)}
      </div>
    </div>
  )
}

export function ClearDataSummary({ outcome }: { outcome: ProjectClearOutcome }) {
  return (
    <div className="mt-4 rounded-md border bg-muted/40 px-4 py-3" data-testid="clear-data-summary">
      <div className="text-xs text-muted-foreground" data-testid="cleared-headline">
        Last clear finished {formatAbsoluteDate(outcome.finished_at)}
        <span className="text-muted-foreground/70"> · {formatRelativeTime(outcome.finished_at)}</span>
      </div>

      <div className="mt-1 divide-y">
        <Line
          label="Analysis nodes removed"
          value={outcome.nodes_deleted}
          note={(n) => (n === 0 ? 'nothing the analysis marked as its own was there' : 'removed')}
          testId="cleared-nodes"
        />
        <Line
          label="Vector points removed"
          value={outcome.points_deleted}
          note={(n) =>
            n === 0 ? 'nothing in code, architecture or quality search' : 'removed from search'
          }
          testId="cleared-points"
        />
        <Line
          label="Nodes kept"
          value={outcome.nodes_kept}
          note={() => 'repositories, branches, review verdicts, and anything written before marking'}
          testId="kept-nodes"
        />
        <Line
          label="of them authored"
          value={outcome.nodes_kept_authored}
          note={() => 'knowledge, conventions and review notes — a clear never deletes them'}
          testId="kept-authored"
          nested
        />
      </div>
    </div>
  )
}
