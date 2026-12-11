import { useState } from 'react'
import { ExternalLink } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { formatAbsoluteDate, formatRelativeTime } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import type { LineAddress } from '../api/use-review-run'
import { useMrSweep, type MrSweep, type MrSweepMergeRequest } from '../api/use-mr-sweep'
import type { OpenMergeRequest } from '../api/use-publish-review'
import { lineOf, sourceLabel } from '../lib/review-changes'
import {
  OUTCOME_TONE_CLASS,
  STALE_AFTER_INTERVALS,
  byAttention,
  describeOutcome,
  lookState,
  summariseOutcomes,
} from '../lib/mr-sweep'

interface RepoName {
  id: string
  name: string
}

/**
 * What the merge-request sweep saw on its last look at this project (ADR-147), under the
 * switch that turns it on.
 *
 * What it does NOT do: make the sweep look, or retry a review. It says when the last look
 * was, what it could not read and why, and what each open merge request got — so "on, and
 * reviewing" can be told from "on, and doing nothing" without opening Temporal.
 *
 * A sweep that never looked, or last looked before watching began, reads as "not checked
 * yet" — rows from an earlier watch period are not this one's state. A look older than
 * three of the sweep's own intervals says the sweep may have stopped.
 */
export function MrSweepStatus({
  projectId,
  watchingSince,
  repositories,
  isReviewed,
  onOpen,
  listedMergeRequest,
}: Readonly<{
  projectId: string
  watchingSince: string
  repositories: readonly RepoName[]
  isReviewed?: (address: LineAddress) => boolean
  onOpen?: (address: LineAddress) => void
  /**
   * The page's listing of a merge request, by the forge's id (ADR-181). The sweep's record
   * names a merge request by its source branch — for one opened from a fork, a branch of
   * ANOTHER repository — and the listing knows the line it is reviewed on.
   */
  listedMergeRequest?: (repoId: string, providerMrId: string) => OpenMergeRequest | undefined
}>) {
  const { data: sweep, isLoading, error, dataUpdatedAt } = useMrSweep(projectId, true)
  const [open, setOpen] = useState(false)

  if (isLoading) {
    return <p className="text-xs text-muted-foreground">Reading when it last checked…</p>
  }
  if (error != null || !sweep) {
    // A failed read and a quiet project are opposite facts; this says which one it is.
    return (
      <p className="text-xs text-destructive">
        When it last checked could not be read, so this cannot say whether merge requests are
        being reviewed.
      </p>
    )
  }

  // "Now" is the moment this answer was read, not a clock read during render: the read
  // repeats every minute, so the age it measures is at most a minute behind.
  const state = lookState(sweep, watchingSince, dataUpdatedAt)
  const every = sweep.interval_seconds
    ? `It checks every ${Math.max(1, Math.round(sweep.interval_seconds / 60))} minutes.`
    : ''
  if (state.kind === 'never' || state.kind === 'before-watching') {
    return <p className="text-xs text-muted-foreground">Not checked yet. {every}</p>
  }

  const name = (repoId: string) =>
    repositories.find((r) => r.id === repoId)?.name ?? repoId.slice(0, 8)
  const unreadable = sweep.repositories.filter((r) => r.state === 'unreadable')
  const noForge = sweep.repositories.filter((r) => r.state === 'no_forge')
  const capped = sweep.repositories.filter((r) => r.state === 'read' && r.capped)

  return (
    <div className="space-y-0.5 text-xs">
      <p className="text-muted-foreground">
        <span title={formatAbsoluteDate(sweep.swept_at)}>
          Last checked {formatRelativeTime(sweep.swept_at)}
        </span>
        {' · '}
        {sweep.repositories.length === 0 && !sweep.failure
          ? 'this project has no repositories to watch'
          : summariseOutcomes(sweep.merge_requests)}
        {sweep.merge_requests.length > 0 && (
          <Button
            variant="link"
            size="sm"
            className="ml-1 h-auto p-0 text-xs"
            onClick={() => setOpen(true)}
          >
            Show merge requests
          </Button>
        )}
      </p>
      {state.kind === 'stale' && (
        <p className="text-amber-600 dark:text-amber-400">
          That is more than {STALE_AFTER_INTERVALS * state.intervalMinutes} minutes ago, and it
          checks every {state.intervalMinutes} — it may have stopped.
        </p>
      )}
      {sweep.failure && <p className="text-destructive">The last check stopped. {sweep.failure}</p>}
      {unreadable.map((r) => (
        <p key={r.repo_id} className="text-destructive">
          {name(r.repo_id)}: the forge could not be asked — {r.cause || 'no cause was given'}. Its
          merge requests in the list are from the last check that could read it.
        </p>
      ))}
      {noForge.length > 0 && (
        <p className="text-muted-foreground">
          {noForge.map((r) => name(r.repo_id)).join(', ')}: no forge, so there are no merge
          requests to watch.
        </p>
      )}
      {capped.map((r) => (
        <p key={r.repo_id} className="text-muted-foreground">
          {name(r.repo_id)}: the forge listed {r.open_merge_requests}, the most it is asked for —
          there may be more open.
        </p>
      ))}
      <MergeRequestsDialog
        open={open}
        onOpenChange={setOpen}
        sweep={sweep}
        repoName={repositories.length > 1 ? name : undefined}
        unreadable={new Set(unreadable.map((r) => r.repo_id))}
        isReviewed={isReviewed}
        onOpen={onOpen}
        listedMergeRequest={listedMergeRequest}
      />
    </div>
  )
}

