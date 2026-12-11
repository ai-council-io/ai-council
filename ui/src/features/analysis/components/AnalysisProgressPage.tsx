import { useEffect, useState, type ReactNode } from 'react'
import { useParams, useNavigate } from 'react-router'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Progress } from '@/components/ui/progress'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { LogOutput } from '@/components/common/LogOutput'
import { useProject } from '@/features/projects/api/use-project'
import { useAnalysisProgress } from '../api/use-analysis-progress'
import { useCancelAnalysis } from '../api/use-cancel-analysis'
import { useStartAnalysis } from '../api/use-start-analysis'
import {
  ANALYSIS_PHASES,
  describeRun,
  readStages,
  type AnalysisStage,
  type RunTone,
  type StageState,
} from '../lib/analysis-stages'
import { StartCommits } from './StartCommits'
import { cn } from '@/lib/utils'
import { formatAbsoluteDate, formatDuration } from '@/lib/format-date'
import {
  AlertTriangle,
  ArrowLeft,
  Ban,
  CheckCircle2,
  Circle,
  CircleDashed,
  CircleHelp,
  Clock,
  Info,
  Loader2,
  RotateCcw,
  XCircle,
} from 'lucide-react'
import { extractApiError } from '@/lib/api-errors'

const NO_NOTICES: string[] = []

/**
 * Synthetic status for a run that reached the end but lost work on the way
 * — a source scan that never ran, a pull that failed, vectorization that
 * gave up. The backend persists these as COMPLETED with a non-empty
 * `error_message`; treating that as a plain success is what let a dead
 * SonarQube go unnoticed for a whole analysis. It is not an app-level
 * status: it exists only in this map, derived from the pair.
 */
const COMPLETED_WITH_WARNINGS = 'COMPLETED_WITH_WARNINGS'

const statusConfig: Record<
  string,
  { label: string; variant: 'default' | 'secondary' | 'destructive' | 'outline'; className?: string }
> = {
  PENDING: { label: 'Queued', variant: 'outline' },
  RUNNING: { label: 'Running', variant: 'secondary' },
  COMPLETED: { label: 'Completed', variant: 'default' },
  [COMPLETED_WITH_WARNINGS]: {
    label: 'Completed with warnings',
    variant: 'outline',
    className: 'border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300',
  },
  FAILED: { label: 'Failed', variant: 'destructive' },
  CANCELLED: { label: 'Cancelled', variant: 'outline' },
}

/**
 * Fold the (status, error_message) pair into the status the user should see.
 * A completed job carrying an error message finished with parts missing.
 */
function displayStatus(status: string, errorMessage: string | null | undefined): string {
  if (status === 'COMPLETED' && errorMessage) return COMPLETED_WITH_WARNINGS
  return status
}

const TERMINAL = new Set(['COMPLETED', 'FAILED', 'CANCELLED'])

/** A clock that moves once a second while `ticking`, and stands still otherwise. */
function useNow(ticking: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!ticking) return
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [ticking])
  return now
}

/**
 * How long the run has been going, from the job's own timestamps — the server's clock, so a
 * reload does not restart it. Nothing before the run starts, and nothing for a finished row that
 * carries no end (a job written before the timestamps reached this page).
 */
function clockLine(
  status: string,
  startedAt: string | null | undefined,
  finishedAt: string | null | undefined,
  now: number,
): string | null {
  if (!startedAt) return null
  if (!TERMINAL.has(status)) return `Running for ${formatDuration(startedAt, new Date(now).toISOString())}`
  if (!finishedAt) return null
  const took = formatDuration(startedAt, finishedAt)
  return status === 'COMPLETED' ? `Took ${took}` : `Stopped after ${took}`
}

const ICON = 'h-5 w-5'
const SPIN = 'animate-spin motion-reduce:animate-none'

