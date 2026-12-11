import { Ban, CheckCircle2, ChevronRight, Circle, CircleDot } from 'lucide-react'
import type { TaskStatus } from '@/types/api'
import { cn } from '@/lib/utils'
import { FORWARD_CHAIN, FORWARD_INDEX } from '../lib/task-lifecycle'
import { STATUS_VISUAL } from '../lib/status-visual'


/**
 * Where a task stands on its forward path: Created › Analyzing › Active ›
 * Submitted › Completed › Archived. Steps behind carry a check, the current one
 * is marked (`aria-current="step"`), the ones ahead are outlined — the same
 * marks the analysis progress screen uses for its stages. A task that left the
 * path (abandoned, deleted) dims the whole path and says where it went instead.
 *
 * It is wide: a phone shows `TaskStatusBadge withStep` in its place.
 */
export function LifecycleStrip({ status }: { status: TaskStatus }) {
  const index = FORWARD_INDEX[status]
  const leftThePath = index < 0

  return (
    <ol
      data-testid="task-lifecycle"
      aria-label="Task lifecycle"
      className="flex flex-wrap items-center gap-x-1 gap-y-1 text-xs"
    >
      {FORWARD_CHAIN.map((cell, i) => {
        const past = !leftThePath && i < index
        const current = !leftThePath && i === index
        const Icon = past ? CheckCircle2 : current ? CircleDot : Circle
        return (
          <li
            key={cell.status}
            aria-current={current ? 'step' : undefined}
            className={cn('flex items-center gap-1', leftThePath && 'opacity-50')}
          >
            <span
              className={cn(
                'inline-flex items-center gap-1 whitespace-nowrap',
                past && 'text-muted-foreground',
                current && 'font-semibold text-foreground',
                !past && !current && 'text-muted-foreground/70',
              )}
            >
              <Icon
                aria-hidden="true"
                className={cn(
                  'h-3.5 w-3.5 shrink-0',
                  past && 'text-emerald-600 dark:text-emerald-400',
                  current && 'text-amber-600 dark:text-amber-400',
                )}
              />
              {cell.label}
            </span>
            {i < FORWARD_CHAIN.length - 1 && (
              <ChevronRight aria-hidden="true" className="h-3 w-3 shrink-0 text-muted-foreground/40" />
            )}
          </li>
        )
      })}
      {leftThePath && (
        <li className="ml-1 inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 font-medium text-amber-700 dark:text-amber-400">
          <Ban aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
          {STATUS_VISUAL[status].label}
        </li>
      )}
    </ol>
  )
}


export default LifecycleStrip
