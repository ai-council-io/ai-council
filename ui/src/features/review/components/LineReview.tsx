import type { ReactNode } from 'react'
import { ShowMoreRows } from '@/components/common/ShowMoreRows'
import { Button } from '@/components/ui/button'
import { useIncrementalReveal } from '@/lib/use-incremental-reveal'
import type { PublishedFinding } from '../api/use-publish-review'
import type {
  FindingDismissal,
  ReviewCoverage,
  RuleReach,
  ReviewFinding,
  ReviewState,
} from '../api/use-review-state'
import { countBySeverity, inFeedOrder } from '../lib/feed-order'
import { humanizeCategory, placeLabel } from '../lib/finding-text'
import { shortSha, type ReviewCheck } from '../lib/merge-check'
import { markedBy, splitByMark } from '../lib/not-an-issue'
import type { ReviewBase } from '../lib/review-base'
import { FindingItem, type FindingMarkControls } from './FindingItem'
import { MergeCheck } from './MergeCheck'
import { Notice } from './Notice'
import { SeveritySummary } from './SeveritySummary'

/**
 * What the page may do about "not an issue" marks, decided by the caller (ADR-162).
 * `onMark` and `onRestore` are absent for a viewer without `review:dismiss`.
 */
export interface LineMarks {
  viewerId: string
  /** The fingerprint whose mark or restore is on its way to the server. */
  pending: string | null
  onMark?: (fingerprint: string) => void
  onRestore?: (fingerprint: string) => void
}

/**
 * One change's review, read top to bottom in the order a person decides:
 *
 *     check        can this go?       blocked / out of date / incomplete / passed,
 *                                     with the conditions it rests on and what to do
 *     findings     what exactly?      each OPEN problem by name, where, the code, the fix
 *     not an issue what was set aside? findings a person marked on this change, folded
 *     details      how was it done?   files, rules, base, second pass, commit, model
 *
 * ## What it refuses to do
 *
 * Three of the states this body can be in are absences, and they never read as a
 * result:
 *
 *     rate === null        an em dash, never 0% — the denominator was empty
 *     severity === ''      "ungraded", never `info`, and never sorted lowest
 *     line === null        the file alone, never `path:0`
 *
 * "Review passed" is said only when every condition was met (`lib/merge-check.ts`).
 *
 * ## The look is the app's, all of it
 *
 * This screen was rejected twice for speaking its own vocabulary. The check is the
 * app's tinted strip at a larger size; severity is `severityBadgeClass` and the
 * Quality dots; code is the code browser's highlighter; model text goes through the
 * shared `Markdown`. No CSS of its own.
 */
export function LineReview({
  state,
  check,
  actions,
  published,
  base,
  marks,
}: {
  state: ReviewState | undefined
  /** The answer the page leads with, computed by the caller from what it joined. */
  check: ReviewCheck
  /** What can be done next, drawn at the foot of the check. */
  actions?: ReactNode
  /** Which findings the merge request already holds, once its journal was read. */
  published?: { mergeRequest: number; held: ReadonlyMap<string, PublishedFinding> }
  /** What the review compared against, from the branch listing. */
  base?: ReviewBase
  /** "Not an issue" — who is looking, and what they may do about marks. */
  marks?: LineMarks
}) {
  const findings = state?.findings ?? NO_FINDINGS
  const coverage = state && state.unavailable_reason === '' ? state.coverage : null
  // The one split the check, the counts and the publish plan also read (ADR-162).
  const { open, marked } = splitByMark(findings)
  const earlier = state?.unmatched_dismissals ?? NO_MARKS
  const n = open.length
  // A slice at a time (ADR-169): 4 314 findings drawn at once froze the renderer. The
  // count above the list stays the whole review's; the foot says how much is on screen.
  const reveal = useIncrementalReveal(n, state?.coverage?.reviewed_sha ?? '')

  return (
    <div className="space-y-8">
      <MergeCheck check={check} actions={actions} />

      {n > 0 && (
        <section aria-label="Findings" className="space-y-4">
          <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
            <h3 className="text-sm font-semibold">
              {n} {n === 1 ? 'problem' : 'problems'}
            </h3>
            <SeveritySummary counts={countBySeverity(open)} />
          </div>
          {/* Worst first, and an ungraded finding above the minor grades rather
              than under them — `inFeedOrder` says why. */}
          <ul className="divide-y">
            {inFeedOrder(open).slice(0, reveal.limit).map((finding, i) => (
              <FindingItem
                key={`${finding.fingerprint || finding.rule}:${i}`}
                finding={finding}
                onMergeRequest={onMergeRequest(finding, published)}
                mark={markControls(finding, marks)}
              />
            ))}
          </ul>
          <ShowMoreRows
            shown={Math.min(reveal.limit, n)}
            total={n}
            hidden={reveal.hidden}
            onShowMore={reveal.showMore}
          />
        </section>
      )}

      {marked.length > 0 && (
        <MarkedFindings
          findings={marked}
          render={(finding) => (
            <FindingItem
              finding={finding}
              onMergeRequest={onMergeRequest(finding, published)}
              mark={markControls(finding, marks)}
            />
          )}
        />
      )}

      {earlier.length > 0 && <EarlierMarks marks={earlier} controls={marks} />}

      {coverage && <ReviewDetails coverage={coverage} findings={findings} base={base} />}
    </div>
  )
}