/** The app's own tints (the review page's merge check speaks the same way): sky while it runs. */
const TONE: Record<RunTone, { surface: string; ink: string; headline: string; icon: ReactNode }> = {
  running: {
    surface: 'border-sky-500/40 bg-sky-500/5',
    ink: 'text-sky-700 dark:text-sky-400',
    headline: 'text-foreground',
    icon: <Loader2 className={cn(ICON, SPIN)} />,
  },
  success: {
    surface: 'border-emerald-500/40 bg-emerald-500/5',
    ink: 'text-emerald-700 dark:text-emerald-400',
    headline: 'text-emerald-700 dark:text-emerald-400',
    icon: <CheckCircle2 className={ICON} />,
  },
  warning: {
    surface: 'border-amber-500/40 bg-amber-500/5',
    ink: 'text-amber-700 dark:text-amber-400',
    headline: 'text-amber-800 dark:text-amber-300',
    icon: <AlertTriangle className={ICON} />,
  },
  failed: {
    surface: 'border-destructive/40 bg-destructive/5',
    ink: 'text-destructive',
    headline: 'text-destructive',
    icon: <XCircle className={ICON} />,
  },
  neutral: {
    surface: 'bg-muted/30',
    ink: 'text-muted-foreground',
    headline: 'text-foreground',
    icon: <Clock className={ICON} />,
  },
}

