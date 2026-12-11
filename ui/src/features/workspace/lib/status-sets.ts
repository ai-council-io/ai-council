import type { TaskStatus } from '@/types/api'

// --------------------------------------------------------------------------- #
// status-sets — shared lifecycle-status groupings for workspace UI surfaces.  #
//                                                                             #
// Extracted from WorkspaceHubPage / WorkspaceSidebar / TileBar at T5.4 after  #
// the third consumer landed (knowledge note                                    #
// `workspace-store-vs-ui-store-split-active-statuses-triple-duplication-bond`)#
// --------------------------------------------------------------------------- #


/**
 * Tasks the user is still engaging with — created / analyzing / active /
 * submitted. `completed` is deliberately NOT part of this set: the MR has
 * merged, the user is done.
 *
 * Distinct from `TERMINAL_STATUSES` below: a task can be "not active"
 * (completed) yet not terminal (the user might still archive it).
 */
export const ACTIVE_STATUSES: ReadonlySet<TaskStatus> = new Set([
  'created',
  'analyzing',
  'active',
  'submitted',
])


/** Predicate companion for readability at call sites. */
export function isActiveStatus(status: TaskStatus): boolean {
  return ACTIVE_STATUSES.has(status)
}


/**
 * Statuses where the task has stopped transitioning and the row is just
 * a historical record. Polling stops, lifecycle workflow has exited.
 *
 * Drives:
 *   • TaskDetailPage — disables polling, hides forward-action buttons.
 *   • TileBar — auto-prunes the tile from the open-tabs strip so the
 *     bar doesn't accumulate dead entries (the user's complaint case
 *     was abandon-doesn't-clean-up-the-tile).
 *
 * `completed` is NOT terminal — it's the post-MR-merge waiting room
 * before the user explicitly archives. Pruning a `completed` tile would
 * yank context away from a user who may still be reviewing the merged
 * change. Once they `archive`, it joins this set and gets pruned.
 */
export const TERMINAL_STATUSES: ReadonlySet<TaskStatus> = new Set([
  'archived',
  'abandoned',
  'deleted',
])


/** Predicate companion for readability at call sites. */
export function isTerminalStatus(status: TaskStatus): boolean {
  return TERMINAL_STATUSES.has(status)
}
