import type { CommitsAheadBasis } from '@/types/api'

// --------------------------------------------------------------------------- #
// unpushed — how many local commits are not on the remote, and WHAT that      #
// number was measured against.                                                #
//                                                                             #
// A count without its basis is not interpretable, and the workspace has the   #
// scars to prove it. `commits_ahead` used to be `git rev-list --count         #
// @{upstream}..HEAD` with `-1` on any failure. A task branch created by       #
// `git checkout -b` off a base — which is what the New Task dialog's          #
// "create a new branch" flow does — has no `branch.<n>.merge`, and `git push` #
// without `-u` never adds one. So on the main workspace flow the count was    #
// `-1` forever: the badge hid, and the push station hid with it, leaving      #
// `commit.isSuccess` (true only in the browser session that made the commit)  #
// as the sole route to Push.                                                  #
//                                                                             #
// The agent now reports which reference answered, and this module turns the   #
// pair into words. Two rules it exists to enforce:                            #
//                                                                             #
//   • an unmeasurable count renders as absence, never as `0` — a zero here    #
//     reads as "everything is pushed", which is the opposite of "nobody       #
//     could tell";                                                            #
//   • the push station is offered whenever the answer is yes OR unknown, and  #
//     withheld only on a CONFIRMED zero.                                      #
// --------------------------------------------------------------------------- #


export interface UnpushedReadout {
  /** Whether the header line renders at all. False only on a confirmed zero. */
  visible: boolean
  /** Whether the push station should be offered. */
  offerPush: boolean
  /** Uppercase headline. Never contains a fabricated count. */
  label: string
  /** Lowercase tail — what the operator should do, or why we cannot say. */
  tail: string
  /** `true` when the count itself is unavailable, so the surface can render an
   *  em dash where a number would go rather than a plausible-looking `0`. */
  unknown: boolean
}


export function describeUnpushed(
  count: number | undefined,
  basis: CommitsAheadBasis | undefined,
  branch?: string,
): UnpushedReadout {
  const known = typeof count === 'number' && count >= 0 && basis !== 'unknown'

  if (!known) {
    return {
      visible: true,
      offerPush: true,
      label: 'unpushed count unavailable',
      tail:
        'no upstream and no remote branch to compare against '
        + '— push anyway if there is work to publish',
      unknown: true,
    }
  }

  const n = count as number
  if (n === 0) {
    // A confirmed zero. The quiet case stays quiet: "nothing to push" is
    // unambiguous, so a line saying it would be noise. (The verdict bar beside
    // this one renders on ITS quiet case, deliberately — there, silence would
    // mean either "nothing found" or "nothing was read".)
    return { visible: false, offerPush: false, label: '', tail: '', unknown: false }
  }

  const plural = n === 1 ? 'commit' : 'commits'
  const on = branch ? ` on ${branch}` : ''

  if (basis === 'branch_absent') {
    return {
      visible: true,
      offerPush: true,
      label: `${n} ${plural}${on} · branch not on the remote yet`,
      tail: 'push to publish the branch',
      unknown: false,
    }
  }
  if (basis === 'mixed') {
    return {
      visible: true,
      offerPush: true,
      label: `${n} ${plural} unpushed · repos answered from different references`,
      tail: 'push to publish',
      unknown: false,
    }
  }
  if (basis === 'upstream' || basis === 'remote_ref') {
    return {
      visible: true,
      offerPush: true,
      label: `${n} ${plural} ahead of the remote${on ? ` branch${on}` : ''}`,
      tail: 'push to publish',
      unknown: false,
    }
  }
  // An older gateway sends the count without a basis. Say the count, claim no
  // reference for it — inventing "ahead of origin" here would be the same
  // over-claim in a quieter register.
  return {
    visible: true,
    offerPush: true,
    label: `${n} ${plural} unpushed`,
    tail: 'push to publish',
    unknown: false,
  }
}
