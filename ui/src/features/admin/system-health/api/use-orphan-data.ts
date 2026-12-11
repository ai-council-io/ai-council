import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * - `purgeable`: nobody wrote anything there and nothing has been written for the quiet window;
 * - `too_recent`: written inside the quiet window — possibly work still going on;
 * - `has_authored`: holds knowledge, conventions or review notes — never purged by the product;
 * - `unconfirmed`: state-service did not confirm the project is gone.
 */
export type OrphanVerdict = 'purgeable' | 'too_recent' | 'has_authored' | 'unconfirmed'

/** Graph data under a project id that no longer exists, as the sweep judged it (ADR-180). */
export interface OrphanScope {
  project_id: string
  nodes: number
  overlay_nodes: number
  analysis_nodes: number
  authored_nodes: number
  /** ISO-8601 to the second; null when no node carries a write time — an unknown age. */
  last_write: string | null
  nodes_by_kind: Record<string, number>
  verdict: OrphanVerdict
  /** The sweep's own sentence for the verdict. */
  reason: string
}

/** The orphan sweep's last look. The sweep deletes nothing; a purge is a person's click. */
export interface OrphanDataReport {
  /** False: the sweep has never looked — not the same as a look that found nothing. */
  swept: boolean
  swept_at: string | null
  interval_seconds: number
  /** Why the last look stopped early; null when it finished. */
  failure: string | null
  scopes_seen: number
  live_projects: number
  orphans: OrphanScope[]
}

export interface OrphanPurgeAccepted {
  workflow_id: string
  started: boolean
}

/**
 * The report is a snapshot the sweep writes every few hours, so it is read at the page's own
 * pace; a purge ends with a fresh look, and `fast` polls for it while one runs.
 */
export function useOrphanData({ fast = false }: { fast?: boolean } = {}) {
  return useQuery({
    queryKey: ['orphan-data'],
    queryFn: async () => {
      const { data } = await apiClient.get<OrphanDataReport>('/admin/orphan-data')
      return data
    },
    refetchInterval: fast ? 10_000 : 60_000,
    // No `refetchIntervalInBackground`: this is a panel, and even a purge somebody asked for shows
    // no clock — the row says "Purging…" until the report stops listing it — so the pause a hidden
    // tab imposes shows nothing false. What bounds the staleness on RETURN is this interval, not a
    // focus refetch, which `defaultQueryOptions`' five-minute `staleTime` keeps from firing.
  })
}

/**
 * Purge one scope. The orchestrator checks everything again at the click — the project is gone,
 * nothing anyone wrote is there, nothing was written inside the quiet window — and refuses with
 * the reason when any of it stopped holding.
 */
export function usePurgeOrphan() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (projectId: string) => {
      const { data } = await apiClient.post<OrphanPurgeAccepted>(
        `/admin/orphan-data/${projectId}/purge`,
      )
      return data
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['orphan-data'] })
    },
  })
}
