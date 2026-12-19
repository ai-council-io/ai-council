import { KINDS_EXPLAINED, TodayByKind, WaitingByKind } from '@/features/knowledge-review/components/queue-by-kind'
import { cn } from '@/lib/utils'
import type { KnowledgeReviewProjectHealth } from '../api/use-knowledge-review'

const FIGURE = new Intl.NumberFormat('en-US')
const COLUMN_LABEL = 'font-mono text-[11px] uppercase tracking-[0.15em] text-muted-foreground/70'

function Figure({ id, label, value }: { id: string; label: string; value: number }) {
  return (
    <span className="flex min-w-0 flex-col" data-testid={`knowledge-review-figure-${id}`}>
      <span className={COLUMN_LABEL}>{label}</span>
      <span className={cn('font-mono text-sm tabular-nums', value === 0 && 'text-muted-foreground')}>
        {FIGURE.format(value)}
      </span>
    </span>
  )
}

function Lead({ h }: { h: KnowledgeReviewProjectHealth }) {
  switch (h.state) {
    case 'waiting_for_worker':
      return (
        <p className="text-sm leading-relaxed text-muted-foreground">
          No run has reached a reviewer since the word below was written, so nothing is being
          reviewed. The requests keep waiting and none is lost; they are taken once a worker answers.
        </p>
      )
    case 'working':
      return <QueueOrder waiting={h.waiting} />
    case 'idle':
      return <p className="text-sm leading-relaxed text-muted-foreground">Nothing waits for a review.</p>
    case 'paused':
      return (
        <p className="text-sm leading-relaxed text-muted-foreground">
          The project switched its knowledge review off in Settings, so nothing is swept or
          reviewed.
          {h.waiting > 0 && (
            <>
              {' '}
              <span className="tabular-nums text-foreground">{FIGURE.format(h.waiting)}</span> requests
              stay as they are until it is switched on.
            </>
          )}
        </p>
      )
    default:
      return null
  }
}

/** What waits and the order it is taken in — the queue's own (`claim_review_queue._ORDER`, KR-9, KR-23). */
function QueueOrder({ waiting }: { waiting: number }) {
  return (
    <p className="text-sm leading-relaxed text-muted-foreground">
      <span className="tabular-nums text-foreground">{FIGURE.format(waiting)}</span> waiting, taken within
      the project&rsquo;s daily budget: what a person asked for, then what agents were shown lately; inside
      each, a change before the backlog and a code task before a pair (KR-23), then the most shown and the
      oldest change.
    </p>
  )
}

export function LegacyQueueHealth({ health }: Readonly<{ health: KnowledgeReviewProjectHealth }>) {
  return (
    <>
      <Lead h={health} />
      {health.state_reason && (
        <p className="break-words font-mono text-xs leading-relaxed text-muted-foreground/90">{health.state_reason}</p>
      )}
      <WaitFigures h={health} />
      <p className="text-xs text-muted-foreground">Queue diagnostics — the graph sent no observation.</p>
    </>
  )
}

/** What waits, split by what it waits for (KC-2.9). */
/** What waits, by kind, and where today's budget went, by kind (KR-23) — side by side. */
function WaitFigures({ h }: { h: KnowledgeReviewProjectHealth }) {
  return (
    <>
      {h.waiting > 0 && (
        <div className="grid grid-cols-2 gap-x-6 gap-y-2 sm:flex sm:flex-wrap sm:gap-x-8">
          <Figure id="waiting" label="waiting" value={h.waiting} />
          <Figure id="leased" label="taken by a run" value={h.leased} />
          <Figure id="waiting_for_worker" label="for the worker" value={h.waiting_for_worker} />
          <Figure id="waiting_to_retry" label="to retry" value={h.waiting_to_retry} />
        </div>
      )}
      {(h.waiting > 0 || h.probes_waiting > 0) && <WaitingLine h={h} />}
      <TodayLine h={h} />
    </>
  )
}

/** What waits, by kind — two kinds of request and the measurement's probes beside them (KR-23). */
function WaitingLine({ h }: { h: KnowledgeReviewProjectHealth }) {
  return (
    <p className="text-sm text-muted-foreground" data-testid="knowledge-review-waiting-by-kind">
      <WaitingByKind waiting={h.waiting} code={h.waiting_code} pairs={h.waiting_pairs} probes={h.probes_waiting} />{' '}
      {KINDS_EXPLAINED}
    </p>
  )
}

/** Where today's budget went, by kind (KR-23) — the probes being the accuracy instrument's share,
 * counted inside it (KR-18). A review a person asked for is outside the budget and not here. */
function TodayLine({ h }: { h: KnowledgeReviewProjectHealth }) {
  if (h.taken_today_code + h.taken_today_pairs + h.probes_today === 0) return null
  return (
    <p className="text-sm text-muted-foreground" data-testid="knowledge-review-today-by-kind">
      <TodayByKind code={h.taken_today_code} pairs={h.taken_today_pairs} probes={h.probes_today} /> — the accuracy
      instrument&apos;s share, counted inside it (KR-18).
    </p>
  )
}
