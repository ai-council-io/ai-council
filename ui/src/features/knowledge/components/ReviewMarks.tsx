import { Link } from 'react-router'
import { AlertTriangle, CircleDashed, Link2, Ruler } from 'lucide-react'

import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'
import type { ReviewClaim } from '@/types/api'
import { entryHref } from '../lib/entry-link'
import { EARLIER_TEXT, projectOf, reviewBadges, reviewMarks, saysEarlierText, type ReviewMark } from '../lib/review-marks'

/**
 * Everything knowledge review marked on an entry on the reader's line (KR-41, KR-42), above the body
 * with the entry's other caveats: the label a code check left (outdated, the code diverging, held on
 * other code, not fully compared, measured), the entries superseding or disputing it, the entries it
 * supersedes — the marks an agent is told, in the page's words. Orange for what to trust less, neutral
 * for the rest.
 *
 * A mark is read, not judged here (KR-32). Each headline stays visible while its explanation can fold.
 */
export function ReviewMarksNotice({ claim }: { claim: ReviewClaim | null | undefined }) {
  const marks = reviewMarks(claim)
  if (marks.length === 0) return null
  return (
    <div className="space-y-2" data-testid="review-marks">
      {marks.map((m) => (
        <MarkRow key={m.id} mark={m} />
      ))}
      {saysEarlierText(claim) && <p className="text-xs text-muted-foreground">{EARLIER_TEXT}</p>}
      <p className="sr-only">Found by knowledge review.</p>
    </div>
  )
}

function MarkIcon({ mark }: { mark: ReviewMark }) {
  const className = 'mt-0.5 h-3.5 w-3.5 shrink-0'
  if (mark.tone === 'warning') return <AlertTriangle className={className} />
  if (mark.key === 'supersedes') return <Link2 className={className} />
  return mark.labelKind === 'measured' ? <Ruler className={className} /> : <CircleDashed className={className} />
}

function MarkRow({ mark }: { mark: ReviewMark }) {
  const warning = mark.tone === 'warning'
  return (
    <div
      data-mark={mark.key}
      data-tone={mark.tone}
      className={cn(
        'rounded-md border-l-2 px-3 py-2 text-sm',
        warning ? 'border-l-orange-500 bg-orange-500/5' : 'border-l-foreground/40 bg-muted/40',
      )}
    >
      <p className={cn('flex items-start gap-1.5 font-medium', warning && 'text-orange-700 dark:text-orange-300')}>
        <MarkIcon mark={mark} />
        <span className="min-w-0 [overflow-wrap:anywhere]">
          <MarkHead mark={mark} />
        </span>
      </p>
      <MarkExplanation lines={mark.lines} />
    </div>
  )
}

function MarkExplanation({ lines }: { lines: ReviewMark['lines'] }) {
  if (!lines.length) return null
  return (
    <details className="mt-1">
      <summary className="w-fit cursor-pointer rounded-sm text-xs font-medium focus-visible:outline-2 focus-visible:outline-ring">
        Review details
      </summary>
      {lines.map((line) => (
        <p key={line} className="mt-1 text-muted-foreground [overflow-wrap:anywhere]">{line}</p>
      ))}
    </details>
  )
}

function MarkHead({ mark }: { mark: ReviewMark }) {
  if (!mark.other) return <>{mark.head}</>
  const { relation, before, after } = mark.other
  const name = relation.title || relation.fqn
  const project = projectOf(relation.fqn)
  return (
    <>
      {before}
      {project ? (
        <Link to={entryHref(project, relation.fqn)} className="underline underline-offset-2 hover:text-foreground">
          {name}
        </Link>
      ) : (
        name
      )}
      {after}
    </>
  )
}

/** What a screen that names entries by title says when it could not read their marks (KR-47): one line,
 * so a failed read is never drawn as "review marked nothing here". Nothing while the marks were read. */
export function ReviewMarksUnread({ unread, className }: { unread: boolean; className?: string }) {
  if (!unread) return null
  return (
    <p data-testid="review-marks-unread" className={cn('text-xs text-muted-foreground', className)}>
      Review marks could not be read — titles are shown without them.
    </p>
  )
}

/** The listing's badges for what review marked, each titled with the mark it stands for. */
export function ReviewMarkBadges({ claim }: { claim: ReviewClaim | null | undefined }) {
  return (
    <>
      {reviewBadges(claim).map((b) => (
        <Badge
          key={b.id}
          variant="outline"
          className={cn(
            'gap-1',
            b.tone === 'warning'
              ? 'border-orange-500/60 bg-orange-500/10 text-orange-700 dark:text-orange-300'
              : 'border-foreground/40 text-muted-foreground',
          )}
          title={b.title}
        >
          {b.tone === 'warning' ? <AlertTriangle className="h-3 w-3" /> : <CircleDashed className="h-3 w-3" />}
          {b.text}
        </Badge>
      ))}
    </>
  )
}
