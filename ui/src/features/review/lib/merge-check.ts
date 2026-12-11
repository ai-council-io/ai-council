import type { BranchItem } from '@/features/branches/api/use-branches'
import type { OpenMergeRequest } from '../api/use-publish-review'
import type { ReviewCoverage, ReviewState } from '../api/use-review-state'
import { reviewBase, type ReviewBase } from './review-base'

/**
 * Whether the REVIEW lets a change be merged — the one answer the review page leads
 * with, in the list and in the open change alike, from one function so the two can
 * never disagree.
 *
 * ## What it does NOT check
 *
 * - **Anything but the review.** CI, approvals, conflicts and the forge's own merge
 *   rules are not read here, so the words are "Review passed" and "Blocked by review",
 *   never "Ready to merge" — a verdict says only what its evidence can support.
 * - **A base it cannot see.** The run does not record the base it compared with; the
 *   branch listing's parent stands in for it (`reviewBase`). When that parent is not
 *   known, the base condition is left out rather than failed — it cannot be proven
 *   wrong, and it cannot be proven right either.
 *
 * ## The owner's rule
 *
 * Critical and high findings block a merge; medium, low and info can be fixed later
 * (ADR-160). `BLOCKING_SEVERITIES` is that rule, and nothing else restates it.
 *
 * ## What "passed" costs
 *
 * Every condition must be MET — not unknown. A review that did not record which commit
 * it judged, whose rules could not be read, or that left a finding ungraded cannot be
 * rounded up to passed: each of those is a question the review did not answer.
 */

/**
 * Whether a run had nothing at all to judge against.
 *
 * `unknown === 0` is the load-bearing half. "Not one file had a rule" is a claim
 * about EVERY file, and a file whose rule set could not be READ has not answered it.
 * Measured 2026-09-09 on a real run: 0 with rules, 3 without, 1717 unknown — without
 * this clause the screen made a claim about 1720 files from three. `null` is excluded
 * for the same reason one level out: a run that did not record its rule reach has not
 * said it had no rules.
 */
export function judgedNothing(coverage: ReviewCoverage): boolean {
  const reach = coverage.rule_reach
  return (
    reach !== null
    && reach.unknown === 0
    && reach.with_rules === 0
    && reach.without_rules > 0
  )
}

/** The grades that stop a merge. The owner's decision (ADR-160). */
export const BLOCKING_SEVERITIES: readonly string[] = ['critical', 'high']

export type CheckStatus =
  | 'loading'
  | 'unavailable'
  | 'not-reviewed'
  | 'blocked'
  | 'out-of-date'
  | 'incomplete'
  | 'passed'

export type ConditionState = 'met' | 'failed' | 'unknown'

export type ConditionKey = 'commit' | 'reviewer' | 'files' | 'rules' | 'base' | 'problems'

export interface Condition {
  key: ConditionKey
  state: ConditionState
  /** What a person reads in the list of conditions. */
  label: string
  /** The longer word behind it — shown on hover, empty when the label says it all. */
  detail: string
}

export interface ReviewCheck {
  status: CheckStatus
  headline: string
  /** One sentence under the headline; empty when the headline says it all. */
  detail: string
  conditions: Condition[]
}

export interface ReviewCheckInput {
  /** The stored review's coverage: `undefined` while unread, `null` when none ran. */
  coverage: ReviewCoverage | null | undefined
  /** Why the review could not be read, when it could not. */
  unavailable: string
  /** Findings per grade; the '' key counts findings nobody graded. */
  bySeverity: Readonly<Record<string, number>>
  /** The newest commit of the change — the merge request's head, else the branch tip. */
  headSha: string
  /** What the review compared with, as the branch listing knows it. */
  base: ReviewBase
  /** The branch the merge request merges into; '' when there is no merge request. */
  mergeTarget: string
  /** How the change is named in a sentence: `!10`, or `This branch`. */
  subject: string
  /**
   * Findings a person marked "not an issue" on this change (ADR-162). They are NOT in
   * `bySeverity` — a marked finding blocks nothing — and are counted here so that a
   * pass reached by setting findings aside says so instead of reading clean.
   */
  dismissed: number
}

