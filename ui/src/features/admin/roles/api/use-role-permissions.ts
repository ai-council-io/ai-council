import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * Permission-matrix data for a single role (ADR-041 phase 6.3), read through the gateway admin surface
 * with the role's company for the server-side manager gate. Only the read lives here: the open build
 * changes no role (OC-D20); a build that does writes the cells and invalidates `rolePermissionsKey`.
 */

export interface PermissionView {
  resource_type: string
  scope_id: string
  feature: string
  action: string
  effect: number // 1 = allow, 0 = deny
}

interface PermissionListResponse {
  permissions: PermissionView[]
}

export interface PermissionKey {
  resource_type: string
  scope_id: string
  feature: string
  action: string
}

/** One grant as a role holds it: allow, deny, or no row at all. */
export type CellState = 1 | 0 | null

/** What `permissions` holds for one grant. */
export function grantState(permissions: readonly PermissionView[], key: PermissionKey): CellState {
  const hit = permissions.find(
    (p) =>
      p.resource_type === key.resource_type &&
      p.scope_id === key.scope_id &&
      p.feature === key.feature &&
      p.action === key.action,
  )
  if (!hit) return null
  return hit.effect === 1 ? 1 : 0
}

export function rolePermissionsKey(companyId: string, roleId: string) {
  return ['admin', 'role-permissions', companyId, roleId] as const
}

export function useRolePermissions(companyId: string, roleId: string) {
  return useQuery<PermissionListResponse>({
    queryKey: rolePermissionsKey(companyId, roleId),
    queryFn: async () => {
      const resp = await apiClient.get<PermissionListResponse>(
        `/admin/roles/${roleId}/permissions`,
        { params: { company_id: companyId } },
      )
      return resp.data
    },
    enabled: Boolean(companyId && roleId),
    staleTime: 10_000,
    // A 404 here is the gateway's existence check (`_verify_role_in_company`): this company
    // holds no such role. The app-wide policy (`retryWhileTheAnswerCanChange`) answers it at
    // once instead of retrying it for ~7 s, which is what this query had to override until
    // that policy learned to leave every definitive 4xx alone.
  })
}
