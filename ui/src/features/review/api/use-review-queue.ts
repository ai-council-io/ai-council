import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ReviewCoverage } from './use-review-state'

/**
 * One QUEUE row: a line of development that carries review state.
 *
 * Every field is transcribed from `api_gateway/routes/review.py`, not from
 * memory of it — a type invented here would prove the screen against a belief
 * about the wire rather than against the wire.
 */
export interface ReviewedLine {
  repo_id: string
  branch: string
  /**
   * REQUIRED here while it is optional on `ReviewState`, and the asymmetry is
   * the design rather than an oversight. There the absence is the answer
   * ("nobody looked"); here the population is the lines that HAVE state, so an
   * unreviewed line is not a row of blanks — it is not a row. A reader who
   * assumes the two agree reads a short queue as "everything is clean" instead
   * of "almost nothing was looked at".
   */
  coverage: ReviewCoverage
  /** OPEN findings — a finding marked "not an issue" counts in `dismissed_count` (ADR-162). */
  finding_count: number
  /**
   * OPEN findings per severity. The EMPTY-STRING key is an UNGRADED finding, never
   * `info` — `info` is the lowest grade a model can assign, and folding the two
   * would bury a finding nobody graded among the trivial ones.
   */
  by_severity: Record<string, number>
  /** Empty when the producer did not record it. Rendered as absence, never as "just now". */
  updated_at: string
  /**
   * Findings a person marked "not an issue" on this change (ADR-162), left out of
   * `finding_count` and `by_severity` so a card grades a change the way its page does.
   */
  dismissed_count: number
}

export interface ReviewQueue {
  lines: ReviewedLine[]
  /**
   * How many lines of development EXIST — the denominator this listing is a
   * subset of.
   *
   * `null` when it could not be counted, NEVER 0: the listing and the count are
   * two reads on the server, so one can fail beside a good listing, and a zero
   * would claim the project has no branches while a reviewed line sits in the
   * list. Rendered as an em dash.
   */
  lines_total: number | null
  /**
   * Non-empty when the queue could not be READ. An empty `lines` list is the
   * ordinary answer of a project nobody has reviewed yet, so the two must never
   * arrive as one — otherwise a broken pipe reads as "nothing needs review".
   */
  unavailable_reason: string
}

/**
 * The project's review queue, or `undefined` while the query has not answered.
 *
 * One request for the whole project. Measured 2026-09-02 on the live install:
 * 2 lines carry review state against 4943 branches, so asking per branch would
 * be thousands of requests to find two rows.
 */
export function useReviewQueue(projectId: string) {
  return useQuery({
    queryKey: ['review-queue', projectId],
    queryFn: async () => {
      const { data } = await apiClient.get<ReviewQueue>(
        `/projects/${projectId}/review-queue`,
      )
      return data
    },
    enabled: !!projectId,
  })
}