/** A short commit id, the length the rest of the page prints. */
export function shortSha(sha: string): string {
  return sha.slice(0, 8)
}

/** Whether two commit ids name the same commit, tolerating one being abbreviated. */
export function sameCommit(a: string, b: string): boolean {
  const x = a.trim().toLowerCase()
  const y = b.trim().toLowerCase()
  if (!x || !y) return false
  if (x.length === y.length) return x === y
  return Math.min(x.length, y.length) >= 7 && (x.startsWith(y) || y.startsWith(x))
}

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many)

/** "1 critical and 2 high" — the blocking grades present, worst first. */
function blockingPhrase(bySeverity: Readonly<Record<string, number>>): string {
  const parts = BLOCKING_SEVERITIES.filter((s) => (bySeverity[s] ?? 0) > 0).map(
    (s) => `${bySeverity[s]} ${s}`,
  )
  return parts.length > 1 ? `${parts.slice(0, -1).join(', ')} and ${parts.at(-1)}` : parts[0] ?? ''
}

function count(bySeverity: Readonly<Record<string, number>>, grades: readonly string[]): number {
  return grades.reduce((sum, grade) => sum + (bySeverity[grade] ?? 0), 0)
}

/**
 * "Reviewed at <commit> by <model>" — the model named because the PROJECT chooses it
 * (ADR-165) and a change of reviewer re-reviews everything, so which one judged is part
 * of what this row vouches for. A review that recorded no model is not given one.
 *
 * With the start of the change recorded (ADR-169) the row names the RANGE the review
 * judged — "Reviewed <from>..<head>" — and, for a branch that was merged, the merge it was
 * judged as. Neither is invented when it was not recorded.
 */
function reviewedAt(coverage: ReviewCoverage): string {
  const by = coverage.reviewer_model ? ` by ${coverage.reviewer_model}` : ''
  const from = coverage.reviewed_from_sha ?? ''
  const merged = coverage.merged_in_sha ?? ''
  const range = from
    ? `Reviewed ${shortSha(from)}..${shortSha(coverage.reviewed_sha)}`
    : `Reviewed at ${shortSha(coverage.reviewed_sha)}`
  return `${range}${by}${merged ? `, as merged in ${shortSha(merged)}` : ''}`
}

/**
 * The model the gateway said ANSWERED, when it is not the one the review is signed by
 * (ADR-166). On an installation whose claude CLI talks to its own model gateway, the
 * gateway may run another model under the chosen id; the findings are then not the
 * reviewer's the project chose, so the row fails and the review cannot read as passed.
 *
 * `null` — no row — when every model named IS the signature, and also when nobody named
 * one (`answered_by` empty: verdicts stored before worker contract v9, or a gateway that
 * names none). Unknown is not a mismatch, and saying one would accuse a review of
 * something nobody observed.
 */
function reviewerCondition(coverage: ReviewCoverage): Condition | null {
  const chosen = coverage.reviewer_model
  const others = Object.keys(coverage.answered_by ?? {})
    .filter((model) => model !== chosen)
    .sort()
  if (!chosen || others.length === 0) return null
  return {
    key: 'reviewer',
    state: 'failed',
    label: `Answered by ${others.join(', ')}, not ${chosen}`,
    detail:
      'The model gateway this installation uses answered for another model than this '
      + 'project chose, so these findings are not the chosen reviewer’s. Choose a model '
      + 'the gateway runs in Settings → Code review, or fix the gateway’s mapping.',
  }
}

function commitCondition(coverage: ReviewCoverage, headSha: string): Condition {
  const reviewed = coverage.reviewed_sha
  if (!reviewed) {
    return {
      key: 'commit',
      state: 'unknown',
      label: 'Reviewed commit not recorded',
      detail:
        'This review did not record which commit it judged — it ran before reviews recorded '
        + 'it, or it reviewed uncommitted changes. Review again to tie it to a commit.',
    }
  }
  if (!headSha) {
    return {
      key: 'commit',
      state: 'unknown',
      label: reviewedAt(coverage),
      detail:
        'The newest commit of this change is not known, so commits after the review cannot '
        + 'be ruled out.',
    }
  }
  if (sameCommit(reviewed, headSha)) {
    return { key: 'commit', state: 'met', label: reviewedAt(coverage), detail: '' }
  }
  return {
    key: 'commit',
    state: 'failed',
    label: 'New commits since the review',
    detail: `${reviewedAt(coverage)}; the head is now ${shortSha(headSha)}.`,
  }
}

