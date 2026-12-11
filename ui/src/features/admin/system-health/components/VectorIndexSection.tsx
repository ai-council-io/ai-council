import { CircleSlash } from 'lucide-react'

import { formatRelativeTime } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import {
  useVectorIndex,
  type CollectionGeneration,
  type GenerationMove,
  type VectorCollectionTally,
  type VectorIndexReport,
  type VectorReconcilePass,
} from '../api/use-vector-index'

/**
 * The vector index held against the graph (ADR-191): every hour a pass checks each stored point
 * against the node its FQN names, and removes the points whose source is gone.
 *
 * ## What this section does NOT do
 *
 * It says whether each point still HAS a source, not whether the point is up to date: a point
 * whose FQN now belongs to a different node counts as live, and a node with no point is not
 * indexed from here — the analysis re-indexes code, and a knowledge entry is indexed when it is
 * written. A point without an FQN is never judged. The same sentences are on the page, under
 * the section, where they are read.
 *
 * A pass that removed nothing, a pass that could not look at everything and a pass that never
 * ran are three different states, and each has its own rail: only the first is green.
 */

const FIGURE = new Intl.NumberFormat('en-US')

function interval(seconds: number): string {
  return seconds % 3600 === 0 ? `${seconds / 3600} h` : `${Math.round(seconds / 60)} min`
}

function took(one: VectorReconcilePass): string | null {
  if (!one.started_at || !one.finished_at) return null
  const seconds = Math.max(0, Math.round((Date.parse(one.finished_at) - Date.parse(one.started_at)) / 1000))
  return seconds < 120 ? `${seconds} s` : `${Math.round(seconds / 60)} min`
}

function removedIn(c: VectorCollectionTally): number {
  return c.removed_absent + c.removed_retired
}

function uncheckedIn(c: VectorCollectionTally): number {
  return c.without_fqn
}

function sum(one: VectorReconcilePass, of: (c: VectorCollectionTally) => number): number {
  return one.collections.reduce((total, c) => total + of(c), 0)
}

/** Two intervals without a pass: the schedule, or the orchestrator, has stopped. */
function isStale(one: VectorReconcilePass): boolean {
  if (!one.started_at || one.interval_seconds <= 0) return false
  return Date.now() - Date.parse(one.started_at) > 2 * one.interval_seconds * 1000
}

function Ledger({ latest }: { latest: VectorReconcilePass }) {
  const duration = took(latest)
  return (
    <div
      className="flex flex-wrap items-baseline gap-x-6 gap-y-1 font-mono text-xs uppercase tracking-[0.15em] text-muted-foreground/70"
      data-testid="vector-index-ledger"
    >
      <span>looked {formatRelativeTime(latest.started_at)}</span>
      {latest.interval_seconds > 0 && <span>every {interval(latest.interval_seconds)}</span>}
      {duration && <span>took {duration}</span>}
      <span>
        points <span className="tabular-nums text-foreground">{FIGURE.format(sum(latest, (c) => c.scanned))}</span>
      </span>
      <span>
        removed <span className="tabular-nums text-foreground">{FIGURE.format(sum(latest, removedIn))}</span>
      </span>
    </div>
  )
}

function Verdict({ latest }: { latest: VectorReconcilePass }) {
  const scanned = sum(latest, (c) => c.scanned)
  const removed = sum(latest, removedIn)
  const unchecked = sum(latest, uncheckedIn)

  if (latest.failure) {
    return (
      <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
        <div className="flex items-center gap-2 font-semibold tracking-tight">
          <CircleSlash className="h-4 w-4 shrink-0 text-amber-500" />
          The last pass did not look at everything
        </div>
        <p className="text-sm leading-relaxed text-muted-foreground">
          What it looked at is below. The rest of those collections was not checked, and nothing
          there was removed; the next pass starts again from the beginning.
        </p>
        <p className="break-all font-mono text-xs text-muted-foreground/80">{latest.failure}</p>
      </div>
    )
  }
  if (removed > 0) {
    return (
      <div className="border-l-2 border-foreground/40 pl-5 py-4 space-y-2">
        <div className="font-semibold tracking-tight">
          The last pass removed {FIGURE.format(removed)} points whose source is gone
        </div>
        <p className="text-sm leading-relaxed text-muted-foreground">
          Their FQNs named no node in the graph, or only a knowledge entry that was deleted. Each
          was asked about twice, half a minute apart, before it went.
        </p>
      </div>
    )
  }
  if (unchecked > 0) {
    return (
      <div className="border-l-2 border-foreground/40 pl-5 py-4 space-y-2">
        <div className="font-semibold tracking-tight">Nothing to remove among the points checked</div>
        <p className="text-sm leading-relaxed text-muted-foreground">
          <span className="tabular-nums">{FIGURE.format(scanned - unchecked)}</span> of{' '}
          <span className="tabular-nums">{FIGURE.format(scanned)}</span> points were checked, and
          every one names a node that exists. The other{' '}
          <span className="tabular-nums">{FIGURE.format(unchecked)}</span> were not checked; the
          reasons are under each collection.
        </p>
      </div>
    )
  }
  return (
    <div className="border-l-2 border-emerald-500/70 pl-5 py-4 space-y-2">
      <div className="font-semibold tracking-tight">The index matches the graph</div>
      <p className="text-sm leading-relaxed text-muted-foreground">
        Every one of the <span className="tabular-nums">{FIGURE.format(scanned)}</span> points
        names a node that exists.
      </p>
    </div>
  )
}

