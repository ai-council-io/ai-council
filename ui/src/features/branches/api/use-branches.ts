import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { apiClient } from '@/lib/api-client'
import { LostTrackOfPass, PASS_FOLLOW_MS, PassFailed } from '../lib/pass-follow'

/** One branch as the graph knows it (ADR-061 B1.6.a). */
export interface BranchItem {
  /** `repositories.id` — branches of two repositories can share a name. */
  repo_id: string
  name: string
  tip_sha: string
  /** `active` | `merged` | `deleted`. `merged` beats `deleted`. */
  status: string
  /** Empty for a root — the default branch, or a branch with no shared history. */
  parent: string
  /**
   * False means the parent is a recorded FACT: a workspace task was told which
   * branch to cut from. True means git was asked to guess, which is all it can
   * ever do — there is no field in git that records a branch's origin.
   */
  parent_inferred: boolean
  /** The repository's default branch — a git fact. */
  is_default: boolean
  /**
   * The branch the BASE GRAPH describes: whatever was checked out when analysis
   * ran. Usually the default, and always so for a Council-side clone. For a
   * `local` project it need not be — the repository is a symlink to the user's
   * own working tree. When the two differ, everything else on this screen is
   * measured from a branch nobody on this screen chose (ADR-061 B4.5).
   */
  is_base: boolean
  /** When the tip commit was made (ISO-8601, UTC). Empty = git did not say. */
  tip_committed_at: string
  /** How far behind this branch's graph overlay is, on both of its axes. */
  overlay: BranchOverlay
  /**
   * The merge request whose head this line carries, or 0 for a branch of the repository
   * (ADR-181). A merge request opened from a fork has its head in another repository; Council
   * keeps it under the forge's own ref and reviews it as the line `pull/<n>` /
   * `merge-requests/<n>` — a line of the graph that nobody pushed as a branch.
   */
  merge_request: number
  /**
   * The default branch holds this branch's tip, and Council never saw the branch carry a commit the
   * default lacked: a fast-forward made before any branch pass saw the work cannot be told from a
   * branch with no work of its own yet (ADR-061 amendment 2026-10-28). Its knowledge stays on it.
   */
  merge_unproven: boolean
}

/**
 * An overlay is a branch's difference from its base, so it is a difference
 * between TWO commits — and it goes stale when either of them moves. Until
 * AF-66 only the branch was compared, so a branch that never moved kept an
 * overlay measured against a base from weeks ago and looked perfectly current.
 */
export interface BranchOverlay {
  /** The branch commit the overlay was computed from. Empty = never computed. */
  computed_from: string
  tip: string
  /** The base commit it was measured against, and where that base stands now. */
  base_computed_from: string
  base_tip: string
  base_branch: string
  computed_at: string
  is_base: string
  /** '' | 'never_computed' | 'branch_moved' | 'base_moved' | 'both_moved' */
  reason: string
  /** 'true' | 'false' — strings, because graph node properties are strings. */
  stale: string
}

export interface BranchListResponse {
  branches: BranchItem[]
}

/** What one manual re-read did. Counters, plus everything that went wrong. */
export interface BranchSyncResult {
  repos_synced: number
  branches_upserted: number
  edges_written: number
  marked_deleted: number
  /**
   * Repositories whose report the graph refused — an empty report against a
   * non-empty graph. Never folded into a count: an unreadable clone looks
   * exactly like a repository with no branches.
   */
  refused: string[]
  errors: string[]
  /** The sweep outlived its budget. Not a failure; the counters are not final. */
  still_running: boolean
  /**
   * The run this answer is about — started, joined or followed. Sent back as `follow_run_id`,
   * so a press keeps asking about the pass it started (ADR-168).
   */
  run_id: string
  /**
   * The pass FAILED, and `failure` is the sentence its journal row carries. Counted nothing:
   * every counter here is zero because nothing reached it, which is why the hook rejects with
   * `PassFailed` rather than returning this as a result.
   */
  failed: boolean
  failure: string
  /**
   * Overlays this refresh ORDERED rebuilt and how many it finished, plus the two things it
   * deliberately did not take:
   * `deferred` waited on the per-sweep budget and the next sweep takes them,
   * `dormant` belong to branches nobody has committed to inside the activity
   * window and nobody asked about. Shown rather than dropped — "5 refreshed"
   * beside 84 unmentioned reads as "5 branches lag".
   */
  overlays_ordered: number
  /**
   * Of those, how many rebuilds actually finished (audit AF-256). `ordered` used to be
   * called `recomputed` and carried the size of the stale set, so the screen said "N
   * branches rebuilt" about branches it had only decided to rebuild. A failure is in
   * `errors` and is not subtracted from `ordered` — a broken pass must not read as a small
   * one — so the GAP between the two is the only place it shows.
   */
  overlays_rebuilt: number
  overlays_deferred: number
  overlays_dormant: number
  /**
   * Stale overlays of branches that are no longer a line of work — merged, or never seen in a
   * clone — which the sweep deliberately did not queue. Counted so a queue that left them out
   * does not read as one that had nothing to leave out.
   */
  overlays_inactive: number
  /**
   * The pass had nothing to sweep — the project holds no repositories (audit AF-255).
   * NOT an error, and NOT the same as a sweep that found everything current: nothing was
   * read at all. Without it the screen said "nothing needed rebuilding" about a project
   * no sweep has ever touched.
   */
  nothing_to_sweep: boolean
  /** ADR-167 / ADR-168 — what the pass repaired and left for later (`repairLines` in
   *  sync-summary.ts). `null` or absent = the pass did not measure it; never read it as 0. */
  anchors_readmitted?: number | null
  anchors_undecided?: number | null
  deletions_deferred?: number | null
  content_merges_unchecked?: number | null
}

