import type { TaskDiffFile } from '@/types/api'

// --------------------------------------------------------------------------- #
// diff-scope — which slice of a task's change set the files pane is showing.  #
//                                                                             #
// A workspace diff is anchored on `task.base_commit`, a sha captured at clone #
// time that NEVER moves (ADR-034). That is deliberate: the cumulative view is #
// what a merge request, the push policy gate and EnrichTaskDiff all reason    #
// about. It is also why the file list never shrank after a commit, which is   #
// the thing the operator reported: after two or three commits nobody could    #
// tell what changed in THIS round.                                            #
//                                                                             #
// So the pane keeps the cumulative view and stops making it the only one.     #
// Three scopes over one path space:                                           #
//                                                                             #
//   worktree  — files that differ from HEAD right now. What the next commit   #
//               will contain, and what the staging checkboxes control.        #
//   commits   — the local commit timeline; the file list per commit lives on  #
//               the commit rows, not here.                                    #
//   task      — everything since `base_commit`. The cumulative view, kept.    #
//                                                                             #
// ## Two reads, and why                                                       #
//                                                                             #
// The working-tree scope does NOT filter the base-anchored list. It has its   #
// own request (`working_tree_only`), because filtering narrows the LIST and   #
// leaves the BODY cumulative — a file a task commit touched AND that is dirty #
// now would show a diff wider than the scope claims, which is the operator's  #
// original complaint surviving on a subset of files.                          #
//                                                                             #
// The price is that the count and the timeline come from one request while    #
// the body comes from another, with no common snapshot between them.          #
// `snapshotsAgree` below is how that skew is detected rather than drawn.      #
// --------------------------------------------------------------------------- #


export type DiffScope = 'worktree' | 'commits' | 'task'


/** Whether the agent that answered reports per-file working-tree state.
 *
 *  `in_working_tree` is optional on the wire: an agent build older than the
 *  field simply omits it, and `undefined` then means "not reported" — which is
 *  NOT the same as `false`. Treating it as false would empty the working-tree
 *  scope on a stand with real edits in it, i.e. exactly the "clean working
 *  tree over five real edits" failure this pane has already shipped once.
 *
 *  An empty file list is reported by construction: there is nothing to
 *  disambiguate. */
export function worktreeStateReported(files: readonly TaskDiffFile[]): boolean {
  if (files.length === 0) return true
  return files.some((f) => f.in_working_tree !== undefined)
}


/** Whether two diff responses describe the SAME moment.
 *
 *  The working-tree scope needs two reads — a base-anchored one for the count
 *  and the timeline, a HEAD-anchored one for the body — and two reads have no
 *  common snapshot. Commit from the panel and they can land on either side of
 *  the commit: a count from the old world beside a body from the new one.
 *
 *  Both responses carry the identity they were computed at, so the skew is
 *  detectable. A missing response is not a skew — it is a load, and the caller
 *  distinguishes those.
 *
 *  This is the shape that cost this project a refused-but-sound database
 *  migration: `pg_migrate.py` read per-table digests through one `psql` and ran
 *  `pg_dump` as a separate process, and on a live database the two disagreed. */
export function snapshotsAgree(
  a: { head_sha: string; working_tree_hash: string } | undefined,
  b: { head_sha: string; working_tree_hash: string } | undefined,
): boolean {
  if (a === undefined || b === undefined) return true
  return a.head_sha === b.head_sha && a.working_tree_hash === b.working_tree_hash
}
