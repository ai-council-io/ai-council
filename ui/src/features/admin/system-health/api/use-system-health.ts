import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/** One alert as the rule that raised it describes it. */
export interface SystemAlert {
  name: string
  /** `critical` | `warning`, from the rule's own labels. */
  severity: string
  /** `firing` | `pending`. */
  state: string
  /** The scrape job the alert is about. */
  target: string
  summary: string
  /** What to do about it — the rule's words, not ours. */
  description: string
  active_since: string
  labels: Record<string, string>
}

export interface SystemHealthResponse {
  /**
   * False means Prometheus did not answer, so `alerts` says NOTHING.
   *
   * The field this screen turns on. An empty alert list is health only when this
   * is true; rendering the two the same way is the page reporting health it never
   * measured — the defect the alert rules exist to end, arriving at the last hop.
   */
  reachable: boolean
  /** Why it did not answer. Empty when reachable. */
  unreachable_reason: string
  alerts: SystemAlert[]
  /** Scrape targets answering. NOT the number of services in the stack. */
  targets_up: number
  targets_down: number
}

export function useSystemHealth() {
  return useQuery({
    queryKey: ['admin', 'system-health'],
    queryFn: async (): Promise<SystemHealthResponse> => {
      const { data } = await apiClient.get<SystemHealthResponse>('/admin/system-health')
      return data
    },
    // The rules evaluate every minute, so a shorter poll cannot show anything newer.
    // Kept polling rather than fetch-on-open because this is the one screen whose
    // value is that it changes while somebody is looking at it.
    staleTime: 30_000,
    refetchInterval: 30_000,
    // No `refetchIntervalInBackground`: this is a panel, and the pause a
    // hidden tab imposes is CORRECT here — nobody is waiting on an outcome.
    // What bounds the staleness on RETURN is this interval, not a focus
    // refetch: nothing here sets `refetchOnWindowFocus`, so it keeps the
    // library default of true — and that only fires on STALE data, which
    // `defaultQueryOptions`' five-minute `staleTime` prevents. Stated rather
    // than left to the default, because the default is also what a site that
    // DOES need the flag looks like.
  })
}