/** Module-level so the identity is stable across renders (React 19's getSnapshot). */
const NO_FINDINGS: ReviewFinding[] = []
const NO_MARKS: FindingDismissal[] = []

/**
 * What one finding row may do about its mark. A finding with no fingerprint can be
 * neither marked nor restored — the mark is keyed by it.
 */
function markControls(
  finding: ReviewFinding,
  marks: LineMarks | undefined,
): FindingMarkControls | undefined {
  if (!marks) return undefined
  const fp = finding.fingerprint
  const { onMark, onRestore } = marks
  return {
    viewerId: marks.viewerId,
    pending: fp !== '' && marks.pending === fp,
    onMark: onMark && fp !== '' && !finding.dismissal ? () => onMark(fp) : undefined,
    onRestore: onRestore && fp !== '' && finding.dismissal ? () => onRestore(fp) : undefined,
  }
}

/**
 * Findings a person set aside on this change — folded, because they no longer ask
 * anything of the reader, and kept, because a mark is a judgement someone may need
 * to take back.
 */
function MarkedFindings({
  findings,
  render,
}: {
  findings: ReviewFinding[]
  render: (finding: ReviewFinding) => ReactNode
}) {
  // Folded, yet in the DOM all the same: sliced like the open list, for the same reason.
  const reveal = useIncrementalReveal(findings.length, '')
  return (
    <section aria-label="Not an issue">
      <details className="rounded-lg border">
        <summary className="cursor-pointer px-4 py-2.5 text-sm">
          <span className="font-semibold">Not an issue ({findings.length})</span>
          <span className="ml-2 text-xs text-muted-foreground">
            Set aside on this change: not counted against merging, not offered for publication.
          </span>
        </summary>
        <ul className="divide-y border-t px-4 py-5">
          {inFeedOrder(findings).slice(0, reveal.limit).map((finding, i) => (
            <FindingKeyed key={`${finding.fingerprint || finding.rule}:${i}`}>
              {render(finding)}
            </FindingKeyed>
          ))}
        </ul>
        <div className="px-4 pb-4">
          <ShowMoreRows
            shown={Math.min(reveal.limit, findings.length)}
            total={findings.length}
            hidden={reveal.hidden}
            onShowMore={reveal.showMore}
          />
        </div>
      </details>
    </section>
  )
}

/** A keyed fragment, so `render` can return the row itself. */
function FindingKeyed({ children }: { children: ReactNode }) {
  return <>{children}</>
}

/**
 * Marks this review does not raise the finding of: the reviewer stopped raising it,
 * or raised it again in other words — a new, unmarked finding above. Named by the
 * words the finding had when it was marked, the only description left of it.
 */