/**
 * A reason key as a person reads it. Usually a coined snake_case token, which opens
 * into words; sometimes a whole sentence from something that failed, where opening
 * underscores would destroy the identifier the reader has to search for — so the
 * substitution applies to a bare token only.
 */
const SNAKE_TOKEN = /^[a-z0-9]+(?:_[a-z0-9]+)*$/
function reasonText(reason: string): string {
  return SNAKE_TOKEN.test(reason) ? reason.replaceAll('_', ' ') : reason
}

function filesCondition(coverage: ReviewCoverage): Condition {
  const { selected, waived } = coverage
  if (selected === 0) {
    return { key: 'files', state: 'met', label: 'No reviewable files in this change', detail: '' }
  }
  const reviewed = coverage.checked + coverage.reused
  const label =
    `${reviewed} of ${selected} changed ${plural(selected, 'file', 'files')} reviewed`
    + (waived > 0 ? `, ${waived} waived` : '')
  if (coverage.verdict === 'covered') return { key: 'files', state: 'met', label, detail: '' }
  if (coverage.verdict === 'partial') {
    const reasons = Object.entries(coverage.reasons)
      .map(([reason, n]) => `${n} — ${reasonText(reason)}`)
      .join('; ')
    return {
      key: 'files',
      state: 'failed',
      label,
      detail: reasons ? `Not reviewed: ${reasons}.` : 'The run recorded no reason.',
    }
  }
  return {
    key: 'files',
    state: 'unknown',
    label: 'Coverage cannot be measured',
    detail: coverage.unmeasurable_reason,
  }
}

function rulesCondition(coverage: ReviewCoverage): Condition {
  const reach = coverage.rule_reach
  const files = (n: number) => `${n} ${plural(n, 'file', 'files')}`
  if (reach === null) {
    return {
      key: 'rules',
      state: 'unknown',
      label: 'Rules applied: not recorded',
      detail: 'This review did not record which files had rules to check against.',
    }
  }
  if (reach.unknown > 0) {
    return {
      key: 'rules',
      state: 'unknown',
      label: `Rules could not be read for ${files(reach.unknown)}`,
      detail: 'What those files were checked against is not known.',
    }
  }
  if (judgedNothing(coverage)) {
    return {
      key: 'rules',
      state: 'failed',
      label: 'No rules to check against',
      detail:
        'No project rule applied to any changed file, so this review could not have found '
        + 'anything.',
    }
  }
  if (reach.without_rules > 0) {
    return {
      key: 'rules',
      state: 'failed',
      label: `${files(reach.without_rules)} had no rule to check against`,
      detail: 'Those files were reviewed against nothing.',
    }
  }
  const unreachable = reach.entity_rules_could_not_bind
  return {
    key: 'rules',
    state: 'met',
    label: 'Project rules applied to every changed file',
    detail:
      unreachable > 0
        ? `${files(unreachable)} ${plural(unreachable, 'is', 'are')} new, so rules attached to `
          + 'existing code could not reach them yet.'
        : '',
  }
}

function baseCondition(base: ReviewBase, mergeTarget: string, subject: string): Condition | null {
  // Left out, not failed, when it cannot be proven either way — see the module note.
  if (!mergeTarget || (base.kind !== 'recorded' && base.kind !== 'inferred')) return null
  if (base.name === mergeTarget) {
    return {
      key: 'base',
      state: 'met',
      label: `Compared with ${base.name}, the merge target`,
      detail: base.kind === 'inferred' ? 'A guessed base: git records no branch point.' : '',
    }
  }
  return {
    key: 'base',
    state: 'failed',
    label: `Compared with ${base.name}, but ${subject} merges into ${mergeTarget}`,
    detail: 'Findings about code that differs between the two may be missing or extra.',
  }
}

