import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { Card } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { EmptyState } from '@/components/common/EmptyState'
import { TrendingUp } from 'lucide-react'
import { cn } from '@/lib/utils'
import { getWorkflowFunnel } from '../api/telemetryApi'

// The window the funnel counts over, measured back from now. It replaced the weekly telemetry
// report (removed 2026-09-22): that froze one calendar week into a knowledge entry nobody could
// read, while the events behind it are kept 15 months and any window can be asked for live.
const PERIODS = [
  { key: '7d', label: 'Last 7 days', phrase: 'the last 7 days', days: 7 },
  { key: '30d', label: 'Last 30 days', phrase: 'the last 30 days', days: 30 },
  { key: 'all', label: 'All time', phrase: 'all recorded time', days: null },
] as const

type Period = (typeof PERIODS)[number]

function funnelWindow(period: Period): { from?: number } {
  return period.days === null ? {} : { from: Math.floor(Date.now() / 1000) - period.days * 86_400 }
}

// Humanized label + hint for each raw funnel stage name. The hint lists the
// tools/events that mark a session as having reached the stage.
const STAGE_META: Record<string, { label: string; hint: string }> = {
  sessions: { label: 'Sessions', hint: 'All agent sessions' },
  first_search: {
    label: 'Gathered context',
    hint: 'search_code / grep / find_usages / explore_entity / brief_me_on / get_knowledge',
  },
  pre_edit_check: {
    label: 'Checked conventions',
    hint: 'check_conventions_before_editing / find_similar_implementations',
  },
  edit: { label: 'Edited code', hint: 'made file edits (file_edit hook events)' },
  checklist: {
    label: 'Got the checklist',
    hint: 'the Stop hook delivered the end-of-turn checklist (completion_checkpoint, outcome delivered)',
  },
  completed: { label: 'Completed', hint: 'session ended normally' },
}

// Low penetration on the convention-check and checklist stages is the signal we
// want to surface — tint those bars when it is weak.
function barClass(stageName: string, pct: number): string {
  const isEnforcement = stageName === 'pre_edit_check' || stageName === 'checklist'
  if (isEnforcement && pct < 25) return 'bg-orange-500'
  return 'bg-primary'
}