function EarlierMarks({
  marks,
  controls,
}: {
  marks: FindingDismissal[]
  controls: LineMarks | undefined
}) {
  const forget = controls?.onRestore
  return (
    <section aria-label="Earlier marks">
      <Notice>
        <p>Marked not an issue earlier, and not raised by this review:</p>
        <ul className="mt-1.5 space-y-1">
          {marks.map((mark) => (
            <li key={mark.fingerprint} className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span className="font-medium">
                {mark.title || humanizeCategory(mark.category) || 'An unnamed finding'}
              </span>
              {mark.file_path && (
                <span className="font-mono text-xs text-muted-foreground">
                  {placeLabel({ file_path: mark.file_path, line: mark.line })}
                </span>
              )}
              <span className="text-xs text-muted-foreground">
                {markedBy(mark, controls?.viewerId ?? '')}
              </span>
              {forget && (
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-6 px-2 text-xs"
                  disabled={controls?.pending === mark.fingerprint}
                  onClick={() => forget(mark.fingerprint)}
                  title="Remove this mark: it no longer applies to anything this review raises"
                >
                  Forget
                </Button>
              )}
            </li>
          ))}
        </ul>
        <p className="mt-1.5 text-xs text-muted-foreground">
          If the reviewer raised {marks.length === 1 ? 'it' : 'one of them'} again in other words,
          it is listed above as a new finding — mark that one if it is the same problem.
        </p>
      </Notice>
    </section>
  )
}

function onMergeRequest(
  finding: ReviewFinding,
  published: { mergeRequest: number; held: ReadonlyMap<string, PublishedFinding> } | undefined,
): { number: number; note: string } | undefined {
  if (!published || finding.fingerprint === '') return undefined
  const held = published.held.get(finding.fingerprint)
  return held ? { number: published.mergeRequest, note: held.provider_note_id } : undefined
}

/** `—` for an absent share; a percentage only when there was something to divide. */
function Rate({ rate }: { rate: number | null }) {
  if (rate === null) {
    return (
      <span
        className="tabular-nums"
        title="No share to report: nothing was selected for review, so there is no denominator. This is not zero coverage."
      >
        —
      </span>
    )
  }
  return <span className="tabular-nums">{Math.round(rate * 100)}%</span>
}

/**
 * How much of the change was reviewed, as a SENTENCE — the two numbers that change
 * the claim in words, the rest only when not zero.
 */
function CoverageLine({ coverage }: { coverage: ReviewCoverage }) {
  const reviewed = coverage.checked + coverage.reused
  const extras: string[] = []
  if (coverage.reused > 0) extras.push(`${coverage.reused} reused from an earlier review`)
  if (coverage.waived > 0) extras.push(`${coverage.waived} waived`)
  return (
    <span>
      <span className="tabular-nums">{reviewed}</span> of{' '}
      <span className="tabular-nums">{coverage.selected}</span> changed{' '}
      {coverage.selected === 1 ? 'file' : 'files'} reviewed
      {extras.length > 0 && <> ({extras.join(', ')})</>}, <Rate rate={coverage.rate} /> covered
    </span>
  )
}

/**
 * Which commit was judged and by which model — or that the review did not record it.
 *
 * And, when the model gateway said ANOTHER model answered (ADR-166), which one and for
 * how many files: the merge check fails a row for it, and this is where the count behind
 * that row is read. Silent when the chosen model answered or nobody named one — unknown
 * is not a mismatch.
 */
