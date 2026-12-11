import { useState } from 'react'
import { AlertTriangle, CircleSlash } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import {
  repairLines,
  repairsMeasured,
  type RepairTone,
} from '@/features/branches/lib/sync-summary'
import { useBranchSweeps, type BranchSweepRun } from '../api/use-branch-sweeps'

// --------------------------------------------------------------------------- #
// The branch-sweep journal, install-wide (audit AF-340).                       #
//                                                                              #
// The branches screen answers "how fresh is THIS project". Nothing answered    #
// "which passes are failing", and the only place that had an answer was a      #
// container log — which the admin-observability convention does not accept as  #
// a surface, because an administrator cannot reach it.                         #
//                                                                              #
// Visual family: the operator manifest shared with Developer VMs and Analysis  #
// Sources — mono micro-labels, hairline rules, a numbered section, a ledger    #
// strip in tabular numerals. Drift here would read as a different product.     #
// --------------------------------------------------------------------------- #

const PAGE_SIZE = 50

function SectionIndex({ num, label }: { num: string; label: string }) {
  return (
    <div className="flex items-baseline gap-3">
      <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
        {num}
      </span>
      <h2 className="text-xl font-semibold tracking-tight">{label}</h2>
    </div>
  )
}

/** ok · nothing to sweep · failing — three states, never two. */
type Outcome = 'ok' | 'idle' | 'failing'

function outcomeOf(run: BranchSweepRun): Outcome {
  if (run.errors.length > 0 || run.refused.length > 0) return 'failing'
  // A project with no repositories is a fact about the project, not a failure of the
  // pass (audit AF-255). Folding it into either of the other two would put 196 false
  // alarms back on this screen, or hide a row of zeroes behind a green dot.
  if (run.nothing_to_sweep) return 'idle'
  return 'ok'
}

const OUTCOME_RAIL: Record<Outcome, string> = {
  ok: 'border-emerald-500/70',
  idle: 'border-border',
  failing: 'border-destructive/55',
}

/** What a failing pass failed AT — the two are different facts and keep two words.
 *
 *  A refusal is a state the caller can fix ("this repository could not be read"); an
 *  error is a fault. AF-255 split them through seven layers for that reason, and the
 *  first cut of this badge summed them under the single word "error" — so 155 rows
 *  carrying `errors: 0, refused: 1` all read "1 ERROR", and a pass with two errors and
 *  one refusal read "3 errors", a number that reconciles with neither of the lines
 *  rendered beneath it. Found by looking at the screen, 2026-08-27.
 *
 *  The rail stays red for both: a refused pass IS a failing pass. Only the word changes.
 */
function failureLabel(run: BranchSweepRun): string {
  const parts: string[] = []
  if (run.errors.length > 0) {
    parts.push(run.errors.length === 1 ? '1 error' : `${run.errors.length} errors`)
  }
  if (run.refused.length > 0) parts.push(`${run.refused.length} refused`)
  return parts.join(' · ')
}

