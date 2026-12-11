import { severityAccent } from '@/features/quality/lib/source-display'
import { cn } from '@/lib/utils'
import { reviewSeverityRank } from '../lib/feed-order'

/**
 * How many findings of each grade, worst first — the dots of the Quality screens'
 * ramp, so a `critical` here is the same colour as a `critical` there.
 *
 * The EMPTY key is an ungraded finding and is printed as "ungraded", never as
 * `info`: `info` is the lowest grade a model can assign, and folding the two would
 * bury a finding nobody graded among the trivial ones. It sorts after the serious
 * grades and before the minor ones (`reviewSeverityRank`).
 */
export function SeveritySummary({
  counts,
  className,
}: {
  counts: Record<string, number>
  className?: string
}) {
  const grades = Object.entries(counts).sort(
    ([a], [b]) => reviewSeverityRank(a) - reviewSeverityRank(b),
  )
  return (
    <span className={cn('flex flex-wrap items-center gap-x-3 gap-y-1 text-xs', className)}>
      {grades.map(([severity, n]) => (
        <span key={severity || 'ungraded'} className="flex items-center gap-1.5">
          <span
            aria-hidden
            className={cn(
              'size-1.5 rounded-full',
              severity ? severityAccent(severity).dot : 'bg-muted-foreground/40',
            )}
          />
          <span className="tabular-nums text-muted-foreground">
            {n} {severity || 'ungraded'}
          </span>
        </span>
      ))}
    </span>
  )
}
