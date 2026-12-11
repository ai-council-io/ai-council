import { severityRank } from '@/features/quality/lib/source-display'

/**
 * The order a review's findings are read in: worst first, with one exception to
 * the Quality screens' scale, stated here rather than left to a reader to spot.
 *
 * **What this does NOT do.** It does not judge anything. An ungraded finding is
 * one the model returned without a grade; placing it after `high` and before
 * `medium` is a decision about where the reader's attention goes, not a guess
 * at what the grade would have been.
 *
 * ## Why ungraded is not last
 *
 * `severityRank` sends every grade it does not know to the END, which is right
 * for a Quality listing of known rule severities and wrong here. `info` is the
 * lowest grade a model can ASSIGN; a finding nobody graded may be anything, and
 * sorting it under the trivial ones buries exactly the finding that most needs
 * a person to look. A grade this build has never heard of is the same fact for
 * ordering — unknown, not minor.
 *
 * The scale itself is the shared one (`severityRank`), so a `critical` here sits
 * where a `critical` sits on every other screen; only the unknown moves.
 */

/** Where `severityRank` puts a grade it does not know: its own "sorts last". */
const UNRANKED = severityRank('')

/** After the grades known to be serious, before the ones known to be minor. */
const UNGRADED = (severityRank('high') + severityRank('medium')) / 2

export function reviewSeverityRank(severity: string): number {
  const rank = severityRank(severity)
  return rank === UNRANKED ? UNGRADED : rank
}

/**
 * A new array in feed order. Stable within a grade — the reviewer's own order is
 * kept — and the input is not touched: it is the query's cached answer, shared
 * with every other reader of that cache.
 */
export function inFeedOrder<T extends { severity: string }>(findings: readonly T[]): T[] {
  return [...findings].sort((a, b) => reviewSeverityRank(a.severity) - reviewSeverityRank(b.severity))
}

/** The per-grade counts of a list of findings, in the shape the queue already sends. */
export function countBySeverity(findings: readonly { severity: string }[]): Record<string, number> {
  const counts: Record<string, number> = {}
  for (const f of findings) counts[f.severity] = (counts[f.severity] ?? 0) + 1
  return counts
}
