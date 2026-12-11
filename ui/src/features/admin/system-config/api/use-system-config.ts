import { useMutation, useQuery, useQueryClient, type QueryKey } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

// Generic wrappers over the admin `system-config` REST surface (T1.11.c.i —
// see knowledge entry "t1-11-c-i-system-config-admin-rest-surface-ui-contract
// -for-t1-11-c-ii" for the full HTTP→UI mapping). Deliberately provider-
// agnostic: forge deployment config and analysis-source connections both
// store their keys here, so this module must not import anything
// forge-specific.

export interface SystemConfigEntry {
  key: string
  updated_at: string | null
  updated_by: string | null
  // Present only for keys state-service classifies as non-secret (addresses
  // and public identifiers). null for every credential — those stay
  // write-only and are replaced blind.
  value: string | null
}

export interface ListSystemConfigResponse {
  entries: SystemConfigEntry[]
}

export interface DeleteResponse {
  deleted: boolean
}

const QUERY_KEY = ['admin', 'system-config'] as const

// `enabled` matters: every /admin/system-config route sits behind
// require_admin, so a non-admin rendering a page that merely CONTAINS an
// admin block must not fire this query — it would 403 on every visit.
export function useSystemConfigEntries(options: { enabled?: boolean } = {}) {
  const { enabled = true } = options
  return useQuery<ListSystemConfigResponse>({
    queryKey: QUERY_KEY,
    queryFn: async () => {
      const resp = await apiClient.get('/admin/system-config')
      return resp.data
    },
    enabled,
    // 30 seconds — admin UI doesn't need second-level freshness, and
    // longer caching means fewer admin-token round-trips while editing.
    staleTime: 30_000,
  })
}

// Other queries whose answer is DERIVED from these keys — a provider's "configured" status,
// say. A write refetches them too, or a screen showing both reads the new value beside the
// old verdict: Settings → Git Forges kept the GitHub install button "not configured" after the
// App was saved, until a reload (2026-09-28). The caller names them, so this module stays
// provider-agnostic.
export interface SystemConfigWriteOptions {
  alsoInvalidate?: readonly QueryKey[]
}

function invalidateAfterWrite(
  qc: ReturnType<typeof useQueryClient>,
  alsoInvalidate: readonly QueryKey[],
) {
  qc.invalidateQueries({ queryKey: QUERY_KEY })
  for (const queryKey of alsoInvalidate) qc.invalidateQueries({ queryKey })
}

export function useSetSystemConfig({ alsoInvalidate = [] }: SystemConfigWriteOptions = {}) {
  const qc = useQueryClient()
  return useMutation<SystemConfigEntry, Error, { key: string; value: string }>({
    mutationFn: async ({ key, value }) => {
      const resp = await apiClient.put(
        `/admin/system-config/${encodeURIComponent(key)}`,
        { value },
      )
      return resp.data
    },
    onSuccess: () => invalidateAfterWrite(qc, alsoInvalidate),
  })
}

export function useDeleteSystemConfig({ alsoInvalidate = [] }: SystemConfigWriteOptions = {}) {
  const qc = useQueryClient()
  return useMutation<DeleteResponse, Error, { key: string }>({
    mutationFn: async ({ key }) => {
      const resp = await apiClient.delete(
        `/admin/system-config/${encodeURIComponent(key)}`,
      )
      return resp.data
    },
    onSuccess: () => invalidateAfterWrite(qc, alsoInvalidate),
  })
}
