import { cn } from '@/lib/utils'
import type { MergeRequestPerson } from '../api/use-publish-review'
import type { ReviewChange } from '../lib/review-changes'
import {
  authorOf,
  nobodyToReviewPhrase,
  personName,
  reviewersOf,
  reviewersPhrase,
} from '../lib/review-people'

/** How many reviewers the line names before counting the rest. */
const REVIEWERS_NAMED = 2

/**
 * Who opened the change and who is asked to review it, in one line — the same on the card and
 * in the open panel, from the same reads (`lib/review-people`).
 *
 * The author's name is the one emphasis: it is what a person scans the queue for. The reviewers
 * are worded as the forge means them — "reviewer" on GitLab, "review requested" on GitHub,
 * whose listing names only reviews still pending. "no reviewer" is drawn only where the forge
 * said nobody; a change nobody is known for (a branch without a merge request) draws nothing.
 */
export function ChangePeople({
  change,
  className,
}: {
  change: ReviewChange
  className?: string
}) {
  const author = authorOf(change)
  const reviewers = reviewersOf(change)
  if (author === null && reviewers === null) return null
  return (
    <p
      className={cn(
        'flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-muted-foreground',
        className,
      )}
    >
      {author && (
        <span className="min-w-0 truncate" title={`@${author.username}`}>
          by <span className="font-medium text-foreground">{personName(author)}</span>
        </span>
      )}{' '}
      {reviewers !== null && <Reviewers provider={change.provider} reviewers={reviewers} />}
    </p>
  )
}

function Reviewers({
  provider,
  reviewers,
}: {
  provider: string | undefined
  reviewers: readonly MergeRequestPerson[]
}) {
  if (reviewers.length === 0) return <span>{nobodyToReviewPhrase(provider)}</span>
  const rest = reviewers.length - REVIEWERS_NAMED
  return (
    <span
      className="min-w-0 truncate"
      title={reviewers.map((r) => `${personName(r)} (@${r.username})`).join(', ')}
    >
      {reviewersPhrase(provider, reviewers.length)}{' '}
      <span className="text-foreground">
        {reviewers.slice(0, REVIEWERS_NAMED).map(personName).join(', ')}
      </span>
      {rest > 0 && ` +${rest}`}
    </span>
  )
}