function Provenance({ coverage }: { coverage: ReviewCoverage }) {
  const { reviewed_sha: sha, reviewer_model: model } = coverage
  // Where the judged change starts, and the merge it was judged as (ADR-169). Only with a
  // head to end the range at: a start without an end names no range.
  const from = sha ? (coverage.reviewed_from_sha ?? '') : ''
  const merged = sha ? (coverage.merged_in_sha ?? '') : ''
  const others = Object.entries(coverage.answered_by ?? {})
    .filter(([answered]) => model && answered !== model)
    .sort(([a], [b]) => a.localeCompare(b))
  if (!sha && !model) return <p>Which commit and which model reviewed this: not recorded.</p>
  return (
    <>
      <p>
        Reviewed
        {sha &&
          (from ? (
            <>
              {' '}
              <span className="font-mono">
                {shortSha(from)}..{shortSha(sha)}
              </span>
            </>
          ) : (
            <>
              {' '}
              at <span className="font-mono">{shortSha(sha)}</span>
            </>
          ))}
        {model && (
          <>
            {' '}
            by <span className="font-mono">{model}</span>
          </>
        )}
        {merged && (
          <>
            , as merged in <span className="font-mono">{shortSha(merged)}</span>
          </>
        )}
        {!model && '; the model was not recorded'}
        {!sha && ' — the commit was not recorded'}.
      </p>
      {others.length > 0 && (
        <p>
          The model gateway said{' '}
          {others.map(([answered, files], i) => (
            <span key={answered}>
              {i > 0 && (i === others.length - 1 ? ' and ' : ', ')}
              <span className="font-mono">{answered}</span> answered for{' '}
              <span className="tabular-nums">{files}</span> {files === 1 ? 'file' : 'files'}
            </span>
          ))}
          , not <span className="font-mono">{model}</span>.
        </p>
      )}
    </>
  )
}

/**
 * What the review had to judge AGAINST, said when it is not the ordinary case.
 *
 * Silent on `null` (the run did not record it) and silent when every file had
 * rules. One PARAGRAPH per note, never joined: three independent counts over the
 * same files, and a number placed right after another's sentence is read as a
 * share of it (measured 2026-09-09: "…could not be read for 1717 units. 11 are
 * new…" read as "11 of those 1717").
 */
function RuleReachNote({ reach, selected }: { reach: RuleReach | null; selected: number }) {
  if (!reach) return null
  const files = (n: number) => (n === 1 ? 'file' : 'files')
  const notes: string[] = []
  if (reach.without_rules > 0 && reach.with_rules > 0) {
    const n = reach.without_rules
    notes.push(
      `${n} of ${selected} ${files(selected)} had no rule that applies to ${n === 1 ? 'it' : 'them'}.`,
    )
  }
  if (reach.unknown > 0) {
    // A fault, kept apart from the configuration above: "nobody wrote rules for
    // this" and "we failed to ask" send the reader to different places.
    notes.push(`The rules could not be read for ${reach.unknown} ${files(reach.unknown)}.`)
  }
  if (reach.entity_rules_could_not_bind > 0) {
    // Files new to the analysed code: a rule attached to existing code cannot reach
    // them yet, however many the project has written. On the supplied-diff roads
    // (I4/I5) this count is a structural zero — knowledge/note/4c777d11bbd14c15874431bd68c9c265.
    const n = reach.entity_rules_could_not_bind
    notes.push(
      `${n} of ${selected} ${files(selected)} ${n === 1 ? 'is' : 'are'} new on this branch, so `
      + `rules attached to existing code could not apply to ${n === 1 ? 'it' : 'them'} yet.`,
    )
  }
  if (notes.length === 0) return null
  return (
    <>
      {notes.map((note) => (
        <p key={note}>{note}</p>
      ))}
    </>
  )
}

/**
 * Why the files this run did not reuse were reviewed again (ADR-170) — the question the
 * "reused from an earlier review" count above raises. One line per reason, commonest first,
 * each the planner's own sentence: a single sentence joining them would read as one cause.
 *
 * Silent only when every file was reused. A review stored before the reasons were recorded
 * says so instead: silence there would claim nothing needed explaining, which the counts deny.
 */
