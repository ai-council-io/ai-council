import type {
  OpenMergeRequest,
  PublishedComment,
  PublishedFinding,
} from '../api/use-publish-review'
import type { ReviewFinding } from '../api/use-review-state'
import { sameCommit } from './merge-check'
import { mergeRequestOf } from './review-changes'
import {
  composeLineComment,
  composeReviewComment,
  type ReviewProvenance,
} from './review-comment'

/**
 * What publishing a branch's findings to its merge request can do right now — one
 * decision, read by the button, by the sentence under it, and by the "published"
 * step of the review.
 *
 * Every state that is not `ready` is a reason nothing is offered, and each is its
 * own state because each sends the reader somewhere different: a repository with no
 * forge, a forge that could not be asked, a branch with no merge request, a
 * merge request whose journal could not be read.
 *
 * ## Where each finding goes (ADR-162)
 *
 * A fresh finding goes as a comment on its line when BOTH hold, and in the note
 * otherwise, with the reason beside it in the text that is sent:
 *
 *     the review says it can     `not_on_a_line_because` is empty — the review's own
 *                                rule, read here and never restated
 *     the merge request still    its head is the commit the review judged; after a
 *     shows the judged commit    push the lines the review names may not be the lines
 *                                the forge shows
 *
 * The server checks both again before it posts, against the STORED review and the
 * merge request's head as the forge reports it then. This plan exists so that the
 * preview offers exactly what the server will accept — a disagreement shows as a
 * refusal ("!12 has commits the review has not seen"), never as a comment on the
 * wrong line.
 */
export type PublishPlan =
  | { kind: 'no-forge' }
  | { kind: 'looking' }
  | { kind: 'forge-error'; error: unknown }
  | { kind: 'no-merge-request' }
  | { kind: 'nothing-found'; target: OpenMergeRequest }
  | { kind: 'reading-journal'; target: OpenMergeRequest }
  | { kind: 'journal-error'; target: OpenMergeRequest; error: unknown }
  | {
      kind: 'ready'
      target: OpenMergeRequest
      /** What the merge request already holds, by fingerprint. */
      held: ReadonlyMap<string, PublishedFinding>
      /** Findings the merge request does not hold yet — what the button publishes. */
      fresh: ReviewFinding[]
      /** Fresh findings going as comments on their lines, each with its exact text. */
      onLines: { finding: ReviewFinding; body: string }[]
      /** Fresh findings going in the note, each with why it is not on its line. */
      inNote: { finding: ReviewFinding; why: string }[]
      alreadyOn: ReviewFinding[]
      /** Findings with no fingerprint: never published, the journal could not recognise them. */
      unidentified: number
      /** Fresh findings the second pass did not check. */
      unchecked: ReviewFinding[]
      /** The note, exactly as it will be posted; EMPTY when every finding goes on a line. */
      body: string
      /** What the texts were composed from — kept for a note composed later. */
      branch: string
      provenance: ReviewProvenance
    }

export type ReadyPlan = Extract<PublishPlan, { kind: 'ready' }>

/** The two reads the plan rests on, as their queries left them. */
interface Read<T> {
  isLoading: boolean
  error: unknown
  data: T | undefined
}

export function publishPlan({
  branch,
  findings,
  provider,
  mergeRequests,
  journal,
  provenance,
}: {
  branch: string
  findings: ReviewFinding[]
  /** The repository's forge, or `local` when it has none. Empty while unknown. */
  provider: string
  mergeRequests: Read<{ merge_requests: OpenMergeRequest[] }>
  journal: Read<{ published: PublishedFinding[] }>
  /** Which commit and model the stored review names — carried into the comment. */
  provenance: ReviewProvenance
}): PublishPlan {
  if (provider === 'local' || !provider) return { kind: 'no-forge' }
  if (mergeRequests.isLoading) return { kind: 'looking' }
  // Its own state, with the cause. Folding it into "no merge request" would draw
  // an expired credential as a branch nobody opened one for.
  if (mergeRequests.error) return { kind: 'forge-error', error: mergeRequests.error }
  const target = mergeRequestOf(mergeRequests.data?.merge_requests, branch)
  if (!target) return { kind: 'no-merge-request' }
  if (findings.length === 0) return { kind: 'nothing-found', target }
  if (journal.isLoading) return { kind: 'reading-journal', target }
  // An unread journal offers NOTHING: an empty answer here would offer to publish
  // everything the merge request already holds.
  if (journal.error || !journal.data) {
    return { kind: 'journal-error', target, error: journal.error }
  }

  const held = new Map(journal.data.published.map((p) => [p.fingerprint, p]))
  const identified = findings.filter((f) => f.fingerprint !== '')
  const fresh = identified.filter((f) => !held.has(f.fingerprint))

  const headWhy = whyTheHeadStopsLines(target, provenance.reviewedSha)
  const onLines: ReadyPlan['onLines'] = []
  const inNote: ReadyPlan['inNote'] = []
  for (const finding of fresh) {
    // The review's own reason first: it holds for every head, and it is the one a
    // person can do nothing about by reviewing again.
    const why = finding.not_on_a_line_because || headWhy
    if (why) inNote.push({ finding, why })
    else onLines.push({ finding, body: composeLineComment({ branch, finding, provenance }) })
  }

  return {
    kind: 'ready',
    target,
    held,
    fresh,
    onLines,
    inNote,
    alreadyOn: identified.filter((f) => held.has(f.fingerprint)),
    unidentified: findings.length - identified.length,
    unchecked: fresh.filter((f) => f.second_pass !== 'performed'),
    body: composeReviewComment({
      branch,
      findings: inNote.map((x) => x.finding),
      provenance,
      notOnLine: new Map(inNote.map((x) => [x.finding.fingerprint, x.why])),
      onLines: onLines.length,
    }),
    branch,
    provenance,
  }
}

/**
 * Why no finding can go on its line at this merge request's head; EMPTY when the
 * head is the commit the review judged. Said about the merge request, in its own
 * number, because that is what a reader of the note sees.
 */
function whyTheHeadStopsLines(target: OpenMergeRequest, reviewedSha: string): string {
  if (!reviewedSha) return 'the review did not record which commit it judged'
  if (!target.head_sha) return `the forge did not say which commit !${target.number} is at`
  if (!sameCommit(target.head_sha, reviewedSha)) {
    return `!${target.number} has commits the review has not seen — review again to put it on its line`
  }
  return ''
}

/**
 * The note for the line comments the forge REFUSED in `outcome` — the one outcome
 * that proves nothing was created, so the only one offered again. Each finding
 * carries the forge's own words as its reason. `null` when nothing was refused.
 *
 * An unconfirmed comment is never offered here: it may have landed, and the merge
 * request's own notes — the journal — are what say whether it did.
 */
export function noteForRefused(
  sent: ReadyPlan,
  outcome: PublishedComment,
): { findings: ReviewFinding[]; body: string } | null {
  const refused = new Map(
    outcome.line_comments
      .filter((o) => o.state === 'refused')
      .map((o) => [o.fingerprint, o.reason || 'the forge would not place it on its line']),
  )
  const findings = sent.onLines.map((x) => x.finding).filter((f) => refused.has(f.fingerprint))
  if (findings.length === 0) return null
  return {
    findings,
    body: composeReviewComment({
      branch: sent.branch,
      findings,
      provenance: sent.provenance,
      notOnLine: refused,
      // The comments that did land are on their lines, and the note says so.
      onLines: outcome.line_comments.filter((o) => o.state === 'posted').length,
    }),
  }
}