/**
 * The LAST branch sweep of this project, whoever started it (audit AF-204).
 *
 * The same counters `BranchSyncResult` carries, except nobody had to press
 * anything to see them. The scheduled sweep has always computed them hourly and
 * dropped them in a log line, so "how fresh are this project's branches" could
 * only be answered by refreshing — which is the question.
 */
export interface LastBranchSync {
  /** False for a project nobody has swept yet — NOT the same as a sweep that found nothing. */
  found: boolean
  /** 'sweep' (the schedule) | 'analysis' | 'manual' (somebody pressed the button). */
  trigger?: string
  repos_synced?: number
  branches_upserted?: number
  edges_written?: number
  marked_deleted?: number
  overlays_ordered?: number
  overlays_rebuilt?: number
  overlays_deferred?: number
  overlays_dormant?: number
  overlays_inactive?: number
  nothing_to_sweep?: boolean
  /** ADR-167 / ADR-168 — see `repairLines` in sync-summary.ts. `null` = not measured. */
  anchors_readmitted?: number | null
  anchors_undecided?: number | null
  deletions_deferred?: number | null
  content_merges_unchecked?: number | null
  refused?: string[]
  errors?: string[]
  /** ISO-8601. Empty string means the pass has not finished — not "finished in 1970". */
  started_at?: string
  finished_at?: string
}

export function useLastBranchSync(projectId: string | undefined) {
  return useQuery({
    queryKey: ['branches', projectId, 'last-sync'],
    queryFn: async () => {
      const { data } = await apiClient.get<LastBranchSync>(
        `/projects/${projectId}/branches/last-sync`,
      )
      return data
    },
    enabled: !!projectId,
    staleTime: 30_000,
  })
}

export function useBranches(projectId: string | undefined) {
  return useQuery({
    queryKey: ['branches', projectId],
    queryFn: async () => {
      const { data } = await apiClient.get<BranchListResponse>(
        `/projects/${projectId}/branches`,
      )
      return data
    },
    enabled: !!projectId,
    staleTime: 30_000,
  })
}

/**
 * Run the project's branch pass now, and answer with what the pass DID.
 *
 * What it does NOT do:
 *  - follow forever. After `PASS_FOLLOW_MS` it returns the last `still_running`
 *    answer; the screen says so, and the next press joins the same pass again.
 *  - wait for one branch. It follows the whole pass: an overlay somebody asked for is
 *    rebuilt first, but the answer comes when the pass ends.
 *  - keep asking for a page nobody is on. Unmounting, or `reset()`, aborts the
 *    request in flight and stops the loop; the pass itself goes on on the server.
 *  - retry. An ask that fails after the pass was seen running rejects with
 *    `LostTrackOfPass` — the pass goes on, and the screen says so — while a FIRST ask
 *    that fails rejects with its own error: that pass may never have started.
 *  - return a failed pass. A pass Council answers FAILED rejects with `PassFailed`,
 *    carrying the sentence its journal row carries; nothing is asked after it.
 *
 * The server waits a minute for the pass and then answers `still_running`; the pass
 * carries on. A second request while it is in flight JOINS that same pass (the
 * orchestrator starts it with `USE_EXISTING`), so this asks again until the pass has
 * finished and returns its real counters. Every ask after the first names the RUN the
 * first answer was about (`follow_run_id`, ADR-168): "start or join" cannot follow a run,
 * because a run that died is closed and asking again started a new pass — the page then
 * followed a run that did not exist when it first asked, and never heard the first one
 * failed. Both screens need that: the Review page
 * asks for a review once the branch is analysed, and the Branches page re-reads its
 * list once there is something new in it — neither can learn when the pass ended
 * from an answer given while it was still going.
 */
export function useSyncBranches(projectId: string | undefined) {
  const qc = useQueryClient()
  const following = useRef<AbortController | null>(null)

  useEffect(() => () => following.current?.abort(), [])

  const mutation = useMutation({
    mutationFn: async () => {
      following.current?.abort()
      const controller = new AbortController()
      following.current = controller
      const deadline = Date.now() + PASS_FOLLOW_MS
      let running = false
      let runId = ''
      for (;;) {
        let data: BranchSyncResult
        try {
          ;({ data } = await apiClient.post<BranchSyncResult>(
            `/projects/${projectId}/branches/sync`,
            runId ? { follow_run_id: runId } : undefined,
            { signal: controller.signal },
          ))
        } catch (error) {
          // Once Council has said the pass is running, a failed ask is about the
          // FOLLOWING, not the pass: it goes on, and saying it "did not run" is false.
          throw running ? new LostTrackOfPass(error) : error
        }
        // An answer that lands after the page stopped following starts nothing.
        controller.signal.throwIfAborted()
        if (data.failed) throw new PassFailed(data.failure)
        if (!data.still_running || Date.now() >= deadline) return data
        running = true
        // A gateway older than ADR-168 names no run; the ask then joins as before.
        runId = data.run_id || runId
      }
    },
    // Settled, not only succeeded: a failed pass wrote its journal row too, and the pages
    // that show the last pass would otherwise go on showing the one before it.
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ['branches', projectId] })
    },
  })

  return {
    ...mutation,
    reset: () => {
      following.current?.abort()
      mutation.reset()
    },
  }
}
