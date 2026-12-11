import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/** One watched route, as THIS gateway process has observed it. */
export interface RouteFidelity {
  path: string
  /** How many field names the route's `response_model` declares. */
  declared_fields: number
  /**
   * Dict responses inspected here. The DENOMINATOR — read it before the
   * numerator. A route absent from the list has `observed` 0 conceptually: it was
   * never called, so nothing is known about it, which is not the same as clean.
   */
  observed: number
  /** Of those, how many carried a key the model discards. */
  dropped_responses: number
  /** Every key ever dropped here — the actionable part, a count alone is not. */
  dropped_keys: string[]
  /** Dropped on purpose (see `_DELIBERATE_DROPS`), so NOT counted as a loss. */
  deliberate_keys: string[]
}

export interface ResponseFidelityReport {
  /** Routes wrapped at startup. NOT the population that can report — see below. */
  routes_watched: number
  /**
   * Of those, how many return a dict and so CAN ever report a drop.
   *
   * The detector compares KEYS, which requires a dict; a handler returning a
   * pydantic model is wrapped and mute forever. Measured 2026-09-01: 67 of 127.
   * This is the honest denominator for coverage — quoting `routes_watched`
   * would count 60 routes that can never answer the question, which is the same
   * defect this panel exists to expose, one layer up.
   */
  routes_observable: number
  /** Of those, how many have been called at least once. */
  routes_observed: number
  routes_with_drops: number
  /**
   * Total responses inspected. Zero means the panel says NOTHING about fidelity.
   *
   * This is the field the section turns on, for the same reason `reachable` is on
   * the sibling response: with no denominator, "no route dropped a key" and
   * "nothing has been inspected" are the same zero, and only one of them is good
   * news.
   */
  responses_observed: number
  /** Always true, and stated: the registry is in-process and a restart resets it. */
  since_process_start: boolean
  routes: RouteFidelity[]
}

export function useResponseFidelity() {
  return useQuery({
    queryKey: ['admin', 'response-fidelity'],
    queryFn: async (): Promise<ResponseFidelityReport> => {
      const { data } = await apiClient.get<ResponseFidelityReport>(
        '/admin/response-fidelity',
      )
      return data
    },
    // Counts move with traffic rather than on a schedule, so this polls on the
    // same cadence as the watchdog above it — one refresh rhythm for one page.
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
