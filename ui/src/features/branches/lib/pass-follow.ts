/**
 * How long one press keeps following a branch pass that outlived a single request.
 *
 * Read by the loop that follows the pass (`useSyncBranches`) and by the sentence
 * said when it gives up (`summariseSync`) — one number, so the sentence cannot name
 * a limit the loop does not keep.
 *
 * Measured 2026-09-23 on git_test (two repositories): a manual pass that rebuilt one
 * overlay took 2 min 40 s, and the scheduled pass that rebuilt none took 2 min 49 s,
 * because re-reading the refs is most of it. A pass rebuilds at most
 * `branch_overlay_max_per_sweep` overlays per repository, so twenty minutes covers
 * several rebuilds and still gives up on a pass that is stuck.
 */
export const PASS_FOLLOW_MS = 20 * 60_000

/**
 * A request failed while following a pass that Council had already said was RUNNING.
 *
 * Not the same fact as a pass that failed to start, and the difference is what the reader
 * does next: the pass goes on reading the repositories, so pressing again follows it rather
 * than starting it. Measured 2026-09-23: nginx answered one follow with "API gateway is
 * starting up" while the pass finished two minutes later, and the page said the pass "did
 * not run".
 *
 * Here and not beside the hook, because a screen that mocks the hook's module must still be
 * able to tell the two apart.
 */
export class LostTrackOfPass extends Error {
  constructor(cause: unknown) {
    super('lost track of a running branch pass', { cause })
    this.name = 'LostTrackOfPass'
  }
}

/**
 * The branch pass itself FAILED — Council said so, and why (ADR-168).
 *
 * The third fact beside the two above: unlike a pass that did not run, it started; unlike a pass
 * the page lost track of, there is nothing left to follow. `failure` is the sentence the pass's
 * journal row carries, so this page and Admin → Branch Sweeps tell it the same way. Before it, a
 * pass that died during a wait reached the page as an HTTP error ("lost track"), and one that
 * died between two waits was never heard of: the next ask started a NEW pass.
 */
export class PassFailed extends Error {
  readonly failure: string

  constructor(failure: string) {
    super(failure || 'the branch pass failed')
    this.name = 'PassFailed'
    this.failure = failure
  }
}
