import { languageOfPath } from '@/components/common/syntax-language'
import type { CodeExcerpt, ReviewFinding } from '../api/use-review-state'
import { findingTitle } from './finding-text'
import { shortSha } from './merge-check'

/**
 * The text a review's findings are published to a merge request as: one comment
 * per finding that can hang on its line, and one note for the rest (ADR-162).
 *
 * ## The preview IS the payload, and that is why this is one function
 *
 * `POST /projects/{id}/review-comments` takes the comment BODY from its caller
 * rather than composing it. The reason is written at that route: if the gateway
 * re-rendered the finding, the preview would be a SECOND rendering of the same
 * data, and the two could drift — a reviewer approves one paragraph and their
 * colleagues read another. So this module produces exactly one string, the
 * screen shows it, and the same string is sent. There is no second renderer to
 * disagree with, by construction.
 *
 * A test asserts that identity by driving the control rather than by comparing
 * two calls of this function: two calls agree even when the component sends
 * something else entirely.
 *
 * ## What this does NOT do
 *
 * **It does not choose WHERE a line comment goes.** It writes the words; the
 * file and the line are taken by review-service from the STORED review, never
 * from this page, so a stale page cannot put a comment on the wrong line. Which
 * findings can go on a line at all is the review's own answer
 * (`not_on_a_line_because`), read by `publish-plan.ts` — not a rule restated
 * here. A finding that stays in the note carries that answer beside it, so the
 * person approving the text sees why it is not on its line.
 *
 * **It does not decide whether publishing is allowed.** Whether the run was
 * filtered — the second pass — is not part of the stored line state this screen
 * reads, so this module cannot mention it and the control asks for an explicit
 * confirmation instead. When the stored state carries that fact, the sentence
 * belongs here, in the text the reader approves.
 *
 * **It names the commit and the model only as the stored review recorded them**
 * (ADR-160, `Coverage.reviewed_sha` / `reviewer_model`). A review stored before
 * they were kept says so in the text — printing the DEFAULT model and calling it
 * the one that ran would be a claim the page cannot support, in a comment other
 * people will answer months later.
 */

/** Which commit the review judged and which model judged it — each EMPTY when not recorded. */
export interface ReviewProvenance {
  reviewedSha: string
  reviewerModel: string
}

/** Everything the note needs about the line it is judging. */
export interface ReviewCommentSubject {
  branch: string
  /** The findings the NOTE carries — not the ones going on their lines. */
  findings: ReviewFinding[]
  provenance: ReviewProvenance
  /** Why each finding in the note is not on its line, by fingerprint. */
  notOnLine?: ReadonlyMap<string, string>
  /** How many findings of the same publication go as comments on their lines. */
  onLines?: number
}

/** One finding, going as a comment on its own line. */
export interface LineCommentSubject {
  branch: string
  finding: ReviewFinding
  provenance: ReviewProvenance
}

function severityLabel(finding: ReviewFinding): string {
  // EMPTY means ungraded, and it is not `info`: folding them would bury a
  // finding nobody graded among the trivial ones. The reader sees the
  // difference as words, since this text has no colour to use.
  return finding.severity ? finding.severity : 'ungraded'
}

function placeLabel(finding: ReviewFinding): string {
  if (finding.places.length > 0) {
    return finding.places
      .map((p) => (p.line === null ? p.file_path : `${p.file_path}:${p.line}`))
      .join(', ')
  }
  // WHY it has none is the review's answer, printed once beside the finding as "Not on
  // its line: …" (`notOnLine`). This label composes no cause of its own: it once read
  // "place lost — the file no longer differs from the base" for every such finding, a
  // cause none of them had (ADR-171).
  return 'no place'
}

/**
 * Render one finding as a section of the comment.
 *
 * Every field the model produced that reaches the browser is printed. Four of
 * them (`category`, `severity`, `suggestion`, `reasoning`) died between
 * `RawFinding` and the screen until 2026-09-10; dropping any of them here would
 * publish a judgement with no "because", which is the shape that makes a review
 * comment unanswerable.
 */
function renderFinding(finding: ReviewFinding, index: number, why: string): string {
  const lines = [headLine(finding, `${index + 1}. `), '', `_${placeLabel(finding)}_`]
  // Beside the finding it explains, not in a footer: a reason fifty lines away
  // from its finding is a reason nobody connects to it.
  if (why) lines.push('', `_Not on its line: ${why}._`)
  const code = finding.excerpt && finding.places[0]
    ? quotedCode(finding.excerpt, finding.places[0].file_path)
    : ''
  if (code) lines.push('', code)
  lines.push(...argument(finding))
  return lines.join('\n')
}

/** The finding's name, its grade and its topic — the line a reader scans. */
function headLine(finding: ReviewFinding, prefix: string): string {
  return [
    `**${prefix}${findingTitle(finding) || 'Finding'}**`,
    `\`${severityLabel(finding)}\``,
    finding.category ? `\`${finding.category}\`` : '',
  ]
    .filter(Boolean)
    .join(' · ')
}

