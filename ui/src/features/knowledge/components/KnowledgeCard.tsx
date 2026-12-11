import { memo } from 'react'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import {
  Trash2,
  Link2,
  Clock,
  Pencil,
  RotateCcw,
  CheckCircle2,
  GitBranch,
  FlaskConical,
  GitMerge,
  AlertTriangle,
  Combine,
  History,
  GitCommitHorizontal,
} from 'lucide-react'
import { AuthorBadges } from '@/components/common/AuthorBadges'
import { SelectCheckbox } from '@/features/transfer/components/SelectCheckbox'
import { formatRelativeTime, formatAbsoluteDate } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import type { KnowledgeItem } from '@/types/api'
import { isFollowableRef } from '../lib/work-ref'
import { ticketNumbers, ticketsPhrase } from '../lib/ticket-history'
import { shortCommit, uncommittedBadge } from '../lib/uncommitted-work'
import { LineMarkBadge } from './LineMarksNotice'
import { RevisionConflictBadge } from './RevisionMarks'
import { ReviewMarkBadges } from './ReviewMarks'

const TYPE_COLORS: Record<string, string> = {
  decision: 'bg-purple-500/10 text-purple-600 dark:text-purple-400 border-purple-500/30',
  diagram: 'bg-green-500/10 text-green-600 dark:text-green-400 border-green-500/30',
  note: 'bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/30',
  changelog: 'bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/30',
}

interface KnowledgeCardProps {
  entry: KnowledgeItem
  onDelete: (fqn: string) => void
  onEdit: (fqn: string) => void
  onRestore?: (fqn: string) => void
  onApprove?: (fqn: string) => void
  selected?: boolean
  onSelect?: (fqn: string) => void
  /** Multi-select ("copy to project") mode: show a checkbox, clicking the
   *  card toggles it instead of opening the detail panel. */
  selectable?: boolean
  checked?: boolean
  onToggleCheck?: (fqn: string) => void
}

/**
 * Summary tile for a knowledge entry.
 *
 * Click anywhere on the tile (or the Edit/Restore/Approve actions) to interact —
 * full content and editing happen in the detail panel, not inline. This keeps
 * the card scannable and avoids three competing UI patterns for the same data.
 *
 * Memoised: a card is drawn again only when its own props change (ADR-203). The page hands it
 * stable callbacks, so opening an entry redraws the two cards whose `selected` flipped, not the
 * page of them.
 */
