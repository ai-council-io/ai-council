import { useState } from 'react'

import { Loader2, Play, RotateCcw, ShieldAlert, ShieldCheck } from 'lucide-react'
import { toast } from 'sonner'

import {
  useRunTaskAnalysis,
  useTaskAnalysisReport,
} from '@/features/workspace/api/use-task-analysis'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import type { TaskAnalysisReportResponse, TaskAnalysisSmell } from '@/types/api'
import { extractApiError } from '@/lib/api-errors'

// --------------------------------------------------------------------------- #
// QualityModePane — fourth work-mode tab (T11.6).                            #
//                                                                             #
// Surfaces the task-local pre-merge analysis (T11.5 backend, ADR-027 option   #
// C): the agent ships the work-tree, Council runs L1-L10 and computes the     #
// real before/after smell delta vs the project main branch.                   #
//                                                                             #
// Completion is derived, not stored-in-effect: ``run`` is requested in the    #
// mutation handler (capturing the current report's ``computed_at`` as a       #
// baseline); the analysis is "running" until the polled GET returns a report  #
// whose ``computed_at`` differs from that baseline. No useEffect → no React   #
// 19 set-state-in-effect lint debt.                                           #
//                                                                             #
// Colour semantics match the workspace forensic-terminal family:             #
//   introduced smells → destructive (this task made main worse)              #
//   resolved smells   → emerald (this task made main better)                 #
//   unchanged / meta  → muted                                                #
//   running           → amber pulse                                          #
// --------------------------------------------------------------------------- #


export interface QualityModePaneProps {
  taskId: string
  /** Render/poll gate — when false the GET hook is disabled. */
  active: boolean
}


