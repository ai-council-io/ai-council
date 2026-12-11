import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * A company's roles (ADR-041 phase 6), read through the gateway admin surface (`/api/v1/admin/roles`),
 * which is gated on platform admin / Company Manager. Every call carries `company_id` so the server
 * scopes the read to that company. Only the read lives here: the open build has the built-in roles
 * and creates none (OC-D20); a build that does invalidates `rolesKey`.
 */

export interface RoleView {
  id: string
  company_id: string
  name: string
  description: string
  is_system: boolean
  // "" = global (company-wide) role; a value ties the role to that project
  // (its grants auto-scope to it) — ADR-041 phase 6.2.
  project_id: string
}

interface RoleListResponse {
  roles: RoleView[]
}

export function rolesKey(companyId: string) {
  return ['admin', 'roles', companyId] as const
}

export function useRoles(companyId: string) {
  return useQuery<RoleListResponse>({
    queryKey: rolesKey(companyId),
    queryFn: async () => {
      const resp = await apiClient.get<RoleListResponse>('/admin/roles', {
        params: { company_id: companyId },
      })
      return resp.data
    },
    enabled: Boolean(companyId),
    staleTime: 15_000,
  })
}