/** "2 findings were marked not an issue." — or nothing, when none were. */
function setAside(dismissed: number): string {
  if (dismissed <= 0) return ''
  return `${dismissed} ${plural(dismissed, 'finding was', 'findings were')} marked not an issue.`
}

function sentences(...parts: string[]): string {
  return parts.filter((p) => p !== '').join(' ')
}

function problemsCondition(bySeverity: Readonly<Record<string, number>>, dismissed: number): Condition {
  const blocking = count(bySeverity, BLOCKING_SEVERITIES)
  if (blocking > 0) {
    return {
      key: 'problems',
      state: 'failed',
      label: `${blockingPhrase(bySeverity)} ${plural(blocking, 'problem', 'problems')}`,
      detail: sentences('Critical and high problems block merging.', setAside(dismissed)),
    }
  }
  const ungraded = bySeverity[''] ?? 0
  if (ungraded > 0) {
    return {
      key: 'problems',
      state: 'unknown',
      label: `${ungraded} ungraded ${plural(ungraded, 'problem', 'problems')}`,
      detail: sentences('A problem nobody graded cannot be ruled minor.', setAside(dismissed)),
    }
  }
  return {
    key: 'problems',
    state: 'met',
    label: 'No critical or high problems',
    detail: setAside(dismissed),
  }
}

/** Findings that do not block: every graded one below the blocking grades. */
export function minorCount(bySeverity: Readonly<Record<string, number>>): number {
  return Object.entries(bySeverity)
    .filter(([grade]) => grade !== '' && !BLOCKING_SEVERITIES.includes(grade))
    .reduce((sum, [, n]) => sum + n, 0)
}

export function reviewCheck(input: ReviewCheckInput): ReviewCheck {
  const { coverage, unavailable, bySeverity, subject } = input
  if (unavailable) {
    return { status: 'unavailable', headline: 'Review state unavailable', detail: unavailable, conditions: [] }
  }
  if (coverage === undefined) {
    return { status: 'loading', headline: 'Reading the review…', detail: '', conditions: [] }
  }
  if (coverage === null) {
    return {
      status: 'not-reviewed',
      headline: 'Not reviewed',
      detail: `Nobody has reviewed ${subject === 'This branch' ? 'this branch' : subject} yet — that is not a clean bill.`,
      conditions: [],
    }
  }

  const conditions = [
    commitCondition(coverage, input.headSha),
    reviewerCondition(coverage),
    filesCondition(coverage),
    rulesCondition(coverage),
    baseCondition(input.base, input.mergeTarget, subject),
    problemsCondition(bySeverity, input.dismissed),
  ].filter((c): c is Condition => c !== null)
  const of = (key: ConditionKey) => conditions.find((c) => c.key === key)

  // A blocking finding outranks everything: it was real at the commit reviewed, and
  // only a new review can clear it.
  if (of('problems')?.state === 'failed') {
    const blocking = count(bySeverity, BLOCKING_SEVERITIES)
    return {
      status: 'blocked',
      headline: 'Blocked by review',
      detail: `${blockingPhrase(bySeverity)} ${plural(blocking, 'problem', 'problems')} must be fixed before merging.`,
      conditions,
    }
  }
  if (of('commit')?.state === 'failed') {
    return {
      status: 'out-of-date',
      headline: 'Review is out of date',
      detail: `${subject} has commits the review has not seen. Review again to check them.`,
      conditions,
    }
  }
  const open = conditions.find((c) => c.state !== 'met')
  if (open) {
    return { status: 'incomplete', headline: 'Review incomplete', detail: `${open.label}.`, conditions }
  }
  const minor = minorCount(bySeverity)
  return {
    status: 'passed',
    headline: 'Review passed',
    detail: sentences(
      'No critical or high problems.',
      minor > 0 ? `${minor} smaller ${plural(minor, 'problem', 'problems')} can be fixed later.` : '',
      // A pass reached by setting findings aside is not a clean review, and says so.
      setAside(input.dismissed),
    ),
    conditions,
  }
}