function MergeRequestsDialog({
  open,
  onOpenChange,
  sweep,
  repoName,
  unreadable,
  isReviewed,
  onOpen,
  listedMergeRequest,
}: Readonly<{
  open: boolean
  onOpenChange: (open: boolean) => void
  sweep: MrSweep
  repoName?: (repoId: string) => string
  unreadable: ReadonlySet<string>
  isReviewed?: (address: LineAddress) => boolean
  onOpen?: (address: LineAddress) => void
  listedMergeRequest?: (repoId: string, providerMrId: string) => OpenMergeRequest | undefined
}>) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] max-w-2xl grid-rows-[auto_minmax(0,1fr)]">
        <DialogHeader>
          <DialogTitle>Merge requests it checked</DialogTitle>
          <DialogDescription>
            Last checked {formatAbsoluteDate(sweep.swept_at)}. What needs a person comes first.
          </DialogDescription>
        </DialogHeader>
        <ul className="min-w-0 divide-y overflow-y-auto">
          {byAttention(sweep.merge_requests).map((mr) => (
            <MergeRequestRow
              key={`${mr.repo_id}/${mr.provider_mr_id}`}
              mr={mr}
              repoName={repoName}
              seenEarlier={unreadable.has(mr.repo_id)}
              listed={listedMergeRequest?.(mr.repo_id, mr.provider_mr_id)}
              isReviewed={isReviewed}
              onOpen={(address) => {
                onOpenChange(false)
                onOpen?.(address)
              }}
            />
          ))}
        </ul>
      </DialogContent>
    </Dialog>
  )
}

function MergeRequestRow({
  mr,
  repoName,
  seenEarlier,
  listed,
  isReviewed,
  onOpen,
}: Readonly<{
  mr: MrSweepMergeRequest
  repoName?: (repoId: string) => string
  /** Its repository could not be read on the last look, so this row is from an earlier one. */
  seenEarlier: boolean
  /** The same merge request in the page's listing, which knows its line (ADR-181). */
  listed?: OpenMergeRequest
  isReviewed?: (address: LineAddress) => boolean
  onOpen: (address: LineAddress) => void
}>) {
  const { text, tone } = describeOutcome(mr)
  // The line it is reviewed on comes from the listing: the record's source branch is, for a
  // merge request opened from a fork, a name in ANOTHER repository — and for two forks opened
  // from `main`, this repository's own base line. Not listed means no link, never a guess.
  const line = listed ? lineOf(listed) : ''
  const address = { repoId: mr.repo_id, branch: line }
  // Only a line the review queue lists can be opened: a deep link to any other falls back
  // to the first card, which would put someone else's findings under this merge request.
  const openable = line !== '' && (isReviewed?.(address) ?? false)
  const source = listed ? sourceLabel(listed) : mr.source_branch
  return (
    <li className="min-w-0 space-y-1 py-2.5">
      <div className="flex min-w-0 items-baseline gap-2">
        <span className="shrink-0 font-mono text-xs text-muted-foreground">!{mr.number}</span>
        {mr.web_url ? (
          <a
            href={mr.web_url}
            target="_blank"
            rel="noreferrer"
            className="min-w-0 truncate text-sm hover:underline"
            title={mr.title}
          >
            {mr.title || source}
            <ExternalLink className="ml-1 inline h-3 w-3 align-baseline text-muted-foreground" />
          </a>
        ) : (
          <span className="min-w-0 truncate text-sm">{mr.title || source}</span>
        )}
      </div>
      <p className="min-w-0 truncate font-mono text-xs text-muted-foreground">
        {repoName ? `${repoName(mr.repo_id)} · ` : ''}
        {source}
      </p>
      <p className={cn('text-xs', OUTCOME_TONE_CLASS[tone])}>{text}</p>
      {seenEarlier && (
        <p className="text-xs text-muted-foreground">
          Seen {formatRelativeTime(mr.observed_at)}, the last time its forge could be read.
        </p>
      )}
      {openable && (
        <Button variant="link" size="sm" className="h-auto p-0 text-xs" onClick={() => onOpen(address)}>
          Open the review
        </Button>
      )}
    </li>
  )
}
