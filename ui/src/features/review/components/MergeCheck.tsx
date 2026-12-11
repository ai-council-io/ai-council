import type { ReactNode } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  CircleDashed,
  CircleHelp,
  Loader2,
  XCircle,
} from 'lucide-react'
import { cn } from '@/lib/utils'
import type { CheckStatus, Condition, ReviewCheck } from '../lib/merge-check'

/**
 * The review's answer to "can this be merged?" — the one loud element of the page.
 *
 * Tinted by its status the way the app tints a sentence that must not be skimmed
 * (`Notice`): red for blocked, amber for a review that cannot vouch, emerald for a
 * review that passed, neutral while there is nothing to judge. Beneath the headline,
 * the conditions it checked, each with its own mark — the answer arrives with its
 * evidence, never alone. The actions a person takes next sit at its foot, where the
 * decision is made.
 *
 * What the words may claim is decided in `lib/merge-check.ts`, not here.
 */
export function MergeCheck({ check, actions }: { check: ReviewCheck; actions?: ReactNode }) {
  const tone = STATUS_TONE[check.status]
  return (
    <section
      aria-label="Review check"
      data-status={check.status}
      className={cn('rounded-lg border', tone.surface)}
    >
      <div className="flex items-start gap-3 px-4 pt-4 pb-3">
        <span className={cn('mt-0.5 shrink-0', tone.ink)}>{tone.icon}</span>
        <div className="min-w-0 space-y-1">
          <h3 className={cn('text-base font-semibold leading-snug', tone.ink)}>{check.headline}</h3>
          {check.detail && (
            <p className="text-sm leading-relaxed text-muted-foreground">{check.detail}</p>
          )}
        </div>
      </div>
      {check.conditions.length > 0 && (
        <ul aria-label="Conditions" className="space-y-2 border-t border-inherit px-4 py-3">
          {check.conditions.map((condition) => (
            <ConditionRow key={condition.key} condition={condition} />
          ))}
        </ul>
      )}
      {actions && <div className="border-t border-inherit px-4 py-3">{actions}</div>}
    </section>
  )
}

const ICON = 'h-5 w-5'

const STATUS_TONE: Record<CheckStatus, { surface: string; ink: string; icon: ReactNode }> = {
  blocked: {
    surface: 'border-destructive/40 bg-destructive/5',
    ink: 'text-destructive',
    icon: <XCircle className={ICON} />,
  },
  'out-of-date': {
    surface: 'border-amber-500/40 bg-amber-500/5',
    ink: 'text-amber-700 dark:text-amber-400',
    icon: <AlertTriangle className={ICON} />,
  },
  incomplete: {
    surface: 'border-amber-500/40 bg-amber-500/5',
    ink: 'text-amber-700 dark:text-amber-400',
    icon: <AlertTriangle className={ICON} />,
  },
  passed: {
    surface: 'border-emerald-500/40 bg-emerald-500/5',
    ink: 'text-emerald-700 dark:text-emerald-400',
    icon: <CheckCircle2 className={ICON} />,
  },
  'not-reviewed': {
    surface: 'bg-muted/30',
    ink: 'text-foreground',
    icon: <CircleDashed className={cn(ICON, 'text-muted-foreground')} />,
  },
  unavailable: {
    surface: 'bg-muted/30',
    ink: 'text-foreground',
    icon: <CircleHelp className={cn(ICON, 'text-muted-foreground')} />,
  },
  loading: {
    surface: 'bg-muted/30',
    ink: 'text-muted-foreground',
    icon: <Loader2 className={cn(ICON, 'animate-spin')} />,
  },
}

/**
 * One condition: its mark, its label, and — when it is not met — why, in a muted
 * line beneath rather than behind a hover, so the reason is readable on a phone.
 *
 * A failed condition is red only when it is the one that blocks (a critical or high
 * problem); a gap the review could not close is amber, because it asks for another
 * look rather than a fix.
 */
function ConditionRow({ condition }: { condition: Condition }) {
  const { state, label, detail, key } = condition
  const mark =
    state === 'met' ? (
      <CheckCircle2 className="h-4 w-4 text-emerald-700 dark:text-emerald-400" />
    ) : state === 'failed' ? (
      key === 'problems' ? (
        <XCircle className="h-4 w-4 text-destructive" />
      ) : (
        <AlertTriangle className="h-4 w-4 text-amber-600 dark:text-amber-400" />
      )
    ) : (
      <CircleHelp className="h-4 w-4 text-muted-foreground" />
    )
  return (
    <li
      className="flex items-start gap-2 text-sm"
      data-condition={key}
      data-state={state}
      title={state === 'met' && detail ? detail : undefined}
    >
      <span className="mt-0.5 shrink-0" aria-hidden>
        {mark}
      </span>
      <span className="min-w-0">
        <span className="sr-only">{STATE_WORD[state]}: </span>
        <span className={cn(state === 'met' ? 'text-foreground' : 'font-medium')}>{label}</span>
        {state !== 'met' && detail && (
          <span className="block text-xs leading-relaxed text-muted-foreground">{detail}</span>
        )}
      </span>
    </li>
  )
}

/** What the mark means, for a reader who cannot see it. */
const STATE_WORD: Record<Condition['state'], string> = {
  met: 'Met',
  failed: 'Not met',
  unknown: 'Unknown',
}
