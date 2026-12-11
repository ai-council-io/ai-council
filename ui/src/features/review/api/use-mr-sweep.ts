import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/** One repository as the MR sweep's last look left it (`MrSweepRepositorySchema`). */
export interface MrSweepRepository {
  repo_id: string
  /** `read`, `unreadable` or `no_forge` — or a newer name this page does not know yet. */
  state: string
  cause: string
  /** Null unless the forge was read: "could not ask" has no count, and 0 would say "none open". */
  open_merge_requests: number | null
  /** The forge listed as many as the sweep asks for, so there may be more open. */
  capped: boolean
  observed_at: string | null
}

/** One open merge request and what the last look did about it (`MrSweepMergeRequestSchema`). */
export interface MrSweepMergeRequest {
  repo_id: string
  provider_mr_id: string
  number: number
  title: string
  source_branch: string
  head_sha: string
  web_url: string
  opened_at: string | null
  /** A `MrSweepOutcome` name — see `MR_OUTCOMES_BY_ATTENTION`. */
  outcome: string
  cause: string
  observed_at: string | null
  /** The last review EVER dispatched for it (its watermark) — kept when a later look refused. */
  reviewed_head_sha: string
  review_run_id: string
  review_dispatched_at: string | null
}

/** `GET /projects/{id}/mr-watch/sweep` (`MrSweepResponse`, ADR-147). */
export interface MrSweep {
  /** False: the sweep never looked — not a look that found nothing open. */
  swept: boolean
  swept_at: string | null
  /** How often the sweep looks, in its own words; null when it did not say. */
  interval_seconds: number | null
  /** Why the last look stopped before it saw everything; empty when it finished. */
  failure: string
  repositories: MrSweepRepository[]
  merge_requests: MrSweepMergeRequest[]
}

/**
 * The MR sweep's last look at this project, read only while watching is on.
 *
 * What it does NOT do: make the sweep look. It reads what the last scheduled look left
 * behind; the page says when that was and how often looks happen, so a sweep that
 * stopped reads as stopped rather than as a quiet project.
 */
export function useMrSweep(projectId: string, watching: boolean) {
  return useQuery<MrSweep>({
    queryKey: ['mr-sweep', projectId],
    queryFn: async () => {
      const { data } = await apiClient.get<MrSweep>(
        `/projects/${encodeURIComponent(projectId)}/mr-watch/sweep`,
      )
      return data
    },
    enabled: watching && projectId !== '',
    // The sweep looks every few minutes; a minute is fresh enough to follow it.
    // `refetchIntervalInBackground` is left false on purpose: nobody waits on a scheduled
    // look with a clock running, and the panel prints when the look happened. A hidden tab
    // pauses the poll; back on the tab, the next tick — within a minute — reads what the
    // sweep did meanwhile (the five-minute `staleTime` keeps the focus refetch quiet).
    refetchInterval: 60_000,
  })
}