function RecheckNote({ coverage }: { coverage: ReviewCoverage }) {
  const unreused = coverage.selected - coverage.reused
  const files = (n: number) => (n === 1 ? 'file' : 'files')
  const reasons = Object.entries(coverage.rechecked_because ?? {}).sort(
    ([a, m], [b, n]) => n - m || a.localeCompare(b),
  )
  if (reasons.length === 0) {
    if (unreused <= 0) return null
    return (
      <p data-testid="review-rechecked">
        Why <span className="tabular-nums">{unreused}</span> {files(unreused)}{' '}
        {unreused === 1 ? 'was' : 'were'} not reused was not recorded for this review.
      </p>
    )
  }
  return (
    <>
      {reasons.map(([reason, n]) => (
        <p key={reason} data-testid="review-rechecked">
          <span className="tabular-nums">{n}</span> {files(n)} not reused: {reason}.
        </p>
      ))}
    </>
  )
}

/**
 * Why files went unchecked. A reason key is USUALLY a coined snake_case token and
 * reads better opened out; sometimes it is a whole sentence from something that
 * failed, and opening underscores there would destroy the identifier the reader has
 * to search for — so the substitution applies to a bare token only.
 */
const SNAKE_TOKEN = /^[a-z0-9]+(?:_[a-z0-9]+)*$/
function Reasons({ reasons }: { reasons: Record<string, number> }) {
  const entries = Object.entries(reasons)
  if (entries.length === 0) return null
  return (
    <p data-testid="review-reasons">
      Not checked:{' '}
      {entries.map(([reason, n], i) => (
        <span key={reason}>
          {i > 0 && ', '}
          <span className="tabular-nums">{n}</span>{' '}
          {SNAKE_TOKEN.test(reason) ? reason.replaceAll('_', ' ') : reason}
        </span>
      ))}
    </p>
  )
}

/**
 * Whether a second pass re-checked the findings — stamped per finding, because a
 * branch shows findings of several runs side by side.
 */
function SecondPassNote({ findings }: { findings: ReviewFinding[] }) {
  if (findings.length === 0) return null
  const checked = findings.filter((f) => f.second_pass === 'performed').length
  if (checked === findings.length) {
    return <p>A second pass re-checked every finding.</p>
  }
  if (checked === 0) return <p>No finding was re-checked by a second pass.</p>
  return (
    <p>
      A second pass re-checked {checked} of {findings.length} findings.
    </p>
  )
}

/**
 * What the verdict was measured AGAINST.
 *
 * **What this does NOT say.** It reports the parent the branch LISTING carries
 * now, not the base the run actually used — no run records its base where a reader
 * can reach it. The dashed rule on a guess is the branches screen's mark for the
 * same meaning, reused so one mark keeps one meaning.
 */
export function ReviewBaseNote({ base }: { base: ReviewBase }) {
  if (base.kind === 'root') {
    return <p>No base to compare against — this branch is a root.</p>
  }
  if (base.kind === 'unknown') {
    // Never silence: saying nothing reads as "recorded", the one thing it is not.
    return <p>Base unknown — {base.why}.</p>
  }
  if (base.kind === 'recorded') {
    return (
      <p>
        Compared with <span className="font-mono">{base.name}</span>, the recorded base of this
        branch.
      </p>
    )
  }
  return (
    <p className="border-l border-dashed pl-2">
      Compared with <span className="font-mono">{base.name}</span> — a guessed base: nothing in
      git records where a branch was cut from.
    </p>
  )
}

/**
 * How the review was done: how much was looked at, what it was looked at FOR, what
 * was skipped, what it was compared against, which commit and model. Folded away:
 * the check above already says what of this changes the answer.
 */
function ReviewDetails({
  coverage,
  findings,
  base,
}: {
  coverage: ReviewCoverage
  findings: ReviewFinding[]
  base?: ReviewBase
}) {
  return (
    <details className="border-t pt-3 text-xs text-muted-foreground">
      <summary className="cursor-pointer">
        How this review was done — <CoverageLine coverage={coverage} />
      </summary>
      <div className="mt-2 space-y-1 pl-3">
        <RecheckNote coverage={coverage} />
        <Provenance coverage={coverage} />
        <RuleReachNote reach={coverage.rule_reach} selected={coverage.selected} />
        <Reasons reasons={coverage.reasons} />
        <SecondPassNote findings={findings} />
        {base && <ReviewBaseNote base={base} />}
      </div>
    </details>
  )
}