function OutcomeCell({ run }: { run: BranchSweepRun }) {
  const outcome = outcomeOf(run)
  if (outcome === 'failing') {
    return (
      <span className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-destructive">
        <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden />
        {failureLabel(run)}
      </span>
    )
  }
  if (outcome === 'idle') {
    return (
      <span className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">
        <CircleSlash className="h-3 w-3 shrink-0" aria-hidden />
        nothing to sweep
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-emerald-600/80 dark:text-emerald-400/80">
      <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden />
      ok
    </span>
  )
}

const REPAIR_TONE: Record<RepairTone, string> = {
  done: 'text-emerald-600/80 dark:text-emerald-400/80',
  pending: 'text-amber-600 dark:text-amber-400',
}

/** What the pass repaired and left for later (ADR-167, ADR-168), under its branch counts.
 *
 *  Three states, as the journal stores them: a line per thing that happened; nothing for a
 *  measured zero; and "repairs not measured" for a pass that measured none of the four — a row
 *  from before migration 067, or a pass that died first. Without that last line a pass nobody
 *  checked would look exactly like a pass that found nothing to repair. A project with nothing
 *  to sweep has nothing to repair, so it gets no line at all. */
function RepairNotes({ run, idle }: { run: BranchSweepRun; idle: boolean }) {
  if (idle) return null
  if (!repairsMeasured(run)) {
    return (
      <div
        className="mt-0.5 text-[11px] leading-snug text-muted-foreground/50"
        title="This pass was recorded before these counters existed, or ended before it measured them."
      >
        repairs not measured
      </div>
    )
  }
  return (
    <>
      {repairLines(run).map((line) => (
        <div
          key={line.text}
          className={`mt-0.5 text-[11px] leading-snug ${REPAIR_TONE[line.tone]}`}
          title={line.title}
        >
          {line.text}
        </div>
      ))}
    </>
  )
}

function when(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString()
}

function SweepRow({ run, idx }: { run: BranchSweepRun; idx: number }) {
  const outcome = outcomeOf(run)
  // `ordered − rebuilt` is everything that did not happen, for every reason at once
  // (audit AF-256). One number alone would let a broken pass read as a small one.
  const gap = run.overlays_ordered - run.overlays_rebuilt
  const lines = [...run.refused, ...run.errors]

  return (
    <>
      <div
        className={
          'self-stretch border-l-2 pl-3 font-mono text-[11px] text-muted-foreground/50 '
          + `tabular-nums py-2 ${OUTCOME_RAIL[outcome]}`
        }
      >
        {String(idx + 1).padStart(2, '0')}
      </div>

      <div className="py-2 min-w-0">
        <div className="truncate font-medium" title={run.project_name}>
          {run.project_name || run.project_id}
        </div>
        <div className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground/60">
          {run.trigger}
        </div>
      </div>

      <div className="py-2 font-mono text-xs text-muted-foreground tabular-nums whitespace-nowrap">
        {when(run.started_at)}
      </div>

      <div className="py-2 font-mono text-xs tabular-nums min-w-0">
        <div className="whitespace-nowrap text-muted-foreground">
          {run.branches_upserted}
          <span className="text-muted-foreground/40"> up</span>
          {run.marked_deleted > 0 && (
            <>
              {' · '}
              {run.marked_deleted}
              <span className="text-muted-foreground/40"> gone</span>
            </>
          )}
        </div>
        <RepairNotes run={run} idle={outcome === 'idle'} />
      </div>

      <div className="py-2 font-mono text-xs tabular-nums min-w-0">
        <div className="whitespace-nowrap">
          <span className={gap > 0 ? 'text-amber-600 dark:text-amber-400' : 'text-muted-foreground'}>
            {run.overlays_rebuilt} of {run.overlays_ordered}
          </span>
          {run.overlays_deferred > 0 && (
            <span className="text-muted-foreground/50">
              {' · '}
              {run.overlays_deferred} next pass
            </span>
          )}
        </div>
        {/* Stale lines the queue deliberately leaves out (ADR-096 A3). Without this a pass that
            ordered nothing because every stale head was merged reads as "0 of 0", the same as
            a project whose overlays are all current. Its own wrapping line: beside the counts it
            would push this column over the outcome cell. */}
        {run.overlays_inactive > 0 && (
          <div className="mt-0.5 text-[11px] leading-snug text-muted-foreground/50">
            {run.overlays_inactive} not queued: merged or never pushed
          </div>
        )}
        {/* PROGRESS, not failure (ADR-107). A repository too large for one pass leaves its
            remaining branches here and writes nothing that pass — and what it DID infer is
            cached, so the next pass reaches further. Amber rather than red for exactly that
            reason: red would send an operator looking for a fault that is not there, which is
            what three weeks of identical hourly errors already cost. */}
        {run.branches_pending > 0 && (
          <div className="mt-0.5 text-[11px] leading-snug text-amber-600 dark:text-amber-400">
            {run.branches_pending} branches left for the next pass
          </div>
        )}
      </div>

      <div className="py-2 text-right">
        <OutcomeCell run={run} />
      </div>

      {lines.length > 0 && (
        <div className="col-start-2 -col-end-1 pb-3 space-y-1">
          {lines.map((line) => (
            <p
              key={line}
              className="font-mono text-[11px] leading-relaxed text-destructive/90 break-words"
            >
              {line}
            </p>
          ))}
        </div>
      )}
    </>
  )
}

export default function BranchSweepsPage() {
  const [onlyFailed, setOnlyFailed] = useState(false)
  const [offset, setOffset] = useState(0)
  const { data, isLoading, isError } = useBranchSweeps({
    onlyFailed,
    limit: PAGE_SIZE,
    offset,
  })

  const runs = data?.items ?? []
  const total = data?.total ?? 0
  const examined = data?.examined ?? 0

  function setFilter(next: boolean) {
    setOnlyFailed(next)
    setOffset(0)
  }

  return (
    <div className="mx-auto max-w-5xl p-8 md:p-12">
      <header className="mb-10">
        <div className="flex items-baseline gap-4 mb-3">
          <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
            admin
          </span>
          <span className="text-muted-foreground/30">/</span>
          <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
            branch-sweeps
          </span>
        </div>
        <h1 className="text-4xl font-semibold tracking-tight leading-[1.05]">
          Branch sweeps
        </h1>
        <p className="mt-4 max-w-2xl text-sm text-muted-foreground leading-relaxed">
          Every pass the branch sweep has recorded, newest first, across the projects of
          the company you are in. A pass reads each repository&rsquo;s branches and rebuilds
          the overlays that went stale; the schedule runs it hourly, an analysis and the
          branches screen can both ask for one.
        </p>

        <div className="mt-6 flex items-center gap-x-6 gap-y-2 text-xs font-mono uppercase tracking-[0.18em] flex-wrap border-t border-b border-border/60 py-3">
          <span className="flex items-center gap-2">
            <span className="text-muted-foreground/60">examined</span>
            <span className="tabular-nums text-foreground" data-testid="ledger-examined">
              {examined}
            </span>
          </span>
          <span className="text-muted-foreground/30">·</span>
          <span className="flex items-center gap-2">
            <span className="text-muted-foreground/60">
              {onlyFailed ? 'failing' : 'listed'}
            </span>
            <span className="tabular-nums text-foreground" data-testid="ledger-total">
              {total}
            </span>
          </span>
          <span className="text-muted-foreground/30">·</span>
          <span className="flex items-center gap-2">
            <span className="text-muted-foreground/60">showing</span>
            <span className="tabular-nums text-foreground">{runs.length}</span>
          </span>
        </div>
      </header>

      <section className="border-t border-border/60 pt-6">
        <div className="flex items-center justify-between mb-6">
          <SectionIndex num="01" label="Journal" />
          <button
            type="button"
            onClick={() => setFilter(!onlyFailed)}
            aria-pressed={onlyFailed}
            className={
              'inline-flex items-center gap-1.5 font-mono text-[10px] uppercase '
              + 'tracking-[0.18em] transition-colors '
              + (onlyFailed
                ? 'text-destructive'
                : 'text-muted-foreground/70 hover:text-foreground')
            }
          >
            <AlertTriangle className="h-3.5 w-3.5" aria-hidden />
            failing only
          </button>
        </div>

        {isLoading ? (
          <div className="flex items-center justify-center py-16">
            <LoadingSpinner />
          </div>
        ) : isError ? (
          <p className="ml-10 text-sm text-destructive">
            The journal could not be read. The screen is empty because the request failed,
            not because nothing has been swept.
          </p>
        ) : data?.unscoped ? (
          <p className="ml-10 text-sm text-muted-foreground">
            No company is active, so no journal was read. Pick a company in the header to
            see its sweeps.
          </p>
        ) : runs.length === 0 ? (
          <p className="ml-10 text-sm text-muted-foreground" data-testid="sweeps-empty">
            {examined === 0
              ? 'No sweep has been recorded yet. Nothing here has been measured — this is not a clean bill of health.'
              : onlyFailed
                ? `No failing passes in the ${examined} recorded. Every sweep finished with nothing to report.`
                : 'No passes match this view.'}
          </p>
        ) : (
          // The journal is a table: below its natural width it scrolls inside this box instead of
          // squeezing the project column to nothing (on a phone its header words were drawn
          // over each other) or pushing the page sideways.
          <div className="relative overflow-x-auto border-l border-border/50 pl-3 sm:ml-10 sm:pl-5">
            <div className="grid min-w-[42rem] grid-cols-[auto_minmax(0,1.4fr)_minmax(9rem,1fr)_minmax(6rem,0.7fr)_minmax(8rem,0.9fr)_auto] gap-x-5 gap-y-1 items-start text-sm">
              <div className="pl-3 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2">
                #
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2">
                project · trigger
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2 whitespace-nowrap">
                started
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2 whitespace-nowrap">
                branches
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 py-2 whitespace-nowrap">
                overlays
              </div>
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70 text-right py-2 whitespace-nowrap">
                outcome
              </div>

              {runs.map((run, idx) => (
                <SweepRow key={run.id} run={run} idx={offset + idx} />
              ))}
            </div>
          </div>
        )}

        {total > PAGE_SIZE && (
          <div className="ml-10 mt-6 flex items-center gap-3">
            <Button
              variant="outline"
              size="sm"
              className="font-mono text-[11px] uppercase tracking-[0.18em]"
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            >
              newer
            </Button>
            <Button
              variant="outline"
              size="sm"
              className="font-mono text-[11px] uppercase tracking-[0.18em]"
              disabled={offset + PAGE_SIZE >= total}
              onClick={() => setOffset(offset + PAGE_SIZE)}
            >
              older
            </Button>
            <span className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/60 tabular-nums">
              {offset + 1}–{Math.min(offset + runs.length, total)} of {total}
            </span>
          </div>
        )}
      </section>

      <footer className="mt-16 border-t border-border/60 pt-4 font-mono text-[10px] uppercase tracking-[0.2em] text-muted-foreground/50">
        ai council · af-340 · branch sweeps
      </footer>
    </div>
  )
}
