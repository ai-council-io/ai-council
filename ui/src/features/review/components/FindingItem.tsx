import { useEffect, useState } from 'react'
import { Check, CircleSlash, Copy, Undo2 } from 'lucide-react'
import { toast } from 'sonner'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Markdown } from '@/components/common/Markdown'
import { SyntaxHighlight } from '@/components/common/SyntaxHighlight'
import { languageOfPath } from '@/components/common/syntax-language'
import { severityBadgeClass } from '@/features/quality/lib/source-display'
import { cn } from '@/lib/utils'
import type { CodeExcerpt, ReviewFinding, ReviewPlace } from '../api/use-review-state'
import { findingAsText, findingTitle, humanizeCategory, placeLabel } from '../lib/finding-text'
import { markedBy } from '../lib/not-an-issue'

/**
 * One finding, in the order a person fixes it: what is wrong (its name), where, the
 * code, what the reviewer said, how to fix it — and, one click away, why.
 *
 * ## The code comes before the prose
 *
 * The excerpt is the code the finding was placed on, on the commit that was
 * reviewed (ADR-160): new-side lines of the hunk the reviewer quoted, the quoted
 * ones marked. A finding stored before excerpts were kept shows none — never the
 * file as it is now, which may be other code.
 *
 * ## "Not an issue" (ADR-162)
 *
 * A viewer holding `review:dismiss` can set an open finding aside on this change, and
 * take a mark back. A marked finding says who marked it and when. The buttons are
 * the server's word: `pending` keeps one busy while its request is in flight, and a
 * finding without a fingerprint offers none — the mark is keyed by it.
 *
 * ## What it does NOT do
 *
 * It does not link to the line on the forge: nothing the page reads says which
 * forge URL a line has at the reviewed commit.
 */
/**
 * The PROJECT rule a finding breaks, when review-service resolved the reviewer's naming of one
 * against the rules its call was given (defect b23c7fb8). Nothing when none was named.
 */
function ViolatedRule({ name }: { readonly name?: string }) {
  if (!name) return null
  return (
    <p data-testid="finding-rule" className="text-xs text-muted-foreground">
      Breaks the project rule <span className="font-medium text-foreground">«{name}»</span>
    </p>
  )
}

export function FindingItem({
  finding,
  onMergeRequest,
  mark,
}: {
  finding: ReviewFinding
  onMergeRequest?: { number: number; note: string }
  mark?: FindingMarkControls
}) {
  const [first, ...rest] = finding.places
  const title = findingTitle(finding)
  // The topic is worth a word only when the title is the reviewer's own; otherwise
  // the title already IS the topic.
  const topic = finding.title.trim() ? humanizeCategory(finding.category || finding.rule) : ''
  return (
    <li className="space-y-3 py-5 first:pt-0 last:pb-0" data-testid="review-finding">
      {/* Wraps on a narrow panel: the title claims its width first (basis-48), and the
          actions take their own line when both do not fit — at 390 px a one-line header
          left the title a column 30 px wide, one word per line. */}
      <div className="flex flex-wrap items-start gap-x-3 gap-y-1">
        <SeverityBadge severity={finding.severity} />
        <div className="min-w-0 flex-1 basis-48 space-y-1">
          <h4 className="text-sm font-semibold leading-snug">{title}</h4>
          <ViolatedRule name={finding.violates_name} />
          <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
            {first && <Place place={first} />}
            {topic && <span>{topic}</span>}
            {onMergeRequest && (
              <span
                className="flex items-center gap-1 text-emerald-700 dark:text-emerald-400"
                title={`Published in note ${onMergeRequest.note}`}
              >
                <Check className="h-3 w-3" />
                On !{onMergeRequest.number}
              </span>
            )}
            {finding.dismissal && (
              <span className="flex items-center gap-1">
                <CircleSlash className="h-3 w-3 shrink-0" />
                <span>{markedBy(finding.dismissal, mark?.viewerId ?? '')}</span>
              </span>
            )}
          </div>
        </div>
        <div className="ml-auto flex shrink-0 items-center">
          {mark && <MarkButton finding={finding} mark={mark} />}
          <CopyFinding finding={finding} />
        </div>
      </div>

      {finding.excerpt && first && <FindingCode excerpt={finding.excerpt} path={first.file_path} />}
      {finding.places.length === 0 && <NoPlaces because={finding.not_on_a_line_because} />}

      <Markdown content={finding.judgement} />

      {finding.suggestion && (
        <div
          data-testid="finding-suggestion"
          className="rounded-md border bg-muted/30 px-3 py-2"
        >
          <p className="text-xs font-medium text-muted-foreground">How to fix</p>
          <Markdown content={finding.suggestion} />
        </div>
      )}

      {finding.reasoning && (
        <details>
          <summary className="cursor-pointer text-xs text-muted-foreground">Why this matters</summary>
          <div data-testid="finding-reasoning" className="mt-1 text-muted-foreground">
            <Markdown content={finding.reasoning} />
          </div>
        </details>
      )}

      {rest.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Also at{' '}
          {rest.map((place, i) => (
            <span key={`${place.file_path}:${place.line ?? 'n'}:${i}`}>
              {i > 0 && ', '}
              <Place place={place} />
            </span>
          ))}
        </p>
      )}
    </li>
  )
}