/** The short word a list card carries for each status. */
export const STATUS_LABEL: Record<CheckStatus, string> = {
  loading: 'Checking…',
  unavailable: 'Unavailable',
  'not-reviewed': 'Not reviewed',
  blocked: 'Blocked',
  'out-of-date': 'Out of date',
  incomplete: 'Incomplete',
  passed: 'Passed',
}

/**
 * Which statuses need a person — every one but `passed`. Ordered by urgency: the
 * list sorts by this, so a blocked change is always the first thing read.
 */
export const ATTENTION_ORDER: readonly CheckStatus[] = [
  'blocked',
  'out-of-date',
  'incomplete',
  'unavailable',
  'not-reviewed',
  'loading',
  'passed',
]

/**
 * A review-state QUERY as the check's input. Four absences are kept apart here and
 * none of them reads as a result: an answer on its way, a request that failed, a
 * query that never ran, and a read the service could not make.
 */
export function fromReviewState(
  state: ReviewState | undefined,
  isLoading: boolean,
  error: unknown,
): { coverage: ReviewCoverage | null | undefined; unavailable: string } {
  if (isLoading) return { coverage: undefined, unavailable: '' }
  if (error) {
    // The service did not answer, so the answer never reached the schema that
    // would carry a reason. "Nobody reviewed it" here would report an outage as a
    // fact about the code.
    return {
      coverage: undefined,
      unavailable:
        'The review of this change could not be read — the answer did not arrive, which '
        + 'does not mean it is unreviewed.',
    }
  }
  if (!state) {
    return { coverage: undefined, unavailable: 'The review of this change has not been read.' }
  }
  if (state.unavailable_reason) {
    return { coverage: undefined, unavailable: state.unavailable_reason }
  }
  return { coverage: state.coverage, unavailable: '' }
}

/**
 * The check of ONE change, from the facts the page joins — the list and the open
 * panel both call this, with the same reads, so a card and its panel cannot say two
 * different things about one merge request.
 *
 * The head is the merge request's own when there is one (the forge knows it best),
 * else the branch tip the listing carries; the base is the listing's parent.
 */
export function checkForChange({
  repoId,
  branch,
  mergeRequest,
  coverage,
  unavailable,
  bySeverity,
  dismissed,
  branches,
  branchesPending,
}: {
  repoId: string
  branch: string
  mergeRequest: OpenMergeRequest | null | undefined
  coverage: ReviewCoverage | null | undefined
  unavailable: string
  /** OPEN findings per grade — a finding marked "not an issue" is not in it (ADR-162). */
  bySeverity: Readonly<Record<string, number>>
  /** How many findings were marked "not an issue"; required, so both callers say it. */
  dismissed: number
  /** The branch listing, `undefined` while it has not answered or when it failed. */
  branches: BranchItem[] | undefined
  /**
   * True while the listing's FIRST answer is on its way. Kept apart from a failed
   * listing: one is about to answer, the other never will.
   */
  branchesPending: boolean
}): ReviewCheck {
  const listed = branches?.find((b) => b.repo_id === repoId && b.name === branch)
  const check = reviewCheck({
    coverage,
    unavailable,
    bySeverity,
    headSha: mergeRequest?.head_sha || listed?.tip_sha || '',
    base: reviewBase(branches, repoId, branch),
    mergeTarget: mergeRequest?.target_branch ?? '',
    subject: mergeRequest ? `!${mergeRequest.number}` : 'This branch',
    dismissed,
  })
  // The listing still decides two conditions: the head of a branch without a merge
  // request, and the base. So a verdict it could overturn — a pass, or an
  // "incomplete" that is only waiting for the head — is not announced before it
  // answers: "Review passed" a moment before "compared with develop" is a pass the
  // screen never had. Blocked and out of date stand on what is already read.
  if (branchesPending && (check.status === 'passed' || check.status === 'incomplete')) {
    return { status: 'loading', headline: 'Reading the review…', detail: '', conditions: [] }
  }
  return check
}
