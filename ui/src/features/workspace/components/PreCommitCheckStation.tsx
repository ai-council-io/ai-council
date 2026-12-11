import { useState } from 'react'
import { AlertTriangle, CheckCircle2, ChevronRight, Clock, Loader2, Play } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import type { PreCommitCheckResult } from '../api/use-run-precommit-check'
import { formatLocation, parseProblems } from '../lib/parse-precommit-output'


// PreCommitCheckStation — advisory lint/test check inside CommitBottomBar
// (T8.2.d.2.e, ADR-035). Forensic-terminal styling consistent with the
// commit/push stations + SmellDeltaModal numbered rows. ADVISORY: findings
// never block the commit — the colour vocabulary uses amber (attention), NOT
// destructive red, except when the check itself failed to run.
//
// Status → colour:
//   idle      muted    — not run yet
//   running   amber    — spinner, button disabled
//   clean     emerald  — exit 0, "no problems"
//   findings  amber    — exit != 0 (and != 124), N problems
//   timed-out amber    — exit 124 (inconclusive)
//   error     red      — the check couldn't run (transport / 5xx)


// Conventional coreutils ``timeout`` exit code (agent sets it on a hung check).
const _TIMEOUT_EXIT = 124


interface PreCommitState {
  isPending: boolean
  isError: boolean
  error: Error | null
  data: PreCommitCheckResult | undefined
}


export interface PreCommitCheckStationProps {
  /** Resolved shell command. Empty → the station is not rendered. */
  checkCommand: string
  /** Fire the check (CommitBottomBar owns the mutation so commit can auto-run it). */
  onRun: () => void
  /** Mutation state from ``useRunPreCommitCheck``. */
  state: PreCommitState
}


type Phase = 'idle' | 'running' | 'clean' | 'findings' | 'timeout' | 'error'


function phaseOf(state: PreCommitState): Phase {
  if (state.isPending) return 'running'
  if (state.isError) return 'error'
  if (state.data === undefined) return 'idle'
  if (state.data.exit_code === 0) return 'clean'
  if (state.data.exit_code === _TIMEOUT_EXIT) return 'timeout'
  return 'findings'
}


const _AMBER = 'text-amber-700 dark:text-amber-400 border-amber-500/40'
const _PILL: Record<Phase, { label: string; cls: string }> = {
  idle: { label: 'Not run', cls: 'text-muted-foreground border-border' },
  running: { label: 'Running…', cls: _AMBER },
  clean: { label: 'Clean', cls: 'text-emerald-700 dark:text-emerald-400 border-emerald-500/40' },
  findings: { label: 'Findings', cls: _AMBER },
  timeout: { label: 'Timed out', cls: _AMBER },
  error: { label: 'Error', cls: 'text-destructive border-destructive/40' },
}


export function PreCommitCheckStation({
  checkCommand,
  onRun,
  state,
}: PreCommitCheckStationProps) {
  const [rawOpen, setRawOpen] = useState(false)
  if (!checkCommand) return null

  const phase = phaseOf(state)
  const pill = _PILL[phase]
  const output = state.data?.output ?? ''
  const problems = phase === 'findings' || phase === 'timeout'
    ? parseProblems(output)
    : []

  return (
    <>
      <section
        data-testid="precommit-station"
        data-precommit-phase={phase}
        className="space-y-1.5 border-t px-3 py-2"
      >
        {/* Header: name + status pill + run button. */}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            <span className="font-medium text-muted-foreground">Pre-commit check</span>
            <span
              data-testid="precommit-status-pill"
              className={cn(
                'inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[11px] font-medium',
                pill.cls,
              )}
            >
              {phase === 'running' ? <Loader2 className="h-3 w-3 animate-spin" /> : null}
              {phase === 'clean' ? <CheckCircle2 className="h-3 w-3" /> : null}
              {phase === 'findings' || phase === 'timeout' ? <AlertTriangle className="h-3 w-3" /> : null}
              {phase === 'timeout' ? <Clock className="h-3 w-3" /> : null}
              {pill.label}
              {phase === 'findings' && problems.length > 0
                ? ` · ${problems.length}`
                : ''}
            </span>
            <span className="text-muted-foreground/80">Advisory — never blocks the commit</span>
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            data-testid="precommit-run"
            onClick={onRun}
            disabled={state.isPending}
            title={`Run: ${checkCommand}`}
            className="h-7 shrink-0"
          >
            <Play />
            {state.isPending ? 'Running…' : 'Run check'}
          </Button>
        </div>

        {/* Error — the check couldn't run (not a finding). */}
        {phase === 'error' ? (
          <p
            data-testid="precommit-error"
            className="text-xs text-destructive wrap-anywhere"
          >
            {state.error?.message ?? 'The pre-commit check could not run'}
          </p>
        ) : null}

        {/* Clean — exit 0, nothing to show beyond the pill. */}
        {phase === 'clean' ? (
          <p className="text-xs text-emerald-700 dark:text-emerald-400">
            No problems found
          </p>
        ) : null}

        {/* Findings — numbered problem rows (SmellDeltaModal style). */}
        {problems.length > 0 ? (
          <ol data-testid="precommit-problems" className="space-y-1 list-none">
            {problems.map((p, idx) => (
              <li
                key={`${p.file}:${p.line}:${p.col ?? ''}:${idx}`}
                className="flex items-start gap-2 border-l-2 border-l-amber-500/40 pl-2"
              >
                <div className="min-w-0 flex-1">
                  <div className="text-xs text-foreground/85 wrap-anywhere">
                    {p.message}
                  </div>
                  <div className="font-mono text-[11px] text-muted-foreground break-all">
                    {formatLocation(p)}
                  </div>
                </div>
              </li>
            ))}
          </ol>
        ) : null}

        {/* Collapsible raw output — always available when the check produced
            any output (covers tool formats the parser doesn't recognise). */}
        {output.trim() && phase !== 'clean' ? (
          <div>
            <button
              type="button"
              data-testid="precommit-raw-toggle"
              onClick={() => setRawOpen((o) => !o)}
              aria-expanded={rawOpen}
              className="inline-flex items-center gap-1 text-xs text-muted-foreground transition-colors hover:text-foreground"
            >
              <ChevronRight className={cn('h-3.5 w-3.5 transition-transform', rawOpen && 'rotate-90')} />
              Raw output
            </button>
            {rawOpen ? (
              <pre
                data-testid="precommit-raw"
                className="mt-1 max-h-48 overflow-auto rounded-md border bg-muted/30 p-2 font-mono text-[11px] leading-relaxed text-muted-foreground whitespace-pre-wrap wrap-anywhere"
              >
                {output}
              </pre>
            ) : null}
          </div>
        ) : null}
      </section>
    </>
  )
}


export default PreCommitCheckStation