/** What a finding row may do about its "not an issue" mark, decided by the caller. */
export interface FindingMarkControls {
  /** The signed-in viewer — a mark of theirs reads "you". */
  viewerId: string
  /** Absent without `review:dismiss`, on a marked finding, and on one with no fingerprint. */
  onMark?: () => void
  /** Absent without `review:dismiss` and on an open finding. */
  onRestore?: () => void
  /** This finding's mark or restore is on its way to the server. */
  pending: boolean
}

/** "Not an issue" on an open finding, "Restore" on a marked one — or nothing. */
function MarkButton({ finding, mark }: { finding: ReviewFinding; mark: FindingMarkControls }) {
  const restoring = finding.dismissal !== null
  const act = restoring ? mark.onRestore : mark.onMark
  if (!act) return null
  const Icon = restoring ? Undo2 : CircleSlash
  const idle = restoring ? 'Restore' : 'Not an issue'
  const busy = restoring ? 'Restoring…' : 'Marking…'
  return (
    <Button
      variant="ghost"
      size="sm"
      className="h-7 shrink-0 gap-1 px-2 text-xs text-muted-foreground"
      onClick={act}
      disabled={mark.pending}
      title={
        restoring
          ? 'Count this finding again on this change'
          : 'Set this finding aside on this change: it stops counting against merging and is not offered for publication'
      }
    >
      <Icon className="h-3.5 w-3.5" />
      {mark.pending ? busy : idle}
    </Button>
  )
}

/**
 * The code the finding was placed on, the quoted lines marked and the lines the
 * change added signed with `+`. Scrolls sideways inside itself; the page does not.
 */
function FindingCode({ excerpt, path }: { excerpt: CodeExcerpt; path: string }) {
  const code = excerpt.lines.map((line) => line.text).join('\n')
  const added = new Set(
    excerpt.lines.flatMap((line, i) => (line.added ? [excerpt.start_line + i] : [])),
  )
  const omitted = excerpt.omitted
  return (
    <figure
      className="overflow-hidden rounded-md border"
      data-testid="finding-code"
      aria-label={`Code at ${path}`}
    >
      <SyntaxHighlight
        code={code}
        // A file the language table does not know is shown as plain text, not
        // coloured as the code browser's default language.
        language={languageOfPath(path) ?? 'text'}
        startLine={excerpt.start_line}
        focus={{ first: excerpt.focus_first, last: excerpt.focus_last }}
        added={added}
      />
      {omitted > 0 && (
        <figcaption className="border-t px-3 py-1 text-xs text-muted-foreground">
          {omitted} more quoted {omitted === 1 ? 'line' : 'lines'} not shown
        </figcaption>
      )}
    </figure>
  )
}

/** `path:line`, or the file alone when no line was recorded — never `path:0`. */
function Place({ place }: { place: ReviewPlace }) {
  return <span className="font-mono text-xs">{placeLabel(place)}</span>
}

/**
 * Why a finding shows no place — the review's own sentence for its cause (ADR-171), never
 * one this page composes. A quote on the removed side (probably right) and a quote found
 * nowhere (probably wrong) say opposite things, and a sentence of the page's own said
 * neither: it once read "the files no longer differ from the base" for all of them.
 */
function NoPlaces({ because }: { because: string }) {
  return (
    <p data-testid="finding-no-place" className="text-xs text-muted-foreground">
      {because
        ? `Points at no line: ${because}.`
        : 'Points at no line, and the review did not say why.'}
    </p>
  )
}

/**
 * The grade is a Quality severity badge. An ungraded finding gets an outline badge
 * reading `ungraded`, never `info`.
 */
function SeverityBadge({ severity }: { severity: string }) {
  if (severity === '') {
    return (
      <Badge
        variant="outline"
        className="mt-0.5 shrink-0 text-[10px] font-normal italic"
        title="The model returned no severity for this finding. Ungraded is not the lowest grade — it means nobody graded it."
      >
        ungraded
      </Badge>
    )
  }
  return (
    <Badge className={cn('mt-0.5 shrink-0 text-[10px] font-normal', severityBadgeClass(severity))}>
      {severity}
    </Badge>
  )
}

/**
 * Copy the finding as plain text — its name, where, what, how to fix — for an
 * editor, a ticket or a coding agent. A browser that refuses the clipboard says so;
 * a button that silently does nothing reads as copied.
 */
function CopyFinding({ finding }: { finding: ReviewFinding }) {
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return
    const timer = setTimeout(() => setCopied(false), 2000)
    return () => clearTimeout(timer)
  }, [copied])

  const copy = () => {
    if (!navigator.clipboard) {
      toast.error('Could not copy: this page has no clipboard access (it needs HTTPS or localhost).')
      return
    }
    navigator.clipboard.writeText(findingAsText(finding)).then(
      () => setCopied(true),
      () => toast.error('Could not copy: the browser refused the clipboard.'),
    )
  }

  return (
    <Button
      variant="ghost"
      size="sm"
      className="h-7 shrink-0 gap-1 px-2 text-xs text-muted-foreground"
      onClick={copy}
      title="Copy this finding: its name, where, what, and how to fix"
    >
      {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
      {copied ? 'Copied' : 'Copy'}
    </Button>
  )
}
