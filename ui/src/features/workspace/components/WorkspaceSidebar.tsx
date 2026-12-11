import { useMemo, useState } from 'react'
import { Link, NavLink } from 'react-router'
import { AlertTriangle, ChevronRight, FolderOpen, Loader2, Plus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { useTasks } from '../api/use-tasks'
import { useProjects } from '@/features/dashboard/api/use-projects'
import type { Task } from '@/types/api'
import { cn } from '@/lib/utils'
import { ACTIVE_STATUSES } from '../lib/status-sets'
import { STATUS_VISUAL, TONE_DOT } from '../lib/status-visual'
import { MrBadge } from './MrBadge'


// --------------------------------------------------------------------------- #
// WorkspaceSidebar — project → tasks tree beside every /workspace page, from  #
// the lg breakpoint up (below it the hub is the list). Every row is bounded   #
// by the list's width: the link is `min-w-0` so the name truncates, and the   #
// MR badges wrap on a line of their own. A row that is `flex-1` without       #
// `min-w-0` grows to its content — that is how a long name once pushed rows   #
// to 835 px in a 255 px list (2026-10-21, ui/e2e/workspace-lists.spec.ts).    #
// --------------------------------------------------------------------------- #


/** The MR badges of a task: one per repository MR (ADR-046), or the legacy single MR. */
function TaskMrBadges({ task }: { task: Task }) {
  const repoMrs = Object.entries(task.repo_state ?? {})
    .filter(([, entry]) => entry.mr_provider_id)
    .sort(([a], [b]) => a.localeCompare(b))
  const badges =
    repoMrs.length > 0
      ? repoMrs.map(([repoName, entry]) => (
          <MrBadge
            key={repoName}
            testId={`workspace-sidebar-mr-${task.id}-${repoName}`}
            label={`${repoName} !${entry.mr_provider_id}`}
            state={entry.mr_state ?? ''}
            targetBranch={entry.mr_target_branch}
            url={entry.mr_web_url}
          />
        ))
      : task.mr_provider_id
        ? [
            <MrBadge
              key="mr"
              testId={`workspace-sidebar-mr-${task.id}`}
              label={`MR !${task.mr_provider_id}`}
              state={task.mr_state}
              targetBranch={task.mr_target_branch}
              url={task.mr_web_url}
            />,
          ]
        : []
  if (badges.length === 0) return null
  return (
    <div
      data-testid={`workspace-sidebar-mrs-${task.id}`}
      className="flex min-w-0 flex-wrap gap-1 pb-1.5 pl-7 pr-2"
    >
      {badges}
    </div>
  )
}


function TaskRow({ task }: { task: Task }) {
  const visual = STATUS_VISUAL[task.status]
  const trimmedName = task.name?.trim()
  const displayName = trimmedName && trimmedName.length > 0 ? trimmedName : null
  // The tooltip always carries the full triplet so two tasks with the same
  // name on the same branch can still be told apart.
  const tooltip = displayName
    ? `${displayName} — ${task.branch} · ${task.id.slice(0, 8)}`
    : `${task.branch} · ${task.id.slice(0, 8)}`
  // The MR badges are anchors of their own, so they sit beside the row's
  // NavLink, never inside it — nested <a> is invalid HTML.
  return (
    <div data-branch={task.branch} className="min-w-0">
      <NavLink
        to={`/workspace/tasks/${encodeURIComponent(task.id)}`}
        title={tooltip}
        end
        className={cn(
          'flex min-w-0 items-center gap-2 rounded-md py-1.5 pl-7 pr-2 text-sm text-foreground/80 transition-colors',
          'hover:bg-muted/60 hover:text-foreground',
          'aria-[current=page]:bg-accent aria-[current=page]:font-medium aria-[current=page]:text-accent-foreground',
        )}
      >
        <span aria-hidden="true" className={cn('h-2 w-2 shrink-0 rounded-full', TONE_DOT[visual.tone])} />
        <span className="sr-only">{visual.label}: </span>
        {displayName ? (
          <span className="min-w-0 truncate">{displayName}</span>
        ) : (
          <code className="min-w-0 truncate font-mono text-xs">{task.branch}</code>
        )}
      </NavLink>
      <TaskMrBadges task={task} />
    </div>
  )
}


function ProjectGroup({
  project,
  tasks,
  activeCount,
  defaultExpanded,
}: {
  project: { id: string; name: string }
  tasks: Task[]
  activeCount: number
  defaultExpanded: boolean
}) {
  const [expanded, setExpanded] = useState(defaultExpanded)
  const hasTasks = tasks.length > 0

  return (
    <section data-testid={`workspace-sidebar-group-${project.id}`} className="min-w-0">
      <button
        type="button"
        data-testid={`workspace-sidebar-toggle-${project.id}`}
        onClick={() => setExpanded((e) => !e)}
        aria-expanded={expanded}
        className="flex w-full min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm transition-colors hover:bg-muted/60"
      >
        <ChevronRight
          aria-hidden="true"
          className={cn(
            'h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform',
            expanded && 'rotate-90',
            !hasTasks && 'opacity-40',
          )}
        />
        <span className="min-w-0 flex-1 truncate font-medium">{project.name}</span>
        <span
          data-testid={`workspace-sidebar-count-${project.id}`}
          title={`${activeCount} active ${activeCount === 1 ? 'task' : 'tasks'}`}
          className={cn(
            'shrink-0 text-xs tabular-nums',
            activeCount > 0 ? 'font-medium text-amber-700 dark:text-amber-400' : 'text-muted-foreground',
          )}
        >
          {activeCount}
        </span>
      </button>

      {expanded && hasTasks && (
        <div className="mt-0.5 space-y-0.5">
          {tasks.map((t) => (
            <TaskRow key={t.id} task={t} />
          ))}
        </div>
      )}
    </section>
  )
}


export function WorkspaceSidebar() {
  const projectsQuery = useProjects()
  const tasksQuery = useTasks()

  const isLoading = projectsQuery.isLoading || tasksQuery.isLoading
  const isError = projectsQuery.isError || tasksQuery.isError

  const { projectsWithTasks, globalActive } = useMemo(() => {
    const projects = projectsQuery.data?.projects ?? []
    const tasks = tasksQuery.data?.tasks ?? []

    const byProject = new Map<string, Task[]>()
    for (const t of tasks) {
      const bucket = byProject.get(t.project_id) ?? []
      bucket.push(t)
      byProject.set(t.project_id, bucket)
    }
    // Newest-updated first inside each group.
    for (const bucket of byProject.values()) {
      bucket.sort(
        (a, b) => (b.updated_at || b.created_at) - (a.updated_at || a.created_at),
      )
    }

    const rows = projects.map((p) => {
      const projectTasks = byProject.get(p.id) ?? []
      const activeCount = projectTasks.filter((t) => ACTIVE_STATUSES.has(t.status)).length
      return { project: p, tasks: projectTasks, activeCount }
    })

    const globalActive = tasks.filter((t) => ACTIVE_STATUSES.has(t.status)).length
    return { projectsWithTasks: rows, globalActive }
  }, [projectsQuery.data, tasksQuery.data])

  return (
    <aside className="flex h-full flex-col overflow-hidden border-r bg-background">
      <header className="flex items-center justify-between gap-2 border-b px-3 py-3">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold">Tasks</h2>
          <p className="text-xs text-muted-foreground tabular-nums">{globalActive} active</p>
        </div>
        <Button asChild variant="outline" size="icon" className="h-8 w-8 shrink-0">
          <Link to="/workspace/new-task" aria-label="New task" title="New task">
            <Plus className="h-4 w-4" />
          </Link>
        </Button>
      </header>

      {/* A plain scroller, not a ScrollArea: its rows must be bounded by its width. */}
      <nav aria-label="Workspace projects" className="flex-1 space-y-0.5 overflow-y-auto overflow-x-hidden p-2">
        {isLoading ? (
          <div className="flex items-center gap-2 px-2 py-3 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Loading…
          </div>
        ) : isError ? (
          <div className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/5 p-2 text-xs text-destructive">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            Could not load the task list.
          </div>
        ) : projectsWithTasks.length === 0 ? (
          <div className="space-y-2 px-2 py-6 text-center">
            <FolderOpen className="mx-auto h-5 w-5 text-muted-foreground" />
            <p className="text-sm text-muted-foreground">No projects yet</p>
            <Link to="/" className="text-xs text-primary hover:underline">
              Connect a project
            </Link>
          </div>
        ) : (
          projectsWithTasks.map(({ project, tasks, activeCount }) => (
            <ProjectGroup
              key={project.id}
              project={project}
              tasks={tasks}
              activeCount={activeCount}
              // Open only the projects with something in work — what the
              // reader is working on right now.
              defaultExpanded={activeCount > 0}
            />
          ))
        )}
      </nav>
    </aside>
  )
}
