import type { TaskStatus } from '@/types/api'
import { cn } from '@/lib/utils'
import { STATUS_VISUAL, TONE_DOT, TONE_TEXT } from '../lib/status-visual'
import { FORWARD_CHAIN, FORWARD_INDEX } from '../lib/task-lifecycle'


/**
 * A task's status as a coloured dot and its name — the one way every
 * workspace surface, and the project dashboard, shows it.
 *
 * `withStep` adds where the task stands on the forward path ("step 3 of 6"),
 * which is how a phone shows the lifecycle the desktop draws as a stepper. A
 * task that left the path (abandoned, deleted) claims no step.
 */
export function TaskStatusBadge({
  status,
  withStep = false,
  className,
}: {
  status: TaskStatus
  withStep?: boolean
  className?: string
}) {
  const visual = STATUS_VISUAL[status]
  const index = FORWARD_INDEX[status]
  return (
    <span
      data-testid="task-status"
      data-tone={visual.tone}
      className={cn(
        'inline-flex items-center gap-1.5 whitespace-nowrap text-xs font-medium',
        TONE_TEXT[visual.tone],
        className,
      )}
    >
      <span aria-hidden="true" className={cn('h-2 w-2 shrink-0 rounded-full', TONE_DOT[visual.tone])} />
      {visual.label}
      {withStep && index >= 0 && (
        <span className="font-normal text-muted-foreground">
          · step {index + 1} of {FORWARD_CHAIN.length}
        </span>
      )}
    </span>
  )
}
