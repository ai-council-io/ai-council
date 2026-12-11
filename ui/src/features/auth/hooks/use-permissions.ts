import { useCallback } from 'react'
import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import { useAuth } from '@/features/auth/hooks/use-auth'

/**
 * RBAC client model (ADR-041 phase 5.1). The caller's effective permissions in their
 * active company, loaded once and cached. `can()` mirrors the server's
 * deny-override lattice so the UI can gate the sidebar / buttons / settings
 * without a per-feature round-trip. The server still enforces every action —
 * this only decides what to *show*.
 */

const WILDCARD = '*'

export interface EffectivePermission {
  resource_type: string
  scope_id: string
  feature: string
  action: string
  allow: boolean
}

export interface MePermissions {
  user_id: string
  company_id: string
  is_platform_admin: boolean
  is_company_manager: boolean
  // False when the server refuses every check this caller could make: a removed
  // membership, a suspended company, an authz outage. It refuses the owner too,
  // and ownership is the one bypass the client applies itself (ADR-120).
  access_enabled: boolean
  permissions: EffectivePermission[]
}

/** Deny-override resolution over a flat grant list (mirrors authz_resolution). */
function resolve(
  perms: EffectivePermission[],
  resourceType: string,
  feature: string,
  action: string,
  scopeId: string,
): boolean {
  let sawAllow = false
  for (const p of perms) {
    if (p.resource_type !== resourceType || p.feature !== feature || p.action !== action) {
      continue
    }
    if (p.scope_id !== scopeId && p.scope_id !== WILDCARD) continue
    if (!p.allow) return false // any deny wins
    sawAllow = true
  }
  return sawAllow // else default-deny
}

export function usePermissions() {
  const { isAuthenticated } = useAuth()

  const query = useQuery<MePermissions>({
    queryKey: ['me', 'permissions'],
    queryFn: async () => {
      const resp = await apiClient.get<MePermissions>('/auth/me/permissions')
      return resp.data
    },
    enabled: isAuthenticated,
    staleTime: 30_000,
  })

  const data = query.data

  const can = useCallback(
    (resourceType: string, feature: string, action: string, scopeId = ''): boolean => {
      // Until the set is known, deny — the UI hides gated items rather than
      // flashing them and then revoking. Platform admin / company manager are
      // blanket-allowed (matches the server's bypass order).
      if (!data) return false
      if (data.is_platform_admin) return true
      if (!data.access_enabled) return false // frozen: no bypass, no grant
      if (data.is_company_manager) return true
      return resolve(data.permissions, resourceType, feature, action, scopeId)
    },
    [data],
  )

  return {
    ...query,
    // Server-resolved identity of the caller. The only client-side source of
    // the user's id — the login blob in localStorage carries name/email/role
    // but no id — so ownership comparisons (`project.owner_id === userId`)
    // must come from here. Empty until the query resolves.
    userId: data?.user_id ?? '',
    isPlatformAdmin: data?.is_platform_admin ?? false,
    isCompanyManager: data?.is_company_manager ?? false,
    // Unknown until the set loads — false, like every other answer here.
    accessEnabled: data?.access_enabled ?? false,
    permissions: data?.permissions ?? [],
    can,
  }
}
