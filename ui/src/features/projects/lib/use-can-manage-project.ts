import { useCallback } from 'react'
import { useAuth } from '@/features/auth/hooks/use-auth'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import type { Project } from '@/types/api'

type ProjectRef = Pick<Project, 'id' | 'owner_id'>

/**
 * May the caller do `feature · action` on a project? The one client mirror of the
 * server's bypass order (`permission_cache.check`): platform admin, a frozen
 * member refused outright, the project owner, then `can()` — which covers the
 * company manager and the grant lattice.
 * Ownership is the part `can()` cannot know, so it is ORed in here and nowhere
 * else (ADR-120): a route guard, the sidebar and a button all ask this, and an
 * owner without a role is not hidden from their own project.
 *
 * Returns a function of the project so one hook answers a list (a picker of
 * projects) as well as a page. Call it `canOnProject` — the permission-key gate
 * reads literal asks by that name.
 *
 * A legacy row with no `owner_id` gets no owner bypass — the same safe default
 * the server applies. This decides what to SHOW; the server enforces every action.
 */
export function useCanOnProject(): (
  project: ProjectRef | undefined,
  feature: string,
  action: string,
) => boolean {
  const { isAdmin } = useAuth()
  const { userId, accessEnabled, can } = usePermissions()
  return useCallback(
    (project, feature, action) => {
      if (isAdmin) return true
      if (!project || !accessEnabled) return false
      if (project.owner_id && userId && project.owner_id === userId) return true
      // permission-key: the caller's own feature and action; each literal ask names them at its site
      return can('project_feature', feature, action, project.id)
    },
    [isAdmin, userId, accessEnabled, can],
  )
}

/**
 * May the caller change this project's configuration? (`settings · edit`)
 *
 * Client mirror of the gateway's `_load_project_config_gated`. Kept as its own
 * name because every settings section asks exactly this.
 */
export function useCanManageProject(project: ProjectRef | undefined): boolean {
  const canOnProject = useCanOnProject()
  return canOnProject(project, 'settings', 'edit')
}

/**
 * May the caller export a bundle that includes OTHER users' private drafts?
 *
 * The `knowledge:export_drafts` grant (AF-123). Managing a project is
 * deliberately NOT enough on its own: `settings:edit` says "may configure this
 * project", and handing over someone's unpublished notes is a different
 * question. A company can grant either without the other.
 */
export function useCanExportAllDrafts(project: ProjectRef | undefined): boolean {
  const canOnProject = useCanOnProject()
  return canOnProject(project, 'knowledge', 'export_drafts')
}
