import type { ReactNode } from 'react'
import { GitBranch, GitCommitHorizontal, GitMerge, Layers } from 'lucide-react'
import { Link, useParams, useSearchParams } from 'react-router'

import { Badge } from '@/components/ui/badge'
import type { KnowledgeDetail, KnowledgeItem } from '@/types/api'
import { selectionHref } from '../lib/entry-link'
import {
  conflictBadge,
  conflictOf,
  conflictReviewSaid,
  lineTextRows,
  textLabel,
  type LineTextRow,
  type ShownText,
} from '../lib/revision-marks'

type Revised = Pick<KnowledgeDetail, 'revision_conflict' | 'revision_conflict_review'>

/** A link that opens another text — or the entry itself — in this panel, keeping the page's other parameters. */
function TextLink({ address, children }: { address: string; children: ReactNode }) {
  const { id: projectId } = useParams<{ id: string }>()
  const [searchParams] = useSearchParams()
  return (
    <Link
      to={selectionHref(projectId, address, searchParams)}
      replace
      className="font-medium text-foreground underline underline-offset-2 hover:no-underline"
    >
      {children}
    </Link>
  )
}

/**
 * Above the body of an entry whose text conflicts with another branch's (ADR-233 BR-D5): two branches edited
 * it from the same text and both reached this branch. The page shows the later one; the other opens by its own
 * address. Review's verdict, when it has one, is said in the reviewer's words — it changes no text.
 */
export function RevisionConflictNotice({ entry }: { entry: Revised }) {
  const rival = conflictOf(entry)
  if (!rival) return null
  const review = conflictReviewSaid(entry.revision_conflict_review)
  return (
    <div
      data-testid="revision-conflict-notice"
      className="rounded-md border-l-2 border-l-fuchsia-500 bg-fuchsia-500/5 px-3 py-2 text-sm"
    >
      <p className="flex items-center gap-1.5 font-medium text-fuchsia-700 dark:text-fuchsia-300">
        <GitMerge className="h-4 w-4 shrink-0" />
        Two branches edited this entry
      </p>
      <p className="mt-1 text-muted-foreground">
        Both edits started from the same text and both reached this branch. This is the one that arrived later;{' '}
        <TextLink address={rival}>read the other text</TextLink>. Saving an edit here records it as made from both
        texts and ends the conflict — make one only if it reconciles them.
      </p>
      {review && <p className="mt-1 text-muted-foreground">{review}</p>}
    </div>
  )
}

/**
 * Above a text opened by its OWN address — one branch's revision, or the entry's own text: it is not
 * necessarily what this branch reads, and it is not edited here; an edit is made to the entry.
 */
export function RevisionTextNotice({ shown, entryFqn }: { shown: ShownText; entryFqn: string }) {
  if (shown.kind !== 'own-address') return null
  return (
    <div
      data-testid="revision-text-notice"
      className="rounded-md border-l-2 border-l-foreground/40 bg-muted/40 px-3 py-2 text-sm"
    >
      <p className="flex items-center gap-1.5 font-medium">
        <GitCommitHorizontal className="h-4 w-4 shrink-0" />
        {shown.isHead ? "The entry's own text" : `Revision ${textLabel(shown.address)} — one branch's text`}
      </p>
      <p className="mt-1 text-muted-foreground">
        {shown.isHead
          ? 'The text on the entry itself, as the branch it was written on last left it. '
          : 'The text one branch wrote of this entry. '}
        It is not necessarily the text this branch reads, and it is not edited here:{' '}
        <TextLink address={entryFqn}>open the entry</TextLink> to read or edit what this branch reads.
      </p>
    </div>
  )
}

/** Beside the entry's type: the text this branch reads is a branch's revision, not the entry's own. */
export function LineRevisionBadge({ shown }: { shown: ShownText }) {
  if (shown.kind !== 'line-revision') return null
  return (
    <Badge
      variant="outline"
      className="gap-1 text-xs"
      title="This branch reads a revision of the entry written on a branch, not the entry's own text."
    >
      <GitBranch className="h-3 w-3" />
      revision {textLabel(shown.address)}
    </Badge>
  )
}

/** The listing's badge for an entry whose text conflicts with another branch's; nothing otherwise. */
export function RevisionConflictBadge({ entry }: { entry: Pick<KnowledgeItem, 'revision_conflict'> }) {
  const badge = conflictBadge(entry)
  if (!badge) return null
  return (
    <Badge
      variant="outline"
      className="gap-1 border-fuchsia-500/60 bg-fuchsia-500/10 text-fuchsia-700 dark:text-fuchsia-300"
      title={badge.title}
    >
      <GitMerge className="h-3 w-3" />
      {badge.label}
    </Badge>
  )
}

function LineTextMarks({ row }: { row: LineTextRow }) {
  return (
    <span className="flex shrink-0 flex-wrap justify-end gap-1">
      {row.isRead && <Badge variant="secondary" className="text-xs">read here</Badge>}
      {row.isRival && (
        <Badge variant="outline" className="border-fuchsia-500/60 text-xs text-fuchsia-700 dark:text-fuchsia-300">
          conflicts
        </Badge>
      )}
      {row.isDeleted && <Badge variant="outline" className="text-xs text-destructive">deleted</Badge>}
    </span>
  )
}

/** One text of the list: where it is, its title, and a link to it unless it is the one open. */
function LineTextItem({ row }: { row: LineTextRow }) {
  return (
    <li className="flex items-start gap-2" aria-current={row.isShown ? 'true' : undefined}>
      <GitBranch className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1">
        <span className="block">
          {row.isShown ? (
            <span className="font-medium">{row.label} (open)</span>
          ) : (
            <TextLink address={row.opens}>{row.label}</TextLink>
          )}{' '}
          <span className="text-muted-foreground">
            on {row.branch || 'an unnamed branch'}
            {row.fromAncestor ? ' (a branch this one was cut from)' : ''}
          </span>
        </span>
        <span className="block truncate text-muted-foreground" title={row.title}>{row.title}</span>
      </span>
      <LineTextMarks row={row} />
    </li>
  )
}

/**
 * The texts of an entry the selected branch sees (ADR-233, BR-4.7b), in the order the branch chooses among them —
 * the one it reads first: its own edit, the text of the branch it was cut from that the edit replaced, a rival a
 * conflict names, a deletion. Each opens by its address; nothing is shown for an entry with one text.
 */
export function LineTextsList({ detail, shown }: { detail: KnowledgeDetail; shown: ShownText }) {
  const rows = lineTextRows(detail, shown, detail.fqn)
  if (rows.length === 0) return null
  return (
    <details data-testid="line-texts" className="rounded-md border-l-2 border-l-foreground/40 bg-muted/40 px-3 py-2 text-sm">
      <summary className="flex cursor-pointer items-center gap-1.5 font-medium">
        <Layers className="h-4 w-4 shrink-0" />
        This branch sees {rows.length} texts of this entry
      </summary>
      <p className="mt-1 text-muted-foreground">
        Each was written on a branch that reaches this one. The branch reads the first; the rest are what it chose
        among.
      </p>
      <ol className="mt-2 space-y-1.5">
        {rows.map((row) => <LineTextItem key={row.key} row={row} />)}
      </ol>
    </details>
  )
}