export function EffectivenessPanel() {
  const [period, setPeriod] = useState<Period>(PERIODS[PERIODS.length - 1])
  const { data, isLoading } = useQuery({
    queryKey: ['workflow-funnel', period.key],
    // The window is computed at fetch time, so each 30 s refetch slides it with the clock.
    queryFn: () => getWorkflowFunnel(funnelWindow(period)),
    // Keep the last answer on screen while another window loads: without it the card, and the
    // switch inside it, would collapse into a spinner on every click.
    placeholderData: keepPreviousData,
    refetchInterval: 30_000,
    // No `refetchIntervalInBackground`: this is a panel, and the pause a
    // hidden tab imposes is CORRECT here — nobody is waiting on an outcome.
    // What bounds the staleness on RETURN is this interval, not a focus
    // refetch: nothing here sets `refetchOnWindowFocus`, so it keeps the
    // library default of true — and that only fires on STALE data, which
    // `defaultQueryOptions`' five-minute `staleTime` prevents. Stated rather
    // than left to the default, because the default is also what a site that
    // DOES need the flag looks like.
  })

  if (isLoading) {
    return (
      <Card className="p-8">
        <LoadingSpinner />
      </Card>
    )
  }

  const total = data?.total_sessions ?? 0
  const steps = data?.steps ?? []
  // Coverage for this funnel (AF-371). Every step counts sessions that REACHED it,
  // so a lost event removes a session from a step it did reach and every conversion
  // under-reports — in the direction that reads as health.
  const dropped = data?.dropped_events ?? 0

  // The empty state is CONDITIONAL on nothing having been lost. "No telemetry yet"
  // is a statement about the project; under a known ingest gap it would be a
  // statement about our own inability, wearing an observation's clothes.
  const empty = (total === 0 || steps.length === 0) && dropped === 0
  // Nothing recorded at all: the switch could not find anything either, so it is not offered.
  // A NARROWED window that is empty keeps the card and the switch, or there is no way back.
  if (empty && period.days === null) {
    return (
      <EmptyState
        icon={<TrendingUp className="h-8 w-8" />}
        title="No telemetry yet"
        description="Adoption metrics appear once agent sessions are recorded."
      />
    )
  }

  return (
    <Card className="p-4 space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <TrendingUp className="h-4 w-4 text-muted-foreground" />
          <h4 className="text-sm font-medium">Dev-assist adoption</h4>
        </div>
        <div className="flex items-center gap-2">
          {dropped > 0 && (
            <Badge data-testid="funnel-dropped-badge" variant="destructive">
              {dropped} lost
            </Badge>
          )}
          <Badge variant="outline" className="text-[10px]">
            {total} sessions · % reaching each stage
          </Badge>
        </div>
      </div>

      <div role="group" aria-label="Period" className="flex flex-wrap gap-1.5">
        {PERIODS.map((p) => (
          <button
            key={p.key}
            type="button"
            aria-pressed={p.key === period.key}
            onClick={() => setPeriod(p)}
            className={cn(
              'rounded-full px-3 py-1 text-xs font-medium transition-colors',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
              p.key === period.key
                ? 'bg-primary text-primary-foreground'
                : 'bg-muted text-muted-foreground hover:bg-muted/80',
            )}
          >
            {p.label}
          </button>
        ))}
      </div>

      {empty && (
        <p className="text-sm text-muted-foreground" data-testid="funnel-window-empty">
          No agent sessions in {period.phrase}.
        </p>
      )}

      {dropped > 0 && (
        <p
          className="text-xs text-muted-foreground"
          data-testid="funnel-dropped-hint"
        >
          {dropped} event{dropped === 1 ? '' : 's'} never reached the database in this
          range. Each stage counts the sessions that reached it, so every bar and every
          conversion below under-reports — read them as a floor, not as the measurement.
        </p>
      )}

      <div className="space-y-3">
        {steps.map((step) => {
          const meta = STAGE_META[step.name] ?? { label: step.name, hint: '' }
          const pct = total > 0 ? (step.reached_count / total) * 100 : 0
          return (
            <div key={step.name}>
              <div className="flex items-baseline justify-between mb-1">
                <span className="text-sm font-medium" title={meta.hint}>
                  {meta.label}
                </span>
                <span className="text-xs text-muted-foreground tabular-nums">
                  {step.reached_count}{' '}
                  <span className="opacity-60">({pct.toFixed(0)}%)</span>
                </span>
              </div>
              <div className="h-2 w-full rounded-full bg-muted overflow-hidden">
                <div
                  className={`h-full rounded-full transition-all ${barClass(step.name, pct)}`}
                  style={{ width: `${Math.min(100, Math.max(0, pct))}%` }}
                />
              </div>
            </div>
          )
        })}
      </div>

      <FunnelReading />
    </Card>
  )
}

/** How to read the gaps between stages — the caption under the bars. */
function FunnelReading() {
  return (
    <p className="text-xs text-muted-foreground leading-relaxed">
      Each stage independently counts the sessions that reached it (not a
      strict funnel). A wide gap between <span className="font-medium">Edited code</span> and{' '}
      <span className="font-medium">Checked conventions</span> means the convention
      checks are available but rarely used — adoption, not capability, is the lever.
      A gap between <span className="font-medium">Edited code</span> and{' '}
      <span className="font-medium">Got the checklist</span> means the end-of-turn
      checklist did not arrive: the Stop hook asks for it once per session that
      leaves uncommitted changes, and the Completion checklist panel counts the misses.
    </p>
  )
}

export default EffectivenessPanel
