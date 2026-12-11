import { useNavigate, Link } from 'react-router'
import type { FitnessFunctionItem, FitnessOffender } from '@/types/api'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent } from '@/components/ui/card'
import { Check, AlertTriangle, X, ExternalLink, Minus } from 'lucide-react'

interface FitnessFunctionCardProps {
  item: FitnessFunctionItem
  projectId?: string
}

const OFFENDERS_SHOWN = 5

const STATUS_CONFIG: Record<
  string,
  { icon: React.ReactNode; color: string; bg: string }
> = {
  pass: {
    icon: <Check className="h-4 w-4" />,
    color: 'text-green-700 dark:text-green-400',
    bg: 'bg-green-50 dark:bg-green-900/20 border-green-200 dark:border-green-800',
  },
  warning: {
    icon: <AlertTriangle className="h-4 w-4" />,
    color: 'text-yellow-700 dark:text-yellow-400',
    bg: 'bg-yellow-50 dark:bg-yellow-900/20 border-yellow-200 dark:border-yellow-800',
  },
  fail: {
    icon: <X className="h-4 w-4" />,
    color: 'text-red-700 dark:text-red-400',
    bg: 'bg-red-50 dark:bg-red-900/20 border-red-200 dark:border-red-800',
  },
  // Nothing on this project could be measured for the check: no verdict, so no verdict colour.
  not_measured: {
    icon: <Minus className="h-4 w-4" />,
    color: 'text-muted-foreground',
    bg: 'bg-muted/30 border-border',
  },
}

/**
 * The offenders the analysis named for this very check. They used to be guessed from the check's
 * display name, and the complexity check borrowed the long-method smells.
 */
function OffenderList({ item, projectId }: FitnessFunctionCardProps) {
  const offenders = item.status === 'fail' ? (item.offenders ?? []) : []
  const shown = offenders.slice(0, OFFENDERS_SHOWN)
  if (shown.length === 0) return null
  // The check counts them all and names the first few, so the rest is its count minus the shown.
  const counted = item.current_value !== null && /^\d+$/.test(item.current_value)
    ? Number(item.current_value)
    : offenders.length
  return (
    <div className="pt-2 border-t space-y-1.5">
      <div className="flex flex-col gap-1">
        {shown.map((offender) => (
          <OffenderButton
            key={`${offender.fqn ?? ''}|${offender.name}|${offender.detail}`}
            offender={offender}
            projectId={projectId}
          />
        ))}
        <UnnamedOffenders count={counted - shown.length} kind={item.offender_kind} projectId={projectId} />
      </div>
    </div>
  )
}

function OffenderButton({ offender, projectId }: { offender: FitnessOffender; projectId?: string }) {
  const navigate = useNavigate()
  return (
    <button
      type="button"
      disabled={!offender.fqn}
      className="inline-flex items-center gap-1.5 text-xs hover:bg-background/80 rounded px-1.5 py-1 transition-colors text-left group min-w-0 disabled:cursor-default"
      title={offender.detail}
      onClick={() => projectId && offender.fqn && navigate(`/projects/${projectId}/code?fqn=${encodeURIComponent(offender.fqn)}`)}
    >
      <ExternalLink className="h-3 w-3 text-muted-foreground group-hover:text-foreground shrink-0" />
      <span className="font-mono text-xs truncate">{offender.name}</span>
    </button>
  )
}

/** The rest of the count: a link to the issues list when the offenders are smells, plain text when not. */
function UnnamedOffenders({ count, kind, projectId }: { count: number; kind?: string | null; projectId?: string }) {
  if (count <= 0) return null
  if (projectId && kind) {
    return (
      <Link to={`/projects/${projectId}/quality?type=${kind}`} className="text-xs text-primary hover:underline px-1.5">
        +{count} more
      </Link>
    )
  }
  return <span className="text-xs text-muted-foreground px-1.5">+{count} more</span>
}

export function FitnessFunctionCard({ item, projectId }: FitnessFunctionCardProps) {
  // An unknown status is not a pass: it falls back to "not measured", never to green.
  const config = STATUS_CONFIG[item.status] ?? STATUS_CONFIG.not_measured

  return (
    <Card className={`border ${config.bg}`}>
      <CardContent className="p-4 space-y-2">
        <div className="flex items-start justify-between">
          <div className="flex items-center gap-2">
            <span className={config.color}>{config.icon}</span>
            <span className="font-medium text-sm">{item.name}</span>
          </div>
          <Badge variant="outline" className="text-xs shrink-0">
            {item.status.replace('_', ' ')}
          </Badge>
        </div>

        <div className="flex items-center justify-between text-xs text-muted-foreground">
          <span>
            Current:{' '}
            {item.current_value === null ? (
              <span className="italic">not measured</span>
            ) : (
              <strong className="text-foreground">{item.current_value}</strong>
            )}
          </span>
          <span>
            Threshold: <strong className="text-foreground">{item.threshold}</strong>
          </span>
        </div>

        <p className="text-xs text-muted-foreground">
          {item.quality_attribute}
        </p>

        {/* The check's own offenders — always visible for failing checks */}
        <OffenderList item={item} projectId={projectId} />
      </CardContent>
    </Card>
  )
}
