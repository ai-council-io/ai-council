import { Link as RouterLink } from 'react-router'
import { ArrowLeft, GitBranch, RefreshCw } from 'lucide-react'
import { LifecycleStrip } from './LifecycleStrip'
import { TaskMoreMenu } from './TaskMoreMenu'
import { TaskStatusBadge } from './TaskStatusBadge'
import type { TaskStatus } from '@/types/api'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// TaskHeaderStrip — the page header of a task. The H1 is the user-editable   #
// task name (or "Untitled task"); project and branch sit beneath it. The     #
// lifecycle is a stepper from md up and one status line on a phone.         #
// "Tasks" leads back to the task list — it once led to `/`, the Projects    #
// page, from inside a task.                                                  #
// --------------------------------------------------------------------------- #


export interface TaskHeaderStripProps {
  taskId: string
  /** Human-readable label for delete modal: ``project · branch``. */
  taskFullName: string
  /** Trimmed user-editable task name, or `null` when unnamed. */
  taskName: string | null
  projectLabel: string
  branch: string
  status: TaskStatus
  isTerminal: boolean
  /** True while the task lifecycle is still moving (non-terminal). */
  isPolling: boolean
  /** Optional reconnect callback — when the workspace WS hit a fatal error
   *  and the user can manually retry. Pass `undefined` to hide the item. */
  onRetryConnection?: () => void
  onAfterAbandon: () => void
  onAfterDelete: () => void
}


export function TaskHeaderStrip({
  taskId,
  taskFullName,
  taskName,
  projectLabel,
  branch,
  status,
  isTerminal,
  isPolling,
  onRetryConnection,
  onAfterAbandon,
  onAfterDelete,
}: TaskHeaderStripProps) {
  const isUnnamed = taskName === null

  return (
    <header
      data-testid="task-header-strip"
      className="shrink-0 space-y-2 border-b bg-background px-4 py-3 sm:px-6"
    >
      <div className="flex items-center justify-between gap-3">
        <RouterLink
          to="/workspace"
          className="inline-flex items-center gap-1 text-sm text-muted-foreground transition-colors hover:text-foreground"
        >
          <ArrowLeft aria-hidden="true" className="h-4 w-4" />
          Tasks
        </RouterLink>
        <TaskMoreMenu
          taskId={taskId}
          taskName={taskFullName}
          currentName={taskName}
          isTerminal={isTerminal}
          onRetryConnection={onRetryConnection}
          onAfterAbandon={onAfterAbandon}
          onAfterDelete={onAfterDelete}
        />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2">
        <h1
          data-testid="task-h1"
          data-state={isUnnamed ? 'unnamed' : 'named'}
          className={cn(
            'min-w-0 max-w-full truncate text-2xl font-bold tracking-tight',
            isUnnamed && 'font-normal italic text-muted-foreground',
          )}
        >
          {taskName ?? 'Untitled task'}
        </h1>
        <div className="hidden shrink-0 md:flex">
          <LifecycleStrip status={status} />
        </div>
      </div>

      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted-foreground">
        <span data-testid="task-status-phone" className="md:hidden">
          <TaskStatusBadge status={status} withStep />
        </span>
        <span className="flex min-w-0 items-center gap-1.5">
          <span className="truncate">{projectLabel}</span>
          <GitBranch aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
          <code className="min-w-0 truncate font-mono text-xs">{branch}</code>
        </span>
        {isPolling && (
          <span
            data-testid="task-auto-refresh"
            title="The task's status is read again every few seconds until it settles"
            className="inline-flex items-center gap-1 text-xs"
          >
            <RefreshCw aria-hidden="true" className="h-3 w-3 animate-spin [animation-duration:3s]" />
            Auto-refresh
          </span>
        )}
      </div>
    </header>
  )
}


export default TaskHeaderStrip
