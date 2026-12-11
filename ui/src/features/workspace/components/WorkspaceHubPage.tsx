import { useMemo } from 'react'
import { Link as RouterLink } from 'react-router'
import { AlertTriangle, GitBranch, Hammer, Plus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/common/EmptyState'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { useTasks } from '../api/use-tasks'
import { useProjects } from '@/features/dashboard/api/use-projects'
import type { Task } from '@/types/api'
import { ACTIVE_STATUSES } from '../lib/status-sets'
import { projectLabel } from '../lib/task-display-label'
import { formatRelative } from '../lib/format-relative'
import { TaskStatusBadge } from './TaskStatusBadge'


// --------------------------------------------------------------------------- #
// Workspace hub — the `/workspace` landing (T5.1, ADR-025).                   #
//                                                                             #
// The user's tasks, split into those still in work and those closed. Below   #
// the lg breakpoint the sidebar list is hidden and this page IS the list, so  #
// it carries the "New task" action itself.                                     #
// --------------------------------------------------------------------------- #


function NewTaskButton() {
  return (
    <Button asChild>
      <RouterLink to="/workspace/new-task">
        <Plus className="mr-2 h-4 w-4" />
        New task
      </RouterLink>
    </Button>
  )
}


function TaskRow({ task, projectName }: { task: Task; projectName: string }) {
  const trimmedName = task.name?.trim()
  const displayName = trimmedName && trimmedName.length > 0 ? trimmedName : null
  return (
    <RouterLink
      to={`/workspace/tasks/${encodeURIComponent(task.id)}`}
      title={
        displayName
          ? `${displayName} — ${projectName} · ${task.branch} · ${task.id.slice(0, 8)}`
          : `${projectName} · ${task.branch} · ${task.id.slice(0, 8)}`
      }
      className="flex min-w-0 items-start gap-3 rounded-lg border bg-card p-3 transition-colors hover:bg-muted/50"
    >
      {/* Name first — the reader's own word for the task — with the technical
          coordinates beneath. A task without a name is called by its branch. */}
      <div data-testid="task-row-text" className="min-w-0 flex-1 space-y-1">
        <div className="truncate text-sm font-medium">
          {displayName ?? <code className="font-mono text-[13px]">{task.branch}</code>}
        </div>
        <div className="flex min-w-0 items-center gap-1 truncate text-xs text-muted-foreground">
          <span className="truncate">{projectName}</span>
          {displayName && (
            <>
              <span aria-hidden="true">·</span>
              <GitBranch aria-hidden="true" className="h-3 w-3 shrink-0" />
              <code className="truncate font-mono">{task.branch}</code>
            </>
          )}
        </div>
      </div>
      <div className="flex shrink-0 flex-col items-end gap-1">
        <TaskStatusBadge status={task.status} />
        <span className="text-xs text-muted-foreground tabular-nums">
          {formatRelative(task.updated_at || task.created_at)}
        </span>
      </div>
    </RouterLink>
  )
}


function TaskSection({
  id,
  title,
  tasks,
  projectName,
}: {
  id: string
  title: string
  tasks: Task[]
  projectName: (projectId: string) => string
}) {
  const headingId = `workspace-section-${id}`
  return (
    <section aria-labelledby={headingId} className="space-y-3">
      <h2 id={headingId} className="flex items-baseline gap-2 text-sm font-semibold">
        {title}
        <span data-testid="section-count" className="text-xs font-normal text-muted-foreground tabular-nums">
          {tasks.length}
        </span>
      </h2>
      <div className="space-y-2">
        {tasks.map((t) => (
          <TaskRow key={t.id} task={t} projectName={projectName(t.project_id)} />
        ))}
      </div>
    </section>
  )
}


export default function WorkspaceHubPage() {
  const { data, isLoading, isError } = useTasks()
  const projectsQuery = useProjects()

  const projectName = useMemo(() => {
    const map = new Map<string, string>()
    for (const p of projectsQuery.data?.projects ?? []) {
      map.set(p.id, p.name)
    }
    const pending = projectsQuery.isPending
    return (projectId: string) => projectLabel(projectId, map, pending)
  }, [projectsQuery.data, projectsQuery.isPending])

  const { activeTasks, closedTasks } = useMemo(() => {
    const tasks = data?.tasks ?? []
    // Newest-updated first — the task the reader was just touching on top.
    const sorted = [...tasks].sort(
      (a, b) => (b.updated_at || b.created_at) - (a.updated_at || a.created_at),
    )
    return {
      activeTasks: sorted.filter((t) => ACTIVE_STATUSES.has(t.status)),
      closedTasks: sorted.filter((t) => !ACTIVE_STATUSES.has(t.status)),
    }
  }, [data])

  return (
    <div className="max-w-5xl space-y-6 p-4 sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
            <Hammer className="h-5 w-5 shrink-0" />
            Workspace
          </h1>
          <p className="text-muted-foreground">
            Tasks an agent works on, each on a branch of a project on your developer VM.
          </p>
        </div>
        <NewTaskButton />
      </div>

      {isLoading ? (
        <div className="flex items-center gap-2 py-12 text-sm text-muted-foreground">
          <LoadingSpinner size={16} /> Loading tasks…
        </div>
      ) : isError ? (
        <div className="flex items-start gap-2 rounded-lg border border-destructive/50 bg-destructive/10 p-4 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-destructive" />
          <div>
            <p className="font-medium text-destructive">Could not load tasks</p>
            <p className="mt-1 text-muted-foreground">
              The task list did not answer. Check that the API gateway is reachable and reload the page.
            </p>
          </div>
        </div>
      ) : activeTasks.length + closedTasks.length === 0 ? (
        <div className="rounded-lg border border-dashed">
          <EmptyState
            compact
            icon={<Hammer className="h-10 w-10" />}
            title="No tasks yet"
            description="Start a task to have an agent work on a branch of one of your projects, on a developer VM you connected."
            action={<NewTaskButton />}
          />
        </div>
      ) : (
        <div className="space-y-8">
          {activeTasks.length > 0 && (
            <TaskSection id="active" title="Active" tasks={activeTasks} projectName={projectName} />
          )}
          {closedTasks.length > 0 && (
            <TaskSection id="closed" title="Closed" tasks={closedTasks} projectName={projectName} />
          )}
        </div>
      )}
    </div>
  )
}