export default function AnalysisProgressPage() {
  const { id: projectId, jobId } = useParams<{ id: string; jobId: string }>()
  const navigate = useNavigate()
  const { data: progress, isLoading, error } = useAnalysisProgress(jobId)
  const { data: project } = useProject(projectId)
  const cancelMutation = useCancelAnalysis()
  const startAnalysis = useStartAnalysis()

  const status = progress?.status ?? 'PENDING'
  const running = !TERMINAL.has(status)
  const now = useNow(running && Boolean(progress?.started_at))

  const handleRetry = async () => {
    if (!projectId) return
    try {
      const result = await startAnalysis.mutateAsync({ project_id: projectId })
      navigate(`/projects/${projectId}/analysis/${result.job_id}`, { replace: true })
    } catch {
      // If retry fails, go back to project page
      navigate(`/projects/${projectId}`)
    }
  }

  // Auto-leave on a clean success only. A run that ended with warnings keeps
  // the user on this page: bouncing them to the project after 3 seconds is
  // exactly how a failed SonarQube scan stayed invisible. They dismiss it by
  // navigating themselves, having read what broke.
  const finishedClean = progress?.status === 'COMPLETED' && !progress.error_message

  // ...and only for a run this page WATCHED finish. A finished run opened from the project's
  // history is someone sitting down to read it, and a countdown started on arrival closes that
  // page before they have. So the page remembers the job it saw unfinished — the job, not a bare
  // flag: `Retry` moves to another job id on the same route, which re-renders this component
  // rather than remounting it, and a flag would travel with it.
  const [watchedJob, setWatchedJob] = useState<string | null>(null)
  const unfinished = Boolean(progress) && !TERMINAL.has(status)
  // Adjusting state during render rather than in an effect: the value is derived from the data
  // this render already holds, and React re-renders with it before committing anything.
  if (unfinished && jobId && watchedJob !== jobId) setWatchedJob(jobId)

  const leavingForProject = finishedClean && watchedJob === jobId

  useEffect(() => {
    if (!leavingForProject) return
    const timer = setTimeout(() => {
      navigate(`/projects/${projectId}`)
    }, 3000)
    return () => clearTimeout(timer)
  }, [leavingForProject, projectId, navigate])

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <LoadingSpinner size={32} />
      </div>
    )
  }

  if (error) {
    return (
      <div className="p-6">
        <div className="rounded-lg border border-destructive/50 bg-destructive/10 p-6 text-center">
          <p className="text-sm text-destructive">
            Failed to load progress: {extractApiError(error, 'Unknown error')}
          </p>
        </div>
      </div>
    )
  }

  const shownStatus = displayStatus(status, progress?.error_message)
  const config = statusConfig[shownStatus] ?? statusConfig.PENDING
  const completedWithWarnings = shownStatus === COMPLETED_WITH_WARNINGS
  const notices = progress?.notices ?? NO_NOTICES
  const currentLayer = progress?.current_layer ?? null
  const run = describeRun({ status, currentLayer, errorMessage: progress?.error_message })
  const states = readStages(status, currentLayer)
  const percent = progress?.progress_percent ?? 0
  const clock = clockLine(status, progress?.started_at, progress?.finished_at, now)

  const icon =
    status === 'CANCELLED' ? <Ban className={ICON} />
    : status === 'COMPLETED' && run.tone === 'neutral' ? <CircleDashed className={ICON} />
    : TONE[run.tone].icon

  return (
    <div className="space-y-6 p-4 lg:p-6">
      <Button variant="ghost" size="sm" onClick={() => navigate(`/projects/${projectId}`)}>
        <ArrowLeft className="mr-2 h-4 w-4" />
        <span className="truncate">{project?.name ? `Back to ${project.name}` : 'Back to project'}</span>
      </Button>

      <Card>
        <CardHeader>
          <div className="flex items-center justify-between gap-3">
            <CardTitle className="min-w-0 truncate">Analysis</CardTitle>
            <Badge variant={config.variant} className={cn('shrink-0', config.className)}>
              {config.label}
            </Badge>
          </div>
          {/* Where the run started from (ADR-203): recorded by its first update after the clone,
              so a running or a stopped run names it too. */}
          <div className="pt-1" data-testid="analysis-start-commits">
            <StartCommits commits={progress?.commits} running={running} />
          </div>
        </CardHeader>
        <CardContent className="space-y-6">
          <section
            aria-label="Where the analysis is"
            data-tone={run.tone}
            className={cn('rounded-lg border', TONE[run.tone].surface)}
          >
            <div className="flex items-start gap-3 p-4">
              <span className={cn('mt-0.5 shrink-0', TONE[run.tone].ink)} aria-hidden>
                {icon}
              </span>
              <div className="min-w-0 flex-1 space-y-3">
                <div className="space-y-1" aria-live="polite">
                  <h2 className={cn('text-base font-semibold leading-snug', TONE[run.tone].headline)}>
                    {run.headline}
                  </h2>
                  {(run.detail || leavingForProject) && (
                    <p className="text-sm leading-relaxed text-muted-foreground">
                      {run.detail || 'Returning to the project in a moment.'}
                    </p>
                  )}
                </div>

                {/* A stopped run's percent is not where it stopped — the workflow resets it to 0
                    on failure — so the stages below say where instead. */}
                {(running || status === 'COMPLETED') && (
                  <div className="flex items-center gap-3">
                    <Progress value={percent} aria-label="Analysis progress" className="min-w-0 flex-1" />
                    <span className="w-10 shrink-0 text-right text-sm font-medium tabular-nums">
                      {percent}%
                    </span>
                  </div>
                )}

                {clock && (
                  <p
                    className="text-xs text-muted-foreground tabular-nums"
                    title={progress?.started_at ? `Started ${formatAbsoluteDate(progress.started_at)}` : undefined}
                  >
                    {clock}
                  </p>
                )}

                {completedWithWarnings && (
                  <LogOutput tone="warning" data-testid="analysis-warning-output">
                    {progress?.error_message ?? ''}
                  </LogOutput>
                )}
                {status === 'FAILED' && progress?.error_message && (
                  <LogOutput tone="danger" data-testid="analysis-error-output">
                    {progress.error_message}
                  </LogOutput>
                )}
              </div>
            </div>
          </section>

          {/* Notices — what the run wants its reader to know that is NOT a failure (a knowledge
              rebind that advanced and stopped at its budget, say). Neutral on purpose: amber
              means "something is missing, fix it", and these ask nothing of the reader. */}
          {status === 'COMPLETED' && notices.length > 0 && (
            <div
              className="flex items-start gap-2 rounded-lg border border-border bg-muted/40 p-4"
              data-testid="analysis-notices"
            >
              <Info className="mt-0.5 h-5 w-5 shrink-0 text-muted-foreground" />
              <div className="min-w-0 flex-1 space-y-1">
                <p className="text-sm font-medium">Worth knowing about this run</p>
                <LogOutput tone="inherit" className="text-muted-foreground">
                  {notices.join('\n')}
                </LogOutput>
              </div>
            </div>
          )}

          <StageRail states={states} />

          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3 border-t pt-4">
            <div className="flex items-center gap-2">
              {running && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => jobId && cancelMutation.mutate(jobId)}
                  disabled={cancelMutation.isPending}
                >
                  <Ban className="mr-1.5 h-3.5 w-3.5" />
                  {cancelMutation.isPending ? 'Cancelling...' : 'Cancel'}
                </Button>
              )}
              {(status === 'FAILED' || status === 'CANCELLED' || completedWithWarnings) && projectId && (
                <Button variant="outline" size="sm" onClick={handleRetry} disabled={startAnalysis.isPending}>
                  <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
                  {startAnalysis.isPending ? 'Starting...' : 'Retry'}
                </Button>
              )}
            </div>
            <p className="min-w-0 text-xs text-muted-foreground">
              Job <code className="break-all rounded bg-muted px-1 py-0.5 font-mono">{jobId}</code>
            </p>
          </div>
        </CardContent>
      </Card>
    </div>
  )
}

const MARK = 'h-3.5 w-3.5'

