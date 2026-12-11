/**
 * One hour of a VM's host readings, for the row's sparklines.
 *
 * Fetched per reporting VM rather than in bulk: there are a handful of VMs on a
 * Council and the alternative is a new list-shaped endpoint whose only consumer
 * is this table. Skipped entirely for a VM that has never reported (`enabled`),
 * so a fleet of pre-telemetry agents costs zero requests.
 *
 * Refetched on the SAMPLE cadence, not the heartbeat's: the server stores at most
 * one point a minute, so polling faster only re-reads the same series.
 */
import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/** Matches state-service's VM_SAMPLE_MIN_INTERVAL_S — a faster poll cannot see
 *  anything new, because nothing new is written. */
const SAMPLE_INTERVAL_MS = 60_000

export interface VmResourceSample {
  sampled_at: number
  cpu_pct: number
  mem_used_bytes: number
  mem_total_bytes: number
  disk_used_bytes: number
  disk_total_bytes: number
}

interface VmResourceHistoryResponse {
  samples: VmResourceSample[]
}

export function useVmResourceHistory(vmId: string, enabled: boolean) {
  return useQuery<VmResourceSample[]>({
    queryKey: ['vm-resource-history', vmId],
    queryFn: async () => {
      // Path is relative to apiClient's `/api/v1` baseURL — spelling it in
      // full resolves to /api/v1/api/v1/... and 404s silently into an empty
      // series, which looks exactly like a VM with no history.
      const resp = await apiClient.get<VmResourceHistoryResponse>(
        `/vms/${vmId}/resources/history`
      )
      return resp.data.samples ?? []
    },
    enabled,
    refetchInterval: SAMPLE_INTERVAL_MS,
    // No `refetchIntervalInBackground`: this is a panel, and the pause a
    // hidden tab imposes is CORRECT here — nobody is waiting on an outcome.
    // What bounds the staleness on RETURN is this interval, not a focus
    // refetch: nothing here sets `refetchOnWindowFocus`, so it keeps the
    // library default of true — and that only fires on STALE data, which
    // `defaultQueryOptions`' five-minute `staleTime` prevents. Stated rather
    // than left to the default, because the default is also what a site that
    // DOES need the flag looks like.
    // An empty series is a real answer (a VM whose agent just updated has no
    // history yet), so it must not look like a loading state forever.
    staleTime: SAMPLE_INTERVAL_MS / 2,
  })
}
