import { useMemo } from 'react'
import { Link } from 'react-router'
import { ChevronRight, Hammer } from 'lucide-react'

import { useTasks } from '@/features/workspace/api/use-tasks'
import { ACTIVE_STATUSES } from '@/features/workspace/lib/status-sets'
import { TaskStatusBadge } from '@/features/workspace/components/TaskStatusBadge'

const MAX_ROWS = 3

/**
 * Work in flight on this project — the bridge from "what does the code look
 * like" to "who is changing it right now". Only non-terminal tasks; the
 * workspace owns the full ledger.
 */
export function ProjectActivityCard({ projectId }: { projectId: string }) {
  const { data } = useTasks({ project_id: projectId })

  const active = useMemo(
    () =>
      (data?.tasks ?? [])
        .filter((t) => ACTIVE_STATUSES.has(t.status))
        .sort((a, b) => b.updated_at - a.updated_at),
    [data?.tasks],
  )

  return (
    <div className="rounded-lg border bg-card p-4" data-testid="activity-card">
      <div className="mb-3 flex items-center justify-between gap-2">
        <p className="flex items-center gap-2 text-xs font-medium uppercase tracking-wider text-muted-foreground">
          <Hammer className="h-3.5 w-3.5" />
          Active work
        </p>
        <Link
          to="/workspace"
          className="flex items-center gap-0.5 text-xs text-primary hover:underline"
        >
          Workspace
          <ChevronRight className="h-3 w-3" />
        </Link>
      </div>

      {active.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No tasks running. Start one from the workspace to let an agent work on
          this project.
        </p>
      ) : (
        <ul className="space-y-2">
          {active.slice(0, MAX_ROWS).map((task) => (
            <li key={task.id}>
              <Link
                to={`/workspace/tasks/${task.id}`}
                className="group flex items-center gap-2"
              >
                <span
                  className="min-w-0 flex-1 truncate text-sm group-hover:text-foreground"
                  title={task.name ?? task.branch}
                >
                  {task.name ?? task.branch}
                </span>
                <TaskStatusBadge status={task.status} className="shrink-0" />
              </Link>
            </li>
          ))}
          {active.length > MAX_ROWS && (
            <li className="pt-1 text-xs text-muted-foreground">
              +{active.length - MAX_ROWS} more
            </li>
          )}
        </ul>
      )}
    </div>
  )
}