/** How a stage looks in each state, and the word a screen reader says for it. */
const STAGE_LOOK: Record<StageState, { chip: string; icon: ReactNode; word: string }> = {
  done: {
    chip: 'text-foreground',
    icon: <CheckCircle2 className={cn(MARK, 'text-emerald-600 dark:text-emerald-400')} />,
    word: 'Done',
  },
  running: {
    chip: 'bg-sky-500/10 font-medium text-sky-800 ring-1 ring-inset ring-sky-500/40 dark:text-sky-300',
    icon: <Loader2 className={cn(MARK, SPIN)} />,
    word: 'Running now',
  },
  pending: {
    chip: 'text-muted-foreground',
    icon: <Circle className={cn(MARK, 'text-muted-foreground/60')} />,
    word: 'Not started',
  },
  failed: {
    chip: 'bg-destructive/10 font-medium text-destructive ring-1 ring-inset ring-destructive/40',
    icon: <XCircle className={MARK} />,
    word: 'Failed here',
  },
  stopped: {
    chip: 'bg-muted font-medium text-foreground ring-1 ring-inset ring-border',
    icon: <Ban className={MARK} />,
    word: 'Stopped here',
  },
  'not-reached': {
    chip: 'text-muted-foreground/70',
    icon: <CircleDashed className={MARK} />,
    word: 'Not reached',
  },
  skipped: {
    chip: 'text-muted-foreground/70',
    icon: <CircleDashed className={MARK} />,
    word: 'Skipped',
  },
  unknown: {
    chip: 'text-muted-foreground',
    icon: <CircleHelp className={cn(MARK, 'text-muted-foreground/70')} />,
    word: 'Not recorded',
  },
}

const LIVE: ReadonlySet<StageState> = new Set(['running', 'failed', 'stopped'])

/** Where each phase's stages start in the order `readStages` answers in. */
const PHASE_STARTS = ANALYSIS_PHASES.map((_, i) =>
  ANALYSIS_PHASES.slice(0, i).reduce((sum, phase) => sum + phase.stages.length, 0),
)

/**
 * Every stage of a run, grouped by what it works on, in the order it runs.
 *
 * Stages WRAP inside their phase rather than sharing one row: fourteen cells in a single flex row
 * had no room for their labels, and on Safari, whose fonts run wider, they overflowed the card.
 * The phase column is a fixed track beside a `minmax(0, 1fr)` one, so nothing a stage carries can
 * widen the page; on a phone the phase name sits above its stages instead.
 */
function StageRail({ states }: { states: StageState[] }) {
  return (
    <ol aria-label="Analysis stages" className="space-y-3 sm:space-y-2">
      {ANALYSIS_PHASES.map((phase, p) => {
        const own = states.slice(PHASE_STARTS[p], PHASE_STARTS[p] + phase.stages.length)
        const live = own.some((state) => LIVE.has(state))
        return (
          <li
            key={phase.title}
            className="grid gap-x-4 gap-y-1 sm:grid-cols-[6.5rem_minmax(0,1fr)] sm:items-start"
          >
            <span
              className={cn(
                'text-xs leading-6',
                live ? 'font-medium text-foreground' : 'text-muted-foreground',
              )}
            >
              {phase.title}
            </span>
            <ol className="flex min-w-0 flex-wrap gap-1.5">
              {phase.stages.map((stage, i) => (
                <StageChip key={stage.key} stage={stage} state={own[i] ?? 'pending'} />
              ))}
            </ol>
          </li>
        )
      })}
    </ol>
  )
}

function StageChip({ stage, state }: { stage: AnalysisStage; state: StageState }) {
  const look = STAGE_LOOK[state]
  return (
    <li
      data-stage={stage.key}
      data-state={state}
      aria-current={state === 'running' ? 'step' : undefined}
      title={`${stage.code ? `${stage.code} ` : ''}${stage.label}: ${stage.detail}`}
      className={cn(
        'inline-flex h-6 items-center gap-1 whitespace-nowrap rounded-md px-1.5 text-xs',
        look.chip,
      )}
    >
      <span className="shrink-0" aria-hidden>
        {look.icon}
      </span>
      <span className="sr-only">{look.word}: </span>
      {stage.code && (
        <span className={cn(state === 'running' || state === 'failed' ? undefined : 'text-muted-foreground')}>
          {stage.code}
        </span>
      )}
      <span>{stage.label}</span>
    </li>
  )
}