/** Why part of a collection stayed, in the words a person would use. */
function reasonsLeft(c: VectorCollectionTally): string[] {
  const reasons: string[] = []
  if (c.without_fqn > 0) reasons.push(`${FIGURE.format(c.without_fqn)} without an FQN`)
  if (c.unreadable_pages > 0) {
    reasons.push(`${FIGURE.format(c.unreadable_pages)} ${c.unreadable_pages === 1 ? 'page' : 'pages'} not read`)
  }
  if (c.not_removed > 0) {
    reasons.push(`${FIGURE.format(c.not_removed)} could not be deleted, tried again next pass`)
  }
  return reasons
}

const COLUMN_LABEL = 'font-mono text-[11px] uppercase tracking-[0.15em] text-muted-foreground/70'

/**
 * One figure of a row. From `sm` up the table's header names the column; below it a row is
 * stacked — the name over three figures — and each figure carries its own label, because a
 * four-column row left the name ~90 px at phone width and broke it mid-word.
 */
function Figure({ label, value, muted }: { label: string; value: number; muted: boolean }) {
  return (
    <span className="flex min-w-0 flex-col sm:block sm:text-right">
      <span className={cn(COLUMN_LABEL, 'sm:hidden')}>{label}</span>
      <span className={cn('font-mono text-sm tabular-nums', muted && 'text-muted-foreground')}>
        {FIGURE.format(value)}
      </span>
    </span>
  )
}

function CollectionRow({ c }: { c: VectorCollectionTally }) {
  const removed = removedIn(c)
  const reasons = reasonsLeft(c)
  const detail = [
    ...(removed > 0
      ? [`${FIGURE.format(c.removed_absent)} no source`, `${FIGURE.format(c.removed_retired)} deleted knowledge`]
      : []),
    ...reasons,
  ]
  return (
    <div
      className="grid grid-cols-subgrid col-span-3 gap-y-1 border-t border-border/40 py-2 sm:col-span-4 sm:gap-y-0"
      data-testid={`vector-collection-${c.name}`}
    >
      <span className="col-span-3 min-w-0 font-mono text-sm text-foreground [overflow-wrap:anywhere] sm:col-span-1">
        {c.name}
      </span>
      <Figure label="looked at" value={c.scanned} muted={false} />
      <Figure label="removed" value={removed} muted={removed === 0} />
      <Figure label="left" value={c.scanned - removed} muted />
      {detail.length > 0 && (
        <p className="col-span-3 pt-1 text-xs text-muted-foreground sm:col-span-4">{detail.join('; ')}</p>
      )}
    </div>
  )
}

function Collections({ one }: { one: VectorReconcilePass }) {
  return (
    <div className="grid grid-cols-3 gap-x-4 sm:grid-cols-[minmax(0,1fr)_repeat(3,minmax(4.5rem,auto))] sm:gap-x-8">
      <div className={cn('hidden pb-1 sm:col-span-4 sm:grid sm:grid-cols-subgrid', COLUMN_LABEL)}>
        <span>collection</span>
        <span className="text-right">looked at</span>
        <span className="text-right">removed</span>
        <span className="text-right">left</span>
      </div>
      {one.collections.map((c) => (
        <CollectionRow key={c.name} c={c} />
      ))}
    </div>
  )
}

