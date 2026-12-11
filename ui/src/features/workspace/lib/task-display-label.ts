import type { Task } from '@/types/api'


// --------------------------------------------------------------------------- #
// Helpers for rendering a task's identifier across list surfaces (TileBar,    #
// WorkspaceSidebar rows, WorkspaceHubPage manifest). Centralised so the      #
// fallback rule — name → project · branch → just branch — stays consistent.  #
// --------------------------------------------------------------------------- #


/**
 * Trimmed task name or `null` when the task is unnamed (NULL on the wire,
 * or a whitespace-only string we treat as equivalent).
 */
export function taskNameOrNull(task: Pick<Task, 'name'>): string | null {
  const trimmed = task.name?.trim()
  return trimmed && trimmed.length > 0 ? trimmed : null
}


/**
 * Primary one-line label for list rows / tabs. When the user has named the
 * task, that's what we show; otherwise we fall back to ``project · branch``
 * (or just ``branch`` when project is unknown — defensive path).
 */
export function taskDisplayLabel(
  task: Pick<Task, 'name' | 'branch'>,
  projectName?: string,
): string {
  const name = taskNameOrNull(task)
  if (name) return name
  if (projectName) return `${projectName} · ${task.branch}`
  return task.branch
}


/**
 * Tooltip / aria-label form — always carries enough to disambiguate two
 * tasks with the same name on the same branch: includes the short id.
 */
export function taskTooltipLabel(
  task: Pick<Task, 'id' | 'name' | 'branch'>,
  projectName?: string,
): string {
  const name = taskNameOrNull(task)
  const shortId = task.id.slice(0, 8)
  const projectBranch = projectName
    ? `${projectName} · ${task.branch}`
    : task.branch
  return name
    ? `${name} — ${projectBranch} · ${shortId}`
    : `${projectBranch} · ${shortId}`
}


/**
 * The name of the project a task belongs to, for a surface that shows it
 * where a NAME belongs.
 *
 * An id that did not resolve is not a name and must never be printed as one.
 * `GET /projects` is scoped to the active company (ADR-041/ADR-065), so a miss
 * means the task's project is not in this company — which is the tenancy leak
 * the task listing was scoped to close. Printing the raw UUID is how that leak
 * read as nothing worse than odd-looking names on the Workspace hub.
 *
 * `pending` tells the two cases apart: while the project list is still loading
 * there is nothing to resolve against yet, and that is not a finding.
 */
export function projectNameOrReason(
  name: string | undefined,
  pending = false,
): string {
  if (name) return name
  return pending ? 'loading project…' : 'project outside this company'
}


/** `projectNameOrReason` for a caller that holds the id and a lookup map. */
export function projectLabel(
  projectId: string,
  nameById: ReadonlyMap<string, string>,
  pending = false,
): string {
  return projectNameOrReason(nameById.get(projectId), pending)
}
