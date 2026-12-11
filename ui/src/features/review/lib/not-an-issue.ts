import type { FindingDismissal, ReviewFinding } from '../api/use-review-state'
import { reviewedAgo } from './reviewed-ago'

/**
 * Which findings a person set aside on this change, and which are still open (ADR-162).
 *
 * Everything that DECIDES — the merge check, the counts, what is offered for
 * publication — reads `open`; the page lists `marked` in a section of its own. One
 * split, so the panel, its counts and its publish plan cannot come to disagree about
 * which findings count.
 *
 * **What it does not do:** decide what a mark means for a finding re-worded by a
 * newer run. Such a finding arrives unmarked (its fingerprint is new) and is open;
 * the old mark arrives as `unmatched_dismissals`, which the page reports.
 */
export function splitByMark(findings: ReviewFinding[]): {
  open: ReviewFinding[]
  marked: ReviewFinding[]
} {
  const open: ReviewFinding[] = []
  const marked: ReviewFinding[] = []
  for (const finding of findings) (finding.dismissal ? marked : open).push(finding)
  return { open, marked }
}

/**
 * "Marked not an issue by you, 2 hours ago" — who, and when when it was recorded.
 *
 * The viewer reads "you" for their own mark (compared by user id, never by name). A
 * mark with no recorded name is signed by its id rather than by nobody; one with no
 * recorded time says nothing about when rather than "just now".
 */
export function markedBy(mark: FindingDismissal, viewerId: string, now: number = Date.now()): string {
  const who =
    viewerId !== '' && mark.dismissed_by === viewerId
      ? 'you'
      : mark.dismissed_by_name || mark.dismissed_by || 'someone'
  const when = reviewedAgo(mark.dismissed_at, now)
  return `Marked not an issue by ${who}${when ? `, ${when}` : ''}`
}
