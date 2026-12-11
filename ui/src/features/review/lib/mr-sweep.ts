import type { MrSweep, MrSweepMergeRequest } from '../api/use-mr-sweep'

/**
 * How the MR sweep's last look is said to a person (ADR-147).
 *
 * What this does NOT do: decide anything the sweep did. Every outcome is the sweep's own,
 * named on the wire; this module only puts it in words and orders it by who has to act.
 * The two lists below are held equal to the proto enums by
 * `tests/unit/test_contracts/test_every_mr_sweep_outcome_reaches_the_screen.py`, and a
 * name neither list knows — a service newer than this page — is said as unrecognised
 * rather than dropped.
 */

/** Every outcome the wire can carry, most urgent first: what needs a person leads. */
export const MR_OUTCOMES_BY_ATTENTION = [
  'dispatch_failed',
  'refused',
  'no_head',
  'awaiting_analysis',
  'review_dispatched',
  'already_reviewed',
  'opened_before_watch',
] as const

export type MrSweepOutcome = (typeof MR_OUTCOMES_BY_ATTENTION)[number]

/** Every state a repository can be left in by a look. */
export const MR_REPOSITORY_STATES = ['read', 'unreadable', 'no_forge'] as const

/**
 * How many of the sweep's own intervals may pass before the page says it may have stopped.
 * Three, not one: a look that runs long, or a restart between two, is not a stopped sweep.
 */
export const STALE_AFTER_INTERVALS = 3

/** Where the last look stands relative to now and to the moment watching began. */
export type LookState =
  | { kind: 'never' }
  | { kind: 'before-watching' }
  | { kind: 'current' }
  | { kind: 'stale'; intervalMinutes: number }
  | { kind: 'unjudged' }

/**
 * `never` and `before-watching` both read as "not looked yet", and they are different
 * facts: the second has rows, but from a watch period that ended — showing them as this
 * one's would present an old look as the current state.
 *
 * `unjudged` is the sweep that did not state its interval: staleness cannot be judged,
 * and the page says nothing about it rather than guessing a cadence.
 */
export function lookState(sweep: MrSweep, watchingSince: string | null, now: number): LookState {
  if (!sweep.swept || !sweep.swept_at) return { kind: 'never' }
  const lookedAt = Date.parse(sweep.swept_at)
  if (watchingSince && lookedAt < Date.parse(watchingSince)) return { kind: 'before-watching' }
  const interval = sweep.interval_seconds
  if (!interval) return { kind: 'unjudged' }
  if (now - lookedAt > STALE_AFTER_INTERVALS * interval * 1000) {
    return { kind: 'stale', intervalMinutes: Math.max(1, Math.round(interval / 60)) }
  }
  return { kind: 'current' }
}

/** Who has to do something about an outcome, which decides its colour and its place. */
export type OutcomeTone = 'failed' | 'needs-person' | 'waiting' | 'done' | 'quiet'

/** The colour of each tone — the app's own: destructive, amber, muted. One map for every surface. */
export const OUTCOME_TONE_CLASS: Record<OutcomeTone, string> = {
  failed: 'text-destructive',
  'needs-person': 'text-amber-600 dark:text-amber-400',
  waiting: 'text-muted-foreground',
  done: 'text-foreground',
  quiet: 'text-muted-foreground',
}

function short(sha: string): string {
  return sha.slice(0, 8)
}

/** One outcome, in a sentence that says what happened and what happens next. */
export function describeOutcome(mr: MrSweepMergeRequest): { text: string; tone: OutcomeTone } {
  const cause = mr.cause.trim()
  // A look that did not review THIS head still shows the review an earlier head got —
  // otherwise a refusal of a new push reads as "never reviewed".
  const earlier =
    mr.reviewed_head_sha && mr.reviewed_head_sha !== mr.head_sha
      ? ` The review of ${short(mr.reviewed_head_sha)}, an earlier head, stands.`
      : ''
  switch (mr.outcome) {
    case 'dispatch_failed':
      return {
        text: `The review could not be asked for: ${cause || 'no cause was given'}. The next check asks again.${earlier}`,
        tone: 'failed',
      }
    case 'refused':
      return { text: `Not reviewed: ${cause || 'review gave no reason'}.${earlier}`, tone: 'needs-person' }
    case 'no_head':
      return {
        text: `The forge named no head commit, so there is nothing to compare yet.${earlier}`,
        tone: 'needs-person',
      }
    case 'awaiting_analysis':
      return {
        text: `Waiting for its branch to be analysed; it is reviewed on the first check after that.${earlier}`,
        tone: 'waiting',
      }
    case 'review_dispatched':
      return { text: `Review asked for at ${short(mr.head_sha)}.`, tone: 'done' }
    case 'already_reviewed':
      return { text: `Reviewed at ${short(mr.reviewed_head_sha || mr.head_sha)}.`, tone: 'done' }
    case 'opened_before_watch':
      return { text: 'Opened before watching began, so it is not reviewed.', tone: 'quiet' }
    default:
      return {
        text: `Unrecognised outcome "${mr.outcome}" — this page is older than the service that sent it.`,
        tone: 'needs-person',
      }
  }
}

function rank(outcome: string): number {
  const at = (MR_OUTCOMES_BY_ATTENTION as readonly string[]).indexOf(outcome)
  // An unrecognised outcome goes first: nobody can tell yet whether it needs a person.
  return at === -1 ? -1 : at
}

/** Most urgent first; within one outcome, the newest merge request first. */
export function byAttention(mrs: MrSweepMergeRequest[]): MrSweepMergeRequest[] {
  return [...mrs].sort((a, b) => rank(a.outcome) - rank(b.outcome) || b.number - a.number)
}

const SUMMARY_WORDS: Record<MrSweepOutcome, string> = {
  dispatch_failed: 'could not be asked for',
  refused: 'not reviewed',
  no_head: 'without a head commit',
  awaiting_analysis: 'waiting for analysis',
  review_dispatched: 'reviewed',
  already_reviewed: 'reviewed',
  opened_before_watch: 'opened before watching',
}

/** "3 open: 2 reviewed · 1 waiting for analysis" — the counts in attention order. */
export function summariseOutcomes(mrs: MrSweepMergeRequest[]): string {
  if (mrs.length === 0) return 'no open merge requests'
  const counts = new Map<string, number>()
  for (const mr of byAttention(mrs)) {
    const words =
      (SUMMARY_WORDS as Record<string, string | undefined>)[mr.outcome] ?? 'unrecognised'
    counts.set(words, (counts.get(words) ?? 0) + 1)
  }
  const parts = [...counts].map(([words, n]) => `${n} ${words}`)
  return `${mrs.length} open: ${parts.join(' · ')}`
}