export const KnowledgeCard = memo(function KnowledgeCard({
  entry,
  onDelete,
  onEdit,
  onRestore,
  onApprove,
  selected,
  onSelect,
  selectable,
  checked,
  onToggleCheck,
}: KnowledgeCardProps) {
  const isDraft = entry.is_draft === true
  const isDeleted = !!entry.deleted_at
  // A machine wrote this and nobody has reviewed it (AM-6.1). Distinct from
  // `is_draft`, which is a person authoring privately — that one is theirs and
  // permanent; this one is a proposal with a review window.
  const isUnreviewed = !!entry.provisional_until
  // AF-134. Every delivered row is a declared supersession: `superseded` — another entry
  // carries the correction; otherwise this entry IS the correction of the other one. The
  // red "contradicted" shape belonged to the contradiction judge and went with it (KC-2.21).
  const contradictions = entry.contradictions ?? []
  const superseded = contradictions.some((c) => c.direction === 'this_is_stale')
  const supersedes = contradictions.filter((c) => c.direction === 'sibling_is_stale').length
  // AF-232. How many entries were merged INTO this one, cumulative. Zero on an entry
  // nobody merged into — which is almost all of them.
  const assembledFrom = entry.assembled_from_count ?? 0
  // R-KR-47: an entry a ticket's distillation wrote is history — said in the listing, which is
  // scanned rather than read, so it does not pass for a description of the code now.
  const tickets = ticketNumbers(entry.history)
  // R-KR-55: an entry written over work not on its line yet says so in the listing too.
  const waiting = uncommittedBadge(entry.uncommitted)
  const hasDistinctDates =
    entry.created_at && entry.updated_at && entry.created_at !== entry.updated_at

  return (
    <Card
      className={cn(
        'overflow-hidden transition-colors',
        (selected || (selectable && checked)) && 'ring-2 ring-primary',
        isDeleted && 'opacity-60',
        (selectable || onSelect) && 'cursor-pointer hover:bg-accent/50',
      )}
      onClick={() =>
        selectable ? onToggleCheck?.(entry.fqn) : onSelect?.(entry.fqn)
      }
    >
      <CardHeader className="pb-2 pt-3 px-4">
        <div className="flex items-start justify-between gap-2">
          <div className="flex items-center gap-2 flex-wrap">
            {selectable && (
              <SelectCheckbox
                checked={!!checked}
                onToggle={() => onToggleCheck?.(entry.fqn)}
                label={`Select ${entry.title}`}
              />
            )}
            <Badge className={TYPE_COLORS[entry.type] ?? TYPE_COLORS.note}>
              {entry.type}
            </Badge>
            {isDraft && (
              <Badge className="bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/30">
                draft
              </Badge>
            )}
            {isUnreviewed && (
              // Deliberately louder than a tag and unlike every other badge here:
              // this one is not a property of the entry, it is a warning that the
              // entry is not knowledge yet. A machine assembled it from a merge
              // request and nobody has checked it.
              <Badge
                variant="outline"
                className="gap-1 border-dashed border-orange-500/60 bg-orange-500/10 text-orange-700 dark:text-orange-300"
              >
                <FlaskConical className="h-3 w-3" />
                {entry.provisional_expired ? 'unreviewed · expired' : 'unreviewed'}
              </Badge>
            )}
            {(superseded || supersedes > 0) && (
              // Louder than a tag, for the same reason `unreviewed` is: this is not a
              // property of the entry, it is a statement that another entry replaced it, or
              // that it replaced another. A listing is scanned rather than read, so a retired
              // entry must not look identical to the one that retired it.
              <Badge
                variant="outline"
                className={cn(
                  'gap-1',
                  superseded
                    ? 'border-orange-500/60 bg-orange-500/10 text-orange-700 dark:text-orange-300'
                    : 'border-sky-500/60 bg-sky-500/10 text-sky-700 dark:text-sky-300',
                )}
                title={contradictions[0]?.reason}
              >
                <AlertTriangle className="h-3 w-3" />
                {superseded
                  ? 'superseded on a point'
                  : `supersedes another${supersedes > 1 ? ` ×${supersedes}` : ''}`}
              </Badge>
            )}
            <ReviewMarkBadges claim={entry.claim} />
            {assembledFrom > 0 && (
              // AF-232. Not a property of the entry so much as a caveat about it: the
              // title belongs to whichever entry survived the merge, and the bodies of
              // the others follow inside under "Merged from …". 37 of 44 applied merges
              // destroyed the distinction between the entries they consumed.
              <Badge
                variant="outline"
                className="gap-1 border-violet-500/60 bg-violet-500/10 text-violet-700 dark:text-violet-300"
                title={
                  entry.assembled_at
                    ? `Assembled from ${assembledFrom} other entr${assembledFrom === 1 ? 'y' : 'ies'} on ${entry.assembled_at}`
                    : `Assembled from ${assembledFrom} other entr${assembledFrom === 1 ? 'y' : 'ies'}`
                }
              >
                <Combine className="h-3 w-3" />
                assembled ×{assembledFrom}
              </Badge>
            )}
            {tickets !== null && entry.history && (
              <Badge
                variant="outline"
                className="gap-1 border-foreground/40 text-muted-foreground"
                title={`Ticket history, not how the code works now: distilled from ${
                  ticketsPhrase(entry.history) ?? 'a ticket'
                }`}
              >
                <History className="h-3 w-3" />
                {tickets.length > 0 ? `history ${tickets.map((n) => `#${n}`).join(' ')}` : 'history'}
              </Badge>
            )}
            {waiting && entry.uncommitted && (
              <Badge
                variant="outline"
                className={cn(
                  'gap-1',
                  entry.uncommitted.state === 'overdue'
                    ? 'border-amber-500/60 bg-amber-500/10 text-amber-700 dark:text-amber-300'
                    : 'border-foreground/40 text-muted-foreground',
                )}
                title={`Describes work not committed when it was written${
                  entry.uncommitted.over ? ` (on top of commit ${shortCommit(entry.uncommitted)})` : ''
                }: ${(entry.uncommitted.files ?? []).join(', ')}`}
              >
                <GitCommitHorizontal className="h-3 w-3" />
                {waiting}
              </Badge>
            )}
            <LineMarkBadge entry={entry} />
            <RevisionConflictBadge entry={entry} />
            <Badge variant="outline">{entry.format}</Badge>
            {isDeleted && (
              <Badge variant="destructive" className="text-xs">
                deleted
              </Badge>
            )}
            {entry.tags.map((tag) => (
              <Badge key={tag} variant="secondary" className="text-xs">
                {tag}
              </Badge>
            ))}
          </div>
          <div
            className={cn('flex items-center gap-0.5', selectable && 'hidden')}
            onClick={(e) => e.stopPropagation()}
          >
            {isDeleted ? (
              // An entry in the trash is only ever restored: knowledge has no permanent delete, and a
              // second delete changes nothing (the server answers `already_deleted`).
              onRestore && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-7 w-7 p-0 text-muted-foreground hover:text-foreground"
                    onClick={() => onRestore(entry.fqn)}
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>Restore entry</TooltipContent>
              </Tooltip>
              )
            ) : isDraft && onApprove ? (
              <>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      variant="ghost"
                      size="sm"
                      className="h-7 w-7 p-0 text-muted-foreground hover:text-primary"
                      onClick={() => onApprove(entry.fqn)}
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>Approve draft</TooltipContent>
                </Tooltip>
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-7 w-7 p-0 text-muted-foreground hover:text-destructive"
                  onClick={() => onDelete(entry.fqn)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              </>
            ) : (
              <>
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-7 w-7 p-0 text-muted-foreground hover:text-foreground"
                  onClick={() => onEdit(entry.fqn)}
                >
                  <Pencil className="h-3.5 w-3.5" />
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-7 w-7 p-0 text-muted-foreground hover:text-destructive"
                  onClick={() => onDelete(entry.fqn)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              </>
            )}
          </div>
        </div>
        <h3
          className={cn(
            'font-semibold text-sm mt-1',
            isDeleted && 'line-through text-muted-foreground',
          )}
        >
          {entry.title}
        </h3>
        {isUnreviewed && (
          <p className="mt-1 text-xs text-muted-foreground">
            {entry.source === 'seed'
              ? 'Assembled from repository history.'
              : 'Assembled from a merged request.'}{' '}
            {/* A link only when the reference can actually be followed. The
                fallback form (`mr:42`, when the forge gave no web URL) used to
                be rendered as an href too, which produced a relative link into
                Council's own origin — a dead end that looks navigable. Showing
                the raw reference is less, and true (AF-122). */}
            {entry.work_ref &&
              (isFollowableRef(entry.work_ref) ? (
                <a
                  href={entry.work_ref}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 underline underline-offset-2 hover:text-foreground"
                  onClick={(e) => e.stopPropagation()}
                >
                  <GitMerge className="h-3 w-3" />
                  Read the source
                </a>
              ) : (
                <span className="inline-flex items-center gap-1">
                  <GitMerge className="h-3 w-3" />
                  {entry.work_ref}
                </span>
              ))}
          </p>
        )}
      </CardHeader>
      <CardContent className="px-4 pb-3 pt-0">
        <div className="flex items-center gap-3 text-xs text-muted-foreground">
          {entry.authors && entry.authors.length > 0 && (
            <AuthorBadges authors={entry.authors} />
          )}
          {entry.linked_count > 0 && (
            <span className="flex items-center gap-1">
              <Link2 className="h-3 w-3" />
              {entry.linked_count} linked
            </span>
          )}
          {/* Where this entry lives (ADR-061). Shown only when it is bound to a
              branch: an unbound entry is visible to everyone, and marking that
              with a badge would suggest a scope it does not have. */}
          {entry.branches && entry.branches.length > 0 && (
            <span className="flex items-center gap-1" title="Branches this entry lives on">
              <GitBranch className="h-3 w-3" />
              <span className="font-mono">{entry.branches.join(', ')}</span>
            </span>
          )}
          {(entry.updated_at || entry.created_at) && (
            <Tooltip>
              <TooltipTrigger asChild>
                <span className="flex items-center gap-1 cursor-default">
                  <Clock className="h-3 w-3" />
                  {hasDistinctDates
                    ? `updated ${formatRelativeTime(entry.updated_at)}`
                    : formatRelativeTime(entry.created_at ?? entry.updated_at)}
                </span>
              </TooltipTrigger>
              <TooltipContent>
                <div className="text-xs space-y-0.5">
                  <div>Created: {formatAbsoluteDate(entry.created_at)}</div>
                  {hasDistinctDates && (
                    <div>Updated: {formatAbsoluteDate(entry.updated_at)}</div>
                  )}
                </div>
              </TooltipContent>
            </Tooltip>
          )}
        </div>
      </CardContent>
    </Card>
  )
})
