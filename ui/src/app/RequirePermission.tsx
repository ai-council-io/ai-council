import type { ReactNode } from 'react'
import { Navigate, useParams } from 'react-router'
import { useAuth } from '@/features/auth/hooks/use-auth'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useProject } from '@/features/projects/api/use-project'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'

/**
 * Route guard backed by the RBAC permission set (ADR-041 phase 5.1, replaces
 * `RequireRole`). Two modes:
 *  - `requireAdmin` — platform-global admin pages (branch sweeps, system health…).
 *  - feature gate — `resourceType` + `feature` + `action` (+ optional `scopeId`).
 *    A company manager passes it through `can()`'s own bypass, so there is no
 *    separate manager mode: the Access pages ask `User Management · View`.
 *
 * Unauthenticated → bounce to the login gate (`/`). While the permission set is
 * still loading we render nothing (a blank beat) rather than flashing a page the
 * caller may not be allowed to see. Denied → redirect to `/`. The server still
 * enforces every request; this only avoids showing forbidden routes.
 */
interface RequirePermissionProps {
  children: ReactNode
  requireAdmin?: boolean
  resourceType?: string
  feature?: string
  action?: string
  scopeId?: string
}

export function RequirePermission({
  children,
  requireAdmin = false,
  resourceType,
  feature,
  action,
  scopeId = '',
}: Readonly<RequirePermissionProps>) {
  const { isAuthenticated } = useAuth()
  const { can, isPlatformAdmin, isLoading } = usePermissions()

  if (!isAuthenticated) {
    return <Navigate to="/" replace />
  }

  // Permission set not resolved yet — hold rather than flash/redirect.
  if (isLoading) {
    return null
  }

  let allowed: boolean
  if (requireAdmin) {
    allowed = isPlatformAdmin
  } else {
    allowed =
      Boolean(resourceType && feature && action) &&
      // permission-key: this guard's own props; each <RequirePermission> in the route table is read instead
      can(resourceType!, feature!, action!, scopeId)
  }

  return allowed ? <>{children}</> : <Navigate to="/" replace />
}

/**
 * Same guard for a route whose scope is the `:id` in the URL. A plain
 * `RequirePermission` takes a static `scopeId`, which a route table cannot
 * supply — the project id only exists at render time.
 *
 * Asks `useCanOnProject`, so the project's owner passes without a role, as on
 * the server (ADR-120). A grant needs no project payload and renders at once;
 * only a refusal waits for the project, to learn whether the caller owns it.
 * If the project cannot be read, the grants alone decide.
 *
 * Denied → back to the project page rather than the app root: the caller can
 * see the project (they got here), they just cannot open this feature.
 */
export function RequireProjectFeature({
  children,
  feature,
  action = 'view',
}: Readonly<{
  children: ReactNode
  feature: string
  action?: string
}>) {
  const { id } = useParams<{ id: string }>()
  const { isAuthenticated } = useAuth()
  const { isLoading } = usePermissions()
  const { data: project, isLoading: projectLoading } = useProject(id)
  const canOnProject = useCanOnProject()

  if (!isAuthenticated) return <Navigate to="/" replace />
  if (isLoading) return null
  if (!id) return <Navigate to="/" replace />

  // Not `project ?? …` alone: until the payload arrives the grants still answer,
  // with no owner to bypass.
  // permission-key: this guard's own props; each <RequireProjectFeature> in the route table is read instead
  if (canOnProject(project ?? { id, owner_id: null }, feature, action)) return <>{children}</>
  if (projectLoading) return null
  return <Navigate to={`/projects/${id}`} replace />
}
