import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { RunKindCount, UnattributedCallCount } from '../lib/run-kinds'

export interface ToolUsageRow {
  tool_name: string
  call_count: number
  last_called_at: string
  measured_count: number
  empty_count: number
  degraded_count: number
  // A call that failed, whichever way: refused in text, or raised (`success = false`).
  error_count: number
  // The raises among `error_count` — the tool could not even answer. Counted nowhere until
  // 2026-10-21, when list_knowledge had 318 of them and showed no error at all.
  raised_count: number
  no_results_count: number
  // The denominator `no_results_count` is read against — calls whose fingerprint carries an
  // entry count at all. NOT `measured_count`: a tool whose extractor reports no count can
  // never contribute to the numerator, so dividing by every measured call printed a
  // confident `0/N` for exactly the tools nothing was known about (AF-77).
  results_measurable_count: number
  // Retrieval quality (AM-4.1). Only the tools that ASK a question carry these; a fetch
  // by identifier cannot fail to find, so it reports zeros and is filtered out below.
  searches_eligible: number
  searches_empty: number
  searches_unmeasurable: number
  followed_up: number
}

export interface FollowupPairRow {
  first_tool: string
  second_tool: string
  followups: number
  disjoint_true: number
  disjoint_false: number
  disjoint_unknown: number
}

export interface ToolUsageResponse {
  tools: ToolUsageRow[]
  window_days: number
  followup_pairs: FollowupPairRow[]
  followups_included: boolean
  /** Why `followups_included` is false: `project` or `run_kind`; empty when included. */
  followups_withheld_because?: string
  /** Days of the follow-up aggregate whose raw events are gone, so their numbers can
   *  no longer be recomputed (AF-192). */
  search_quality_frozen_days?: number
  unattributed_calls: number
  total_calls: number
  dropped_events: number
  /** Hook events in the window by which clock stamped them (AF-194). Three counts and
   *  never a ratio: `unstamped` rows predate the columns and were never asked. */
  hook_events_client_clock?: number
  hook_events_receipt_clock?: number
  hook_events_unstamped_clock?: number
  /** Who sent the `hook_events_receipt_clock` events: the busiest few sessions, and how many
   *  sessions in all. An id tells an old hook install from a script posting events itself. */
  receipt_clock_sessions?: { session_id: string; events: number }[]
  receipt_clock_session_count?: number
  /** Calls per kind of run, NOT narrowed by `run_kinds` — the filter's own counts. */
  run_kind_counts?: RunKindCount[]
  /** `unattributed_calls` by (session source, run kind), within the selection. */
  unattributed_by_cause?: UnattributedCallCount[]
}

/**
 * The one read behind Tool Stats' adoption and answer-quality panels, keyed by the kinds of run
 * asked for. Both panels and the run filter call it with the same kinds, so the page makes one
 * request per selection; the previous answer stays on screen while the next one loads, so the
 * filter's counts do not blink out under the cursor.
 *
 * Repeated `run_kinds=` parameters, not axios's `run_kinds[]=` form: the gateway reads the
 * parameter by its plain name and refuses a name it does not declare.
 */
export function useToolUsage(runKinds: readonly string[]) {
  return useQuery({
    queryKey: ['tool-usage', [...runKinds]],
    refetchInterval: 60_000,
    // No `refetchIntervalInBackground`: these are panels, and the pause a hidden tab imposes
    // is CORRECT here — nobody is waiting on an outcome. What bounds the staleness on RETURN
    // is this interval, not a focus refetch: `defaultQueryOptions`' five-minute `staleTime`
    // keeps the library's focus refetch from firing.
    placeholderData: keepPreviousData,
    queryFn: async () => {
      const params = new URLSearchParams()
      for (const kind of runKinds) params.append('run_kinds', kind)
      const query = params.toString()
      const resp = await apiClient.get<ToolUsageResponse>(
        query ? `/telemetry/tool-usage?${query}` : '/telemetry/tool-usage',
      )
      return resp.data
    },
  })
}
