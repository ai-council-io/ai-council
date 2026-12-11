import { extractApiError } from '@/lib/api-errors'
import type { BranchSyncResult } from '../api/use-branches'
import { LostTrackOfPass, PASS_FOLLOW_MS, PassFailed } from './pass-follow'

/**
 * How a branch pass is said to a person, in ONE place.
 *
 * Two screens report a pass they started: the Branches page ("Re-read branches")
 * and the Review page ("Analyse and review", ADR-146). A second wording of the
 * same counters would drift in silence — both would keep producing a sentence —
 * and the two screens would then disagree about one pass.
 */

export function plural(n: number, one: string, many: string) {
  return `${n} ${n === 1 ? one : many}`
}

/**
 * "5 branches rebuilt" when every ordered rebuild finished, "5 of 90 branches rebuilt" when
 * they did not (audit AF-256).
 *
 * The gap is the whole point. A rebuild that failed is named in `errors`, but one that was
 * dropped by the planner or whose branch vanished between plan and export raises nothing —
 * so without both numbers a pass that completed five of ninety reads exactly like a pass
 * that had five to do.
 */
export function rebuiltLine(ordered: number, rebuilt: number): string | null {
  if (ordered <= 0) return null
  if (rebuilt >= ordered) return plural(rebuilt, 'branch rebuilt', 'branches rebuilt')
  return `${rebuilt} of ${ordered} branches rebuilt`
}

/**
 * What a branch pass repaired, and what it left for later (ADR-167, ADR-168) — said here, beside
 * the rest of the pass's sentence, for every screen that shows one: the button's answer, the
 * Branches page's last refresh and the admin journal.
 *
 * Every counter here is `null` on a pass that did not measure it: every pass recorded before
 * migration 067, and a pass that failed before it reached the step. A 0 there would claim
 * "checked, nothing to report", so the two are kept apart.
 *
 * What this does NOT do: one unmeasured counter beside measured ones reads as nothing — the
 * same as a measured zero. The one real case is `content_merges_unchecked` on a pass where no
 * repository reached the content phase; that pass already names the branches it left for the
 * next pass. Only when NONE of the four was measured does `repairsMeasured` say so.
 */
export interface SweepRepairs {
  anchors_readmitted?: number | null
  anchors_undecided?: number | null
  deletions_deferred?: number | null
  content_merges_unchecked?: number | null
}

/** `done` repaired something; `pending` is waiting for a later pass or a person. */
export type RepairTone = 'done' | 'pending'

export interface RepairLine {
  text: string
  tone: RepairTone
  /** The longer explanation, for a tooltip. */
  title: string
}

const REPAIR_COUNTERS = [
  'anchors_readmitted',
  'anchors_undecided',
  'deletions_deferred',
  'content_merges_unchecked',
] as const satisfies readonly (keyof SweepRepairs)[]

/** False when the pass measured none of the four — say "not measured", never nothing. */
export function repairsMeasured(run: SweepRepairs): boolean {
  return REPAIR_COUNTERS.some((name) => run[name] !== null && run[name] !== undefined)
}

/** One line per thing that happened; a zero or an unmeasured counter adds none. */
export function repairLines(run: SweepRepairs): RepairLine[] {
  const lines: RepairLine[] = []
  const readmitted = run.anchors_readmitted ?? 0
  if (readmitted > 0) {
    lines.push({
      text: `${plural(readmitted, 'hidden knowledge anchor', 'hidden knowledge anchors')} restored`,
      tone: 'done',
      title:
        'Knowledge written on a branch that was wrongly marked deleted and came back. Git ' +
        'showed its commit is still on the branch, so the entries are visible there again.',
    })
  }
  const undecided = run.anchors_undecided ?? 0
  if (undecided > 0) {
    lines.push({
      text: `${plural(undecided, 'knowledge anchor', 'knowledge anchors')} still hidden`,
      tone: 'pending',
      title:
        'Anchors from before their branch came back that this pass could not check: they have ' +
        'no commit yet, or git could not answer (a shallow clone, a missing object).',
    })
  }
  const deferred = run.deletions_deferred ?? 0
  if (deferred > 0) {
    lines.push({
      text: `${plural(deferred, 'branch', 'branches')} not marked gone`,
      tone: 'pending',
      title:
        'Missing from this pass’s clone, but the branch mirror could not confirm they are ' +
        'gone from the forge. A pass that can confirm it will mark them.',
    })
  }
  const unchecked = run.content_merges_unchecked ?? 0
  if (unchecked > 0) {
    lines.push({
      text: `${plural(unchecked, 'merge check', 'merge checks')} left for the next pass`,
      tone: 'pending',
      title:
        'Checks for squash merges this pass ran out of time for. Branches were written; only ' +
        'the “merged into” links wait for the next pass.',
    })
  }
  return lines
}

