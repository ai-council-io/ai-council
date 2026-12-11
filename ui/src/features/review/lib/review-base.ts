import type { BranchItem } from '@/features/branches/api/use-branches'

/**
 * Which base a reviewed line was judged against, and how well that is known.
 *
 * **What this does NOT do.** It reads the branch LISTING, not the run. If a run
 * was made when the parent was recorded differently, this answers about the
 * listing's parent, not the one the run actually used — the run does not record
 * its base anywhere a reader can reach. That is a real gap and it is why
 * `recorded` says "the parent is recorded", never "the review used it".
 *
 * ## Why this is a four-state answer and not a string
 *
 * Git has no field recording where a branch was cut from (ADR-061), so the
 * parent is either a FACT somebody told us — a workspace task was given a base —
 * or a merge-base guess. A review signs a verdict against that base, so a reader
 * of the verdict needs to know which. Measured 2026-09-09 on this install:
 * 73 branches, 72 with a parent, and `parent_inferred=true` on 65 of them. Nine
 * lines in ten are reviewed against a base nobody declared.
 *
 * `unknown` exists so the absence of an answer cannot be drawn as the ordinary
 * case: the branches listing is a SECOND read beside the queue, so it can fail
 * or lag while the queue is perfectly good. Silence there would read as
 * "recorded", which is the one thing it is not.
 */
export type ReviewBase =
  /** A base somebody told us: a task was cut from this branch on purpose. */
  | { kind: 'recorded'; name: string }
  /** A merge-base guess. Git cannot do better; the reader must know it is one. */
  | { kind: 'inferred'; name: string }
  /** A root — the default branch, or one sharing no history. There is no base. */
  | { kind: 'root' }
  /** The listing could not answer. NEVER draw this as one of the three above. */
  | { kind: 'unknown'; why: string }

/**
 * Resolve one queue row against the branch listing.
 *
 * Keyed by `(repo_id, name)` and not by name alone: the listing's own docstring
 * says branches of two repositories can share a name, so a name-only match would
 * silently answer about the wrong repository's branch.
 */
export function reviewBase(
  branches: BranchItem[] | undefined,
  repoId: string,
  branchName: string,
): ReviewBase {
  if (branches === undefined) {
    return { kind: 'unknown', why: 'the branch list has not been read' }
  }
  const row = branches.find((b) => b.repo_id === repoId && b.name === branchName)
  if (!row) {
    return { kind: 'unknown', why: 'this branch is not in the branch list' }
  }
  if (!row.parent) {
    return { kind: 'root' }
  }
  return row.parent_inferred
    ? { kind: 'inferred', name: row.parent }
    : { kind: 'recorded', name: row.parent }
}
