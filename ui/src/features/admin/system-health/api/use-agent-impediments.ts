import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * One thing an agent could not do — OBSERVED by the runner, or SAID by the agent.
 *
 * Two producers, one shape, and `reported_by` is the discriminator:
 *
 * - **observation** — `reported_by` empty, `refused_tools` non-empty. The runner saw
 *   a tool asked for and denied. Nobody wrote a sentence, so nothing here says why
 *   the agent wanted it or what it did instead; neither is observable from outside.
 * - **report** — `reported_by` non-empty. The agent said what it could not do, what
 *   it built instead, and what would have unblocked it. Unverified free text a model
 *   typed, which is exactly why it is worth reading and why the screen must label it
 *   as a claim rather than a measurement.
 *
 * They travel together because an operator asking "what could the agents not do?" has
 * one question. They must never RENDER alike.
 */
export interface AgentImpediment {
  /** `ticket_distill` | `document_ingest`, or the reporter's own job name. */
  job: string
  source_id: string
  /** The ticket subject or document name the run was working on. */
  subject: string
  /** Tool names the agent asked for and was denied, first seen first. */
  refused_tools: string[]
  /** Unix seconds; 0 when the row carries no time. */
  started_at_seconds: number
  /** Who says so. EMPTY means nobody did — the row is a runner observation. */
  reported_by: string
  /** The agent's own words for what it could not do. */
  could_not: string
  /** What it did instead — the half no observation can ever carry. */
  worked_around: string
  /** What would have let it do the thing properly. */
  would_unblock: string
  /**
   * The stored report's id, EMPTY on a runner observation.
   *
   * What a dismissal addresses — and its emptiness is also the answer to "can this
   * row be taken off the page?". An observation is recomputed from an ingest journal
   * on every read, so removing one would look like a dismissal that did not take.
   */
  report_id: string
}

export interface AgentImpedimentsReport {
  impediments: AgentImpediment[]
  /**
   * Runs inspected across both ingest journals.
   *
   * The field this section turns on. An empty `impediments` list is health ONLY
   * when this is non-zero: with no runs at all the same empty list means nobody
   * has asked for anything, which is not the same sentence. Rendering the two
   * identically is the page reporting health it never measured.
   *
   * It is the denominator for OBSERVATIONS only, and never for reports. A refusal is
   * measured against the runs that were inspected. A report has no denominator and
   * cannot be given one: nobody knows how many agents hit a wall and said nothing, so
   * "0 reports" is silence, not health, and the screen has to say which of the two
   * each counter is.
   */
  runs_examined: number
  /**
   * Unix seconds of the OLDEST run in that examined population; 0 when none carried
   * a time.
   *
   * The horizon `runs_examined` covers. A count with no horizon reads as a claim
   * about the whole life of the install — and the runs that predate the measurement
   * are exactly the ones nobody looked at, which is the ambiguity the NULLABLE column
   * removed one cell at a time. This is the same removal at the level of the
   * population: a fact about the LISTING, so no row can carry it and nothing here can
   * derive it from `impediments`.
   */
  examined_since_seconds: number
}

export function useAgentImpediments() {
  return useQuery({
    queryKey: ['admin', 'agent-impediments'],
    queryFn: async (): Promise<AgentImpedimentsReport> => {
      const { data } = await apiClient.get<AgentImpedimentsReport>(
        '/admin/agent-impediments',
      )
      return data
    },
    // The host sweeps run on a schedule measured in minutes, so a tighter poll
    // cannot show anything newer. Matches the neighbouring sections' cadence.
    refetchInterval: 60_000,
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

/**
 * Take a handled report off the page.
 *
 * Invalidates the listing on settle rather than on success: `dismissed: false` means
 * the row was already gone, which is exactly as good a reason to refetch. The screen
 * never removes a row on its own — what the server did is what the next read shows,
 * so a failed dismissal leaves the report visible instead of hiding work nobody did.
 */
export function useDismissImpediment() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (reportId: string): Promise<{ dismissed: boolean }> => {
      const { data } = await apiClient.delete<{ dismissed: boolean }>(
        `/admin/agent-impediments/reports/${reportId}`,
      )
      return data
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ['admin', 'agent-impediments'] })
    },
  })
}
