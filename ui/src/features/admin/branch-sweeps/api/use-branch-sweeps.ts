import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/** One recorded pass of the branch sweep over one project. */
export interface BranchSweepRun {
  id: string
  project_id: string
  project_name: string
  /** `sweep` for the schedule, `analysis` for the step an analysis asks for, else a user id. */
  trigger: string
  repos_synced: number
  branches_upserted: number
  edges_written: number
  marked_deleted: number
  /** Rebuilds the pass ORDERED, and how many finished. The gap is what did not happen. */
  overlays_ordered: number
  overlays_rebuilt: number
  overlays_deferred: number
  overlays_dormant: number
  /** Stale, but merged or never pushed: deliberately not queued. */
  overlays_inactive: number
  /** Branches the inference budget did not reach. Their repository is deliberately not
   *  written that pass: a map missing parents would overwrite real ones with nothing. */
  branches_pending: number
  /** Every repository inferred and written. False is PROGRESS, never a failure — the next
   *  pass starts from what this one cached and reaches further. */
  converged: boolean
  /** The project holds no repositories. A fact about the project, never a failure. */
  nothing_to_sweep: boolean
  /** ADR-167 / ADR-168: what the pass repaired and left for later. `null` = not measured —
   *  every pass before migration 067, and a pass that died before the step. Never 0 for that. */
  anchors_readmitted: number | null
  anchors_undecided: number | null
  deletions_deferred: number | null
  content_merges_unchecked: number | null
  refused: string[]
  errors: string[]
  started_at: string | null
  /** Null while a pass is still running — never a 1970 timestamp. */
  finished_at: string | null
}

export interface BranchSweepsResponse {
  items: BranchSweepRun[]
  /** Rows matching the whole filter. */
  total: number
  /**
   * Rows matching the scope with the "failing only" filter LIFTED.
   *
   * The number that makes an empty page readable: no failing passes out of 3552 and no
   * passes at all are the same empty list without it.
   */
  examined: number
  /** True when the caller has no active company, so nothing was queried at all. */
  unscoped: boolean
}

export interface BranchSweepsQuery {
  onlyFailed: boolean
  limit: number
  offset: number
}

export function useBranchSweeps(query: BranchSweepsQuery) {
  return useQuery({
    queryKey: ['admin', 'branch-sweeps', query],
    queryFn: async (): Promise<BranchSweepsResponse> => {
      const { data } = await apiClient.get<BranchSweepsResponse>(
        '/admin/branch-sweeps',
        {
          params: {
            only_failed: query.onlyFailed,
            limit: query.limit,
            offset: query.offset,
          },
        },
      )
      return data
    },
    // The schedule fires hourly, so nothing here moves between blinks. A poll would cost a
    // request per operator per interval for a screen that changes once an hour.
    staleTime: 60_000,
  })
}