/** What is wrong, what to do, and why — each paragraph only when the model said it. */
function argument(finding: ReviewFinding): string[] {
  const lines = ['', finding.judgement]
  if (finding.suggestion) lines.push('', `**Suggestion.** ${finding.suggestion}`)
  if (finding.reasoning) lines.push('', `**Why.** ${finding.reasoning}`)
  return lines
}

/**
 * The lines the finding is ABOUT, fenced in the file's language. Only the quoted
 * ones: the context around them is the screen's, and a forge note has no way to
 * mark which lines of a longer block the finding means.
 *
 * The fence is longer than any run of backticks inside the code, or code that
 * itself holds a fence would close this one early and spill into the prose.
 */
function quotedCode(excerpt: CodeExcerpt, path: string): string {
  const quoted = excerpt.lines
    .filter((_, i) => {
      const line = excerpt.start_line + i
      return line >= excerpt.focus_first && line <= excerpt.focus_last
    })
    .map((line) => line.text)
  if (quoted.length === 0) return ''
  const body = quoted.join('\n')
  const longestRun = Math.max(0, ...(body.match(/`+/g) ?? []).map((run) => run.length))
  const fence = '`'.repeat(Math.max(3, longestRun + 1))
  const block = `${fence}${languageOfPath(path) ?? ''}\n${body}\n${fence}`
  const n = excerpt.omitted
  return n > 0 ? `${block}\n_… ${n} more quoted ${n === 1 ? 'line' : 'lines'}._` : block
}

/** Which commit and model the review stands behind, or what of that was not recorded. */
function provenanceSentence({ reviewedSha, reviewerModel }: ReviewProvenance): string {
  if (reviewedSha && reviewerModel) {
    return `Reviewed at \`${shortSha(reviewedSha)}\` by ${reviewerModel}.`
  }
  if (reviewerModel) return `Reviewed by ${reviewerModel}; the commit was not recorded.`
  if (reviewedSha) return `Reviewed at \`${shortSha(reviewedSha)}\`; the model was not recorded.`
  return 'Which commit and which model reviewed this was not recorded.'
}

/**
 * The note: every finding that does not go on its line. Empty string when there is
 * nothing for it to carry — the caller must branch on that rather than sending it:
 * `CreateMRNote` refuses an empty body, and "we tried to publish nothing" is a
 * better thing for a person to read than the forge's own complaint about a missing
 * parameter.
 */
export function composeReviewComment(subject: ReviewCommentSubject): string {
  if (subject.findings.length === 0) return ''

  const count = subject.findings.length
  const onLines = subject.onLines ?? 0
  // The note is read beside the line comments of the same publication, so it says
  // they exist; a reader who sees three findings here and five on the review
  // should not have to guess where the other two went.
  const elsewhere = onLines === 0
    ? ''
    : `; ${onLines} more ${onLines === 1 ? 'is a comment on its line' : 'are comments on their lines'}`
  const header =
    `**AI Council review** — ${count} ` +
    `${count === 1 ? 'finding' : 'findings'} on \`${subject.branch}\`${elsewhere}`

  // Said outright, including when it was NOT recorded. The same branch judged by
  // two models, or at two commits, is two different reviews, and a reader
  // answering this comment in three months needs to know which one it is.
  const provenance = `_${provenanceSentence(subject.provenance)}_`
  const why = (f: ReviewFinding) => subject.notOnLine?.get(f.fingerprint) ?? ''

  return [
    header,
    '',
    provenance,
    '',
    '---',
    '',
    subject.findings.map((f, i) => renderFinding(f, i, why(f))).join('\n\n---\n\n'),
  ].join('\n')
}

/**
 * One finding as a comment on the line it is about.
 *
 * It names no place and quotes no code: the forge draws the comment under that very
 * line, so either would repeat what the reader is looking at. It does name the
 * lines when the finding spans more than the one it hangs on — the forge shows one
 * line, and "this" would otherwise mean only that one. And it says which review it
 * is, since a line comment is read on its own, far from the note.
 */
export function composeLineComment({ branch, finding, provenance }: LineCommentSubject): string {
  const lines = [headLine(finding, '')]
  const span = spannedLines(finding.excerpt)
  if (span) lines.push('', `_${span}._`)
  lines.push(...argument(finding))
  const said = provenanceSentence(provenance)
  lines.push(
    '',
    `_AI Council review of \`${branch}\` — ${said.charAt(0).toLowerCase()}${said.slice(1)}_`,
  )
  return lines.join('\n')
}

/**
 * "Lines 5–8" when the quote runs over several lines; empty for one. The quoted
 * lines past what was kept still belong to the range — `omitted` counts them, and
 * they are consecutive after `focus_last`.
 */
function spannedLines(excerpt: CodeExcerpt | null): string {
  if (!excerpt) return ''
  const last = excerpt.focus_last + excerpt.omitted
  return last > excerpt.focus_first ? `Lines ${excerpt.focus_first}–${last}` : ''
}
