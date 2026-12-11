import type { ProjectPurge } from '@/types/api'

/**
 * Where a project's deletion or clear stands (ADR-180), read one way by every surface — the
 * project card, the overview notice, the danger settings — so none of them decides it again.
 *
 * `*-stopped` is a step that ran out: the server wrote why, the project stays, and asking again
 * resumes from where it stopped. A field missing on the wire reads as no purge at all, which is
 * the safe direction: nothing is shown as going away that the server did not say is.
 */
export type PurgeState = 'none' | 'deleting' | 'clearing' | 'delete-stopped' | 'clear-stopped'

type WithPurge = { purge?: ProjectPurge | null }

export function purgeState(project: WithPurge): PurgeState {
  const purge = project.purge
  if (!purge) return 'none'
  const stopped = typeof purge.error === 'string' && purge.error.length > 0
  if (purge.kind === 'delete') return stopped ? 'delete-stopped' : 'deleting'
  return stopped ? 'clear-stopped' : 'clearing'
}

/** Work is going on: the project changes under the reader, so its readers poll. */
export function purgeRunning(project: WithPurge): boolean {
  const state = purgeState(project)
  return state === 'deleting' || state === 'clearing'
}

/**
 * Whether an analysis may start — the orchestrator's own rule, so the UI does not offer what the
 * server refuses: never while a deletion is set (stopped or not), and not while a clear runs. A
 * clear that stopped leaves a project that is whole, so it may be analysed again.
 */
export function analysisAllowed(project: WithPurge): boolean {
  const state = purgeState(project)
  return state === 'none' || state === 'clear-stopped'
}

export function anyPurgeRunning(projects: readonly WithPurge[] | undefined): boolean {
  return (projects ?? []).some(purgeRunning)
}

/**
 * How often a reader asks again while a purge runs. A deletion of a large project takes minutes;
 * five seconds shows each step land without being a load of its own.
 */
export const PURGE_POLL_MS = 5_000