function RemovedFqns({ one }: { one: VectorReconcilePass }) {
  const named = one.collections.filter((c) => removedIn(c) > 0 && c.removed_examples.length > 0)
  if (named.length === 0) return null
  return (
    <details className="group">
      <summary className="cursor-pointer text-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded-sm">
        Show the FQNs it named
      </summary>
      <div className="mt-3 space-y-3">
        {named.map((c) => (
          <div key={c.name} className="space-y-1" data-testid={`vector-removed-${c.name}`}>
            <div className="font-mono text-xs text-muted-foreground/80">
              {c.name}
              {c.removed_examples.length < removedIn(c) && (
                <span className="tabular-nums">
                  {' '}— {c.removed_examples.length} of {FIGURE.format(removedIn(c))}
                </span>
              )}
            </div>
            <ul className="space-y-0.5">
              {c.removed_examples.map((fqn) => (
                <li key={fqn} className="break-all font-mono text-xs text-foreground/90">{fqn}</li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </details>
  )
}

function LastRemoval({ one }: { one: VectorReconcilePass }) {
  const removed = sum(one, removedIn)
  const where = one.collections
    .filter((c) => removedIn(c) > 0)
    .map((c) => `${c.name} ${FIGURE.format(removedIn(c))}`)
  return (
    <div className="border-l-2 border-foreground/40 pl-5 py-3 space-y-2" data-testid="vector-last-removal">
      <div className="text-sm">
        <span className="font-semibold tracking-tight">Last removal</span>{' '}
        <span className="text-muted-foreground">
          {formatRelativeTime(one.started_at)}: <span className="tabular-nums text-foreground">{FIGURE.format(removed)}</span> points
          {where.length > 0 && <> ({where.join(', ')})</>}
        </span>
      </div>
      <RemovedFqns one={one} />
    </div>
  )
}

/** What a move is doing, in a person's words. */
const STAGE: Record<GenerationMove['stage'], string> = {
  copying: 'copying the points',
  verifying_old: 'checking the new generation holds every point',
  verifying_new: 'removing what the old generation no longer holds',
  blocked: 'blocked',
}

function MoveRow({ g, move }: { g: CollectionGeneration; move: GenerationMove }) {
  const blocked = move.stage === 'blocked'
  return (
    <div
      className={cn('border-l-2 pl-5 py-3 space-y-1.5', blocked || move.last_error ? 'border-amber-500/70' : 'border-foreground/40')}
      data-testid={`vector-move-${g.collection}`}
    >
      <div className="text-sm">
        <span className="font-mono text-foreground [overflow-wrap:anywhere]">{g.collection}</span>{' '}
        <span className="text-muted-foreground">
          {blocked ? 'cannot move' : 'is moving'} to <span className="font-mono text-foreground">{move.model}</span>
        </span>
      </div>
      <p className="text-sm leading-relaxed text-muted-foreground">
        {blocked ? (
          <>
            <span className="tabular-nums text-foreground">{FIGURE.format(move.failed)}</span>{' '}
            {move.failed === 1 ? 'point' : 'points'} could not be carried, so the switch waits; the next
            start of vector-service checks again.
          </>
        ) : (
          <>
            Stage: {STAGE[move.stage]}. <span className="tabular-nums text-foreground">{FIGURE.format(move.copied)}</span>
            {g.points !== null && (
              <>
                {' '}of <span className="tabular-nums">{FIGURE.format(g.points)}</span>
              </>
            )}{' '}
            points carried.
          </>
        )}{' '}
        Searches are answered by <span className="font-mono text-foreground">{g.model}</span> until the switch.
      </p>
      {move.last_error && (
        <p className="break-all font-mono text-xs text-muted-foreground/80">
          Last step failed and is being retried: {move.last_error}
        </p>
      )}
      {move.failures.length > 0 && (
        <details>
          <summary className="cursor-pointer rounded-sm text-sm text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
            Show the points it could not carry
            {move.failures.length < move.failed && ` (first ${move.failures.length} of ${FIGURE.format(move.failed)})`}
          </summary>
          <ul className="mt-2 space-y-0.5">
            {move.failures.map((f) => (
              <li key={f.point_id} className="break-all font-mono text-xs text-foreground/90">
                {f.point_id}: <span className="text-muted-foreground">{f.reason}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}

/**
 * Which model serves each collection (ADR-199) — the scale every cosine of that collection is on —
 * and, while the code registry names another model, the move to it. A move builds the new
 * generation beside the serving one; searches stay on the old one until a single switch.
 */
function Generations({ report }: { report: VectorIndexReport }) {
  if (report.generations === null) {
    return (
      <p className="border-l-2 border-amber-500/70 pl-5 text-sm text-muted-foreground" data-testid="vector-generations-error">
        Which model serves each collection could not be read
        {report.generations_error ? `: ${report.generations_error}` : '.'}
      </p>
    )
  }
  if (report.generations.length === 0) return null
  return (
    <div className="space-y-3" data-testid="vector-generations">
      <div className={COLUMN_LABEL}>models</div>
      <ul className="space-y-1">
        {report.generations
          .filter((g) => !g.building)
          .map((g) => (
            <li
              key={g.collection}
              className="flex flex-col text-sm sm:flex-row sm:flex-wrap sm:items-baseline sm:gap-x-3"
              data-testid={`vector-generation-${g.collection}`}
            >
              <span className="min-w-0 font-mono text-foreground [overflow-wrap:anywhere]">{g.collection}</span>
              {/* Below `sm` the name has its own line and the model and count share the next one, so
                  every row breaks in the same place instead of wherever the name runs out of room. */}
              <span className="flex min-w-0 flex-wrap items-baseline gap-x-3">
                <span className="min-w-0 font-mono text-xs text-muted-foreground [overflow-wrap:anywhere]">{g.model}</span>
                {g.points !== null && (
                  // "now": the table above counts what the last reconcile pass looked at, an hour old at most.
                  <span className="font-mono text-xs tabular-nums text-muted-foreground">
                    {FIGURE.format(g.points)} points now
                  </span>
                )}
              </span>
              {g.previous_physical && (
                <span className="w-full text-xs text-muted-foreground/80">
                  Rollback point: <span className="font-mono">{g.previous_physical}</span> ({g.previous_model})
                </span>
              )}
            </li>
          ))}
      </ul>
      {report.generations
        .filter((g) => g.building)
        .map((g) => (
          <MoveRow key={g.collection} g={g} move={g.building as GenerationMove} />
        ))}
    </div>
  )
}

export function VectorIndexSection() {
  const { data, isLoading, isError } = useVectorIndex()

  const blindSpot = (
    <p
      className="border-l border-border/50 pl-5 text-sm leading-relaxed text-muted-foreground"
      data-testid="vector-index-blind-spot"
    >
      This checks that every stored point still has its source, not that the point is up to date.
      A point whose FQN now belongs to a different node counts as live, and a node without a point
      is not indexed from here: the analysis re-indexes code, and a knowledge entry is indexed
      when it is written.
      A point without an FQN is never judged.
    </p>
  )

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">Reading the last pass…</p>
  }

  if (isError || !data) {
    return (
      <div className="space-y-5">
        <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
          <div className="flex items-center gap-2 font-semibold tracking-tight">
            <CircleSlash className="h-4 w-4 shrink-0 text-amber-500" />
            The report could not be read
          </div>
          <p className="text-sm leading-relaxed text-muted-foreground">
            The gateway did not answer for this section, so it says nothing about the vector index
            — not that it matches the graph.
          </p>
        </div>
        {blindSpot}
      </div>
    )
  }

  if (!data.reconciled || !data.latest) {
    return (
      <div className="space-y-5">
        <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
          <div className="font-semibold tracking-tight">No pass has run yet</div>
          <p className="text-sm leading-relaxed text-muted-foreground">
            The reconcile runs every hour once the orchestrator is up. Until a pass has run,
            nothing here says the index matches the graph.
          </p>
        </div>
        <Generations report={data} />
        {blindSpot}
      </div>
    )
  }

  const latest = data.latest
  const removal = data.last_removal
  const latestRemoved = sum(latest, removedIn) > 0
  const olderRemoval = removal && removal.started_at !== latest.started_at ? removal : null

  return (
    <div className="space-y-5">
      <Ledger latest={latest} />

      {isStale(latest) && (
        <p className="border-l-2 border-amber-500/70 pl-5 text-sm text-muted-foreground" data-testid="vector-index-stale">
          The last pass started {formatRelativeTime(latest.started_at)}, and passes run every{' '}
          {interval(latest.interval_seconds)}: the schedule, or the orchestrator, may have stopped.
        </p>
      )}

      <Verdict latest={latest} />
      <Collections one={latest} />
      {latestRemoved && <RemovedFqns one={latest} />}
      {olderRemoval && <LastRemoval one={olderRemoval} />}

      <Generations report={data} />
      {blindSpot}
    </div>
  )
}