export function QualityModePane({ taskId, active }: QualityModePaneProps) {
  // Baseline captured at run-click, scoped to the task it was captured for.
  // ``computedAt = ''`` means "run requested, no prior report" (any incoming
  // report is then fresh). ``null`` = no run requested.
  //
  // The ``taskId`` scoping is load-bearing: the route is ``tasks/:id`` with no
  // remount key, so this component instance (and its state) is reused across
  // task navigation. Without the guard a run in flight on task A would make
  // task B's pane falsely read "analyzing" (both resolve to an empty baseline
  // vs an empty report). Comparing the stored taskId neutralises that leak
  // without a reset effect.
  const [runBaseline, setRunBaseline] =
    useState<{ taskId: string; computedAt: string } | null>(null)
  const baselineForTask =
    runBaseline?.taskId === taskId ? runBaseline.computedAt : null

  // Single query; the hook's refetchInterval polls while a baseline is set for
  // THIS task and the held report still matches it (data-driven, like
  // DevServerModePane).
  const runMutation = useRunTaskAnalysis()
  const reportQuery = useTaskAnalysisReport(taskId, {
    enabled: active, runBaseline: baselineForTask,
  })
  // Derive "running" without an effect: a run was requested for this task AND
  // the report we hold still matches the pre-run baseline (fresh result not in).
  // A ``failed`` status is terminal and server-authoritative (T14.3/KI-13) — it
  // overrides "running" so the spinner stops instead of spinning forever.
  const failed = reportQuery.data?.status === 'failed'
  const currentComputedAt = reportQuery.data?.computed_at ?? ''
  const running =
    !failed && baselineForTask !== null && currentComputedAt === baselineForTask

  const handleRun = () => {
    // Capture baseline BEFORE firing so completion detection has a reference.
    setRunBaseline({ taskId, computedAt: reportQuery.data?.computed_at ?? '' })
    runMutation.mutate(
      { task_id: taskId },
      {
        onError: (err) => {
          setRunBaseline(null) // abort the running state — nothing was started
          toast.error('Failed to start analysis', {
            description: extractApiError(err, 'Unknown error'),
          })
        },
      },
    )
  }

  const data = reportQuery.data ?? null
  const launching = runMutation.isPending
  const canRun = active && !launching

  return (
    <div
      data-testid="quality-mode-pane"
      className="flex h-full flex-col overflow-hidden bg-background"
    >
      <QualityHeader
        data={data}
        running={running || launching}
        canRun={canRun}
        onRun={handleRun}
      />
      <div className="flex-1 overflow-y-auto">
        <QualityBody
          data={data}
          running={running}
          launching={launching}
          isError={reportQuery.isError}
          error={reportQuery.error}
          isLoading={reportQuery.isLoading}
        />
      </div>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Header                                                                     #
// --------------------------------------------------------------------------- #


function QualityHeader({
  data, running, canRun, onRun,
}: {
  data: TaskAnalysisReportResponse | null
  running: boolean
  canRun: boolean
  onRun: () => void
}) {
  const hasReport = data !== null
  return (
    <div
      className={cn(
        'shrink-0 border-b bg-muted/20',
        'flex flex-wrap items-center justify-between gap-x-3 gap-y-2 px-4 py-2',
      )}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <span className="shrink-0 text-xs font-medium text-muted-foreground">
          Pre-merge quality
        </span>
        <QualityStatusPill data={data} running={running} />
        {data?.status === 'completed' && !running && <QualityMeta data={data} />}
      </div>
      <Button
        size="sm"
        onClick={onRun}
        disabled={!canRun || running}
        data-testid="quality-run-btn"
        className="shrink-0"
      >
        {running ? (
          <Loader2 className="animate-spin" />
        ) : hasReport ? (
          <RotateCcw />
        ) : (
          <Play />
        )}
        {running ? 'Analyzing…' : hasReport ? 'Re-run' : 'Run analysis'}
      </Button>
    </div>
  )
}


function QualityMeta({ data }: { data: TaskAnalysisReportResponse }) {
  return (
    <span
      className="truncate text-xs text-muted-foreground"
      data-testid="quality-meta"
    >
      {data.head_sha ? `at ${data.head_sha.slice(0, 7)}` : ''}
      {data.computed_at ? ` · as of ${formatTimestamp(data.computed_at)}` : ''}
    </span>
  )
}


function QualityStatusPill({
  data, running,
}: {
  data: TaskAnalysisReportResponse | null
  running: boolean
}) {
  const { tone, label, pulse } = deriveStatus(data, running)
  return (
    <span
      data-testid="quality-status-pill"
      className={cn(
        'inline-flex shrink-0 items-center gap-1.5 rounded-md px-2 py-0.5 text-xs font-medium',
        TONE_PILL[tone],
      )}
    >
      {pulse && (
        <span
          aria-hidden="true"
          className="inline-block h-1.5 w-1.5 rounded-full bg-amber-500 animate-pulse"
        />
      )}
      {label}
    </span>
  )
}


type Tone = 'neutral' | 'good' | 'bad' | 'warn'

const TONE_PILL: Record<Tone, string> = {
  neutral: 'bg-muted text-muted-foreground',
  good: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-400',
  bad: 'bg-destructive/15 text-destructive',
  warn: 'bg-amber-500/15 text-amber-700 dark:text-amber-400',
}


function deriveStatus(
  data: TaskAnalysisReportResponse | null, running: boolean,
): { tone: Tone; label: string; pulse: boolean } {
  if (running) return { tone: 'warn', label: 'Analyzing', pulse: true }
  if (data?.status === 'failed') return { tone: 'bad', label: 'Failed', pulse: false }
  if (!data) return { tone: 'neutral', label: 'No analysis', pulse: false }
  const { added, resolved, delta_available } = data.delta
  if (!delta_available) return { tone: 'warn', label: 'Delta unavailable', pulse: false }
  if (added.length > 0) return { tone: 'bad', label: `${added.length} introduced`, pulse: false }
  if (resolved.length > 0) return { tone: 'good', label: `${resolved.length} resolved`, pulse: false }
  return { tone: 'good', label: 'Clean', pulse: false }
}


// --------------------------------------------------------------------------- #
// Body                                                                       #
// --------------------------------------------------------------------------- #


function QualityBody({
  data, running, launching, isError, error, isLoading,
}: {
  data: TaskAnalysisReportResponse | null
  running: boolean
  launching: boolean
  isError: boolean
  error: unknown
  isLoading: boolean
}) {
  // Error first (TanStack reports isError with !data).
  if (isError && !data) {
    const msg = extractApiError(error, 'Unknown error')
    return <EmptyState testid="quality-error" message={`Failed to read analysis: ${msg}`} />
  }
  // Workflow failed (server-authoritative, T14.3/KI-13): no report to show —
  // surface the failure + a re-run hint instead of spinning forever.
  if (data?.status === 'failed') {
    return (
      <EmptyState
        testid="quality-failed"
        message="Pre-merge analysis failed — the workflow errored or finished without a report. Re-run to try again."
      />
    )
  }
  // Running with no report to show yet — or the initial launch round-trip.
  if ((running || launching) && !data) {
    return (
      <EmptyState
        testid="quality-running"
        message="Running pre-merge analysis — this takes a few minutes. The delta vs main appears here when it lands."
        spinner
      />
    )
  }
  if (isLoading && !data) {
    return <EmptyState testid="quality-loading" message="Loading analysis…" spinner />
  }
  if (!data) {
    return (
      <EmptyState
        testid="quality-idle"
        message="No analysis yet. Run a pre-merge quality check to see the smell delta vs main before you commit or open an MR."
      />
    )
  }
  return <DeltaReport data={data} stale={running} />
}


function DeltaReport({
  data, stale,
}: {
  data: TaskAnalysisReportResponse
  stale: boolean
}) {
  const { added, resolved, unchanged_count, main_smell_count, task_smell_count, delta_available } =
    data.delta
  return (
    <div className="px-4 py-3 space-y-4" data-testid="quality-delta-report">
      {stale && (
        <p className="text-xs font-medium text-amber-700 dark:text-amber-400">
          A new analysis is running — this is the previous result.
        </p>
      )}

      {/* Summary strip */}
      <div className="grid grid-cols-3 gap-2" data-testid="quality-summary">
        <CountTile tone="bad" value={added.length} label="Introduced" />
        <CountTile tone="good" value={resolved.length} label="Resolved" />
        <CountTile tone="neutral" value={unchanged_count} label="Unchanged" />
      </div>
      <p className="text-xs text-muted-foreground">
        Main branch: {main_smell_count} smells · this task: {task_smell_count} smells
      </p>

      {!delta_available && (
        <p
          data-testid="quality-delta-unavailable"
          className="rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-300"
        >
          Delta unavailable — the main-branch baseline could not be read, so
          introduced / resolved can&apos;t be computed. The smells below are the
          task&apos;s absolute set, not a comparison.
        </p>
      )}

      {added.length > 0 && (
        <SmellSection
          testid="quality-introduced"
          title="Introduced vs main"
          icon={<ShieldAlert className="h-3.5 w-3.5 text-destructive" />}
          tone="bad"
          smells={added}
        />
      )}
      {resolved.length > 0 && (
        <SmellSection
          testid="quality-resolved"
          title="Resolved vs main"
          icon={<ShieldCheck className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />}
          tone="good"
          smells={resolved}
        />
      )}
      {delta_available && added.length === 0 && resolved.length === 0 && (
        <p
          data-testid="quality-clean"
          className="text-sm text-emerald-700 dark:text-emerald-400"
        >
          No smell changes vs main — this task neither introduced nor resolved
          any code smells.
        </p>
      )}

      <ReportSummary report={data.report} />
    </div>
  )
}


function CountTile({ tone, value, label }: { tone: Tone; value: number; label: string }) {
  return (
    <div
      className={cn(
        'flex flex-col gap-0.5 rounded-lg border px-3 py-2',
        value > 0 && tone === 'bad' && 'border-destructive/40 bg-destructive/5',
        value > 0 && tone === 'good' && 'border-emerald-500/40 bg-emerald-500/5',
      )}
    >
      <span
        className={cn(
          'text-xl font-semibold leading-none tabular-nums',
          tone === 'bad' && value > 0 && 'text-destructive',
          tone === 'good' && value > 0 && 'text-emerald-600 dark:text-emerald-400',
          (value === 0 || tone === 'neutral') && 'text-muted-foreground',
        )}
      >
        {value}
      </span>
      <span className="text-xs text-muted-foreground">{label}</span>
    </div>
  )
}


const SEVERITY_TONE: Record<string, string> = {
  critical: 'bg-destructive/15 text-destructive',
  high: 'bg-destructive/15 text-destructive',
  medium: 'bg-amber-500/15 text-amber-700 dark:text-amber-400',
  low: 'bg-muted text-muted-foreground',
}


function SmellSection({
  testid, title, icon, tone, smells,
}: {
  testid: string
  title: string
  icon: React.ReactNode
  tone: Tone
  smells: TaskAnalysisSmell[]
}) {
  return (
    <section data-testid={testid} className="space-y-1.5">
      <h3 className="flex items-center gap-1.5 text-sm font-semibold">
        {icon}
        {title}
        <span className="font-normal text-muted-foreground">({smells.length})</span>
      </h3>
      <ul className="space-y-1">
        {smells.map((s, i) => (
          <li
            key={`${s.smell_type}:${s.entity_fqn || s.file_path}:${i}`}
            className={cn(
              'min-w-0 rounded-md border px-2.5 py-1.5',
              'border-l-2',
              tone === 'bad' ? 'border-l-destructive/60' : 'border-l-emerald-500/60',
            )}
          >
            <div className="flex items-center gap-2">
              <span className="font-mono text-xs text-foreground">{s.smell_type}</span>
              {s.severity && (
                <span
                  className={cn(
                    'rounded-md px-1.5 py-0.5 text-[11px] font-medium capitalize',
                    SEVERITY_TONE[s.severity.toLowerCase()] ?? 'bg-muted text-muted-foreground',
                  )}
                >
                  {s.severity}
                </span>
              )}
            </div>
            {(s.entity_fqn || s.file_path) && (
              <p className="mt-0.5 truncate font-mono text-[11px] text-muted-foreground">
                {s.entity_fqn || s.file_path}
              </p>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}


function ReportSummary({ report }: { report: Record<string, unknown> }) {
  const summary = report?.summary
  if (!summary || typeof summary !== 'object') return null
  const entries = Object.entries(summary as Record<string, unknown>)
  if (entries.length === 0) return null
  return (
    <div
      data-testid="quality-report-summary"
      className="flex flex-wrap gap-x-4 gap-y-1 border-t pt-2"
    >
      {entries.map(([k, v]) => (
        <span key={k} className="text-xs text-muted-foreground">
          <span className="font-mono">{k}</span>{' '}
          <span className="text-foreground/80 tabular-nums">{String(v)}</span>
        </span>
      ))}
    </div>
  )
}


function EmptyState({
  message, testid, spinner = false,
}: {
  message: string
  testid: string
  spinner?: boolean
}) {
  return (
    <div
      data-testid={testid}
      className="flex h-full flex-col items-center justify-center gap-3 px-8 text-center"
    >
      {spinner && <Loader2 className="h-4 w-4 animate-spin text-amber-500" />}
      <p className="max-w-md text-sm leading-relaxed text-muted-foreground">
        {message}
      </p>
    </div>
  )
}


function formatTimestamp(iso: string): string {
  // Best-effort short local time; fall back to the raw string on parse error.
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString(undefined, {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  })
}