/**
 * One pass, one sentence. Refusals and errors are NOT in it: they are named
 * separately by whoever shows this, because a sentence that folds "could not
 * read" into smaller counters makes an unreadable repository look empty.
 */
export function summariseSync(result: BranchSyncResult): string {
  // Reached only once the press has followed the pass for `PASS_FOLLOW_MS`: before
  // that, `useSyncBranches` keeps joining the pass and answers with its outcome.
  if (result.still_running) {
    const minutes = Math.round(PASS_FOLLOW_MS / 60_000)
    return (
      `The pass is still running after ${minutes} minutes. ` +
      'Pressing again follows the same pass rather than starting another one.'
    )
  }
  // Nothing was read at all — which "Read 0 branches · 0 repositories" would
  // report as a pass that read and found nothing (audit AF-255).
  if (result.nothing_to_sweep) {
    return 'Nothing to read: this project has no repositories.'
  }
  // `branches_upserted` counts what the pass WROTE, and since ADR-105 it writes only the
  // difference. Reported as "Read N branches" it said "Read 0 branches" about a pass that
  // read twenty and found them current (measured live 2026-09-23) — so the sentence says
  // what was read (repositories) and, separately, how much of it had changed.
  const changed =
    result.branches_upserted > 0
      ? `${plural(result.branches_upserted, 'branch', 'branches')} new or changed`
      : 'no branch new or changed'
  const parts = [changed]
  if (result.edges_written > 0) {
    parts.push(plural(result.edges_written, 'link', 'links'))
  }
  if (result.marked_deleted > 0) {
    parts.push(`${result.marked_deleted} now gone`)
  }
  const rebuilt = rebuiltLine(result.overlays_ordered, result.overlays_rebuilt)
  if (rebuilt) {
    parts.push(rebuilt)
  }
  // What the refresh did NOT take is part of the answer. A run that rebuilt
  // five branches out of ninety, reported as "5", reads as "five branches were
  // behind" — which is the one thing it does not mean.
  if (result.overlays_deferred > 0) {
    parts.push(`${result.overlays_deferred} queued for the next pass`)
  }
  if (result.overlays_dormant > 0) {
    parts.push(`${result.overlays_dormant} left dormant`)
  }
  // Left out on purpose, and said so: a merged or never-pushed branch is not work, and five
  // of them heading every pass is what held a project's queue at "0 of 5" for days.
  if (result.overlays_inactive > 0) {
    parts.push(`${result.overlays_inactive} not queued: merged or never pushed`)
  }
  // What the pass repaired and left for later (ADR-167/168) — only what happened; a counter the
  // pass did not measure adds nothing, and neither does a measured zero.
  for (const repair of repairLines(result)) {
    parts.push(repair.text)
  }
  return `Read ${plural(result.repos_synced, 'repository', 'repositories')}: ${parts.join(' · ')}`
}

/**
 * Everything a pass reports as wrong — refusals first, then errors — by ONE rule for every place
 * that shows it: the button's toast, the review page's pass line and the Branches page's last
 * refresh. That last one used to count `errors` alone, so a repository the graph refused was
 * counted by nobody on the page that exists to show the branch picture (2026-09-23).
 *
 * Takes the recorded pass too (`LastBranchSync`), whose lists are absent for a project nobody
 * has swept.
 */
export function passProblems(pass: { refused?: string[]; errors?: string[] }): string[] {
  return [...(pass.refused ?? []), ...(pass.errors ?? [])]
}

/**
 * The problems as one line, or null when there were none. Counted, not headed "Could not
 * read": `errors` also carries overlays that were not rebuilt, and their repositories were read.
 */
export function passProblemsLine(pass: { refused?: string[]; errors?: string[] }): string | null {
  const problems = passProblems(pass)
  if (problems.length === 0) return null
  return `${plural(problems.length, 'problem', 'problems')}: ${problems.join('; ')}`
}

/**
 * A pass request that failed, said so that "try again" and "follow it again" cannot be
 * mistaken for each other. A pass that failed to START changed nothing; a pass the page
 * lost track of (`LostTrackOfPass`) is still reading the repositories, and a press joins it;
 * a pass that FAILED (`PassFailed`) ran and stopped, in the words its journal row carries.
 * The reason is Council's own when it gave one — never a generic "could not".
 */
export function describePassFailure(error: unknown): string {
  if (error instanceof PassFailed) {
    return `The branch pass failed: ${error.failure.trim().replace(/\.+$/, '')}.`
  }
  if (error instanceof LostTrackOfPass) {
    const reason = extractApiError(error.cause, 'the request did not reach AI Council')
    return (
      `Lost track of the branch pass: ${reason}. The pass goes on in AI Council; ` +
      'pressing again follows it.'
    )
  }
  return `The branch pass did not run: ${extractApiError(error, 'the request did not reach AI Council')}.`
}
