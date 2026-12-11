import { Link } from 'react-router'
import { Button } from '@/components/ui/button'
import { Play } from 'lucide-react'

interface EmptyStateProps {
  icon: React.ReactNode
  title: string
  /** Widened from `string` so a caller can mark up part of it — the review
   *  screen sets a count in `tabular-nums` inside its sentence. A string is a
   *  ReactNode, so every existing caller is unaffected. */
  description: React.ReactNode
  projectId?: string
  /** Compact mode: smaller padding, no full-height stretch. Use inside content areas. */
  compact?: boolean
  /** The way out of this state. An empty screen with no action is a dead end. */
  action?: React.ReactNode
}

export function EmptyState({ icon, title, description, projectId, compact, action }: EmptyStateProps) {
  return (
    <div className={compact
      ? 'flex flex-col items-center justify-center gap-3 py-10'
      : 'flex h-full flex-col items-center justify-center gap-4 py-16'
    }>
      <div className="text-muted-foreground opacity-50">{icon}</div>
      <div className="text-center max-w-sm">
        <h3 className={compact ? 'text-base font-semibold' : 'text-lg font-semibold'}>{title}</h3>
        <p className="text-sm text-muted-foreground mt-1">{description}</p>
      </div>
      {action && <div className="mt-2">{action}</div>}
      {projectId && (
        <Button asChild size="sm" className="gap-2 mt-2">
          <Link to={`/projects/${projectId}`}>
            <Play className="h-4 w-4" />
            Go to Project &amp; Run Analysis
          </Link>
        </Button>
      )}
    </div>
  )
}
