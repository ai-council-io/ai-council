import type { ReviewClaim, ReviewLabel, ReviewRelation } from '@/types/api'

/**
 * What knowledge review marked on an entry, as a person reads it beside the entry (KR-41, KR-42): the
 * same marks, in the same order, as mcp-server's `formatters.review_marks` tells an agent — the label
 * a code check left, the entries superseding it, the entries disputing it, the entries it supersedes —
 * in the page's words: "this branch" where the agent reads "your code", a link where it reads an address.
 *
 * What it does not do: say anything of an entry review found to hold (no mark, as for the agent); judge
 * or reword the reviewer's words (they are printed whole, or not at all); draw `standing = archived` —
 * no verdict archives since KC-D7, and the stand holds no such position (KR-42, 2026-11-12).
 */
export type MarkTone = 'warning' | 'neutral'

/** One mark: its head, the other entry the head names (drawn as a link), and the lines under it. */
export interface ReviewMark {
  key: 'label' | 'superseded_by' | 'disputed_by' | 'supersedes'
  id: string
  /** For the label's mark: the label's kind. */
  labelKind?: string
  tone: MarkTone
  /** The head as plain text — what a badge's title says. */
  head: string
  /** A relation's head is `before` + the other entry's name + `after`. */
  other?: { relation: ReviewRelation; before: string; after: string }
  lines: string[]
}

/** The listing's badge for an entry knowledge review found superseded (KR-41): mcp-server's
 * `[SUPERSEDED, WHOLE OR PART]`, in this listing's own case. */
export const SUPERSEDED_BADGE = 'superseded, whole or part'

export const EARLIER_TEXT = 'Review read an earlier version of this entry; it was edited since.'

const OTHER_CODE = "Found on other code than this branch's — read the code."
const OLDER_CODE = 'The code checked is older than the entry, which may describe work not committed then.'

/** Label kinds that mark nothing — an entry review found to hold, or never checked on code. */
const SILENT = new Set(['', 'verified_on_code', 'not_checked_on_code', 'superseded', 'not_yet_verified'])

/** The marks on a claim, in the agent's order. */
export function reviewMarks(claim: ReviewClaim | null | undefined): ReviewMark[] {
  if (!claim) return []
  const said = labelMark(claim)
  return [
    ...(said ? [said] : []),
    ...rows(claim.replaced_by).map((r) => relationMark(r, SUPERSEDED_BY)),
    ...rows(claim.disputes).map((r) => relationMark(r, DISPUTED_BY)),
    ...rows(claim.replaces).map((r) => relationMark(r, SUPERSEDES)),
  ]
}

/** Whether the block closes with the caveat that review read an earlier text — only beside a mark. */
export function saysEarlierText(claim: ReviewClaim | null | undefined): boolean {
  return claim?.label?.of_earlier_text === true && reviewMarks(claim).length > 0
}

function rows(relations: ReviewRelation[] | undefined): ReviewRelation[] {
  return (relations ?? []).filter((r) => r.fqn)
}

/** How a relation's mark is told: its head before the other entry's name, and what an unworded row
 * says instead of the reviewer's words ('' — the head simply ends). */
interface RelationSaying {
  key: ReviewMark['key']
  tone: MarkTone
  before: string
  unworded: string
  /** Whether the head names the commit the relation stands since. */
  since: boolean
}

const SUPERSEDED_BY: RelationSaying = {
  key: 'superseded_by', tone: 'warning', before: 'Superseded by ', unworded: 'Read that one before relying on this.', since: false,
}
const DISPUTED_BY: RelationSaying = {
  key: 'disputed_by', tone: 'warning', before: 'Disputed by ', unworded: 'Read both before relying on either.', since: false,
}
const SUPERSEDES: RelationSaying = { key: 'supersedes', tone: 'neutral', before: 'Supersedes ', unworded: '', since: true }

function relationMark(relation: ReviewRelation, saying: RelationSaying): ReviewMark {
  const { key, tone, before, unworded } = saying
  const words = relation.wording.trim()
  const commit = saying.since ? relation.since_commit.slice(0, 8) : ''
  // Worded, the head ends in a colon and the words follow; unworded, the head says what to do —
  // or, on the superseding side, simply ends.
  const after = (commit ? ` since ${commit}` : '') + (words ? ':' : unworded ? '' : '.')
  const name = relation.title || relation.fqn
  return {
    key, id: `${key}-${relation.fqn}`, tone, head: before + name + after,
    other: { relation, before, after },
    lines: words ? [words] : unworded ? [unworded] : [],
  }
}

function labelMark(claim: ReviewClaim): ReviewMark | null {
  const label = claim.label
  if (!label || SILENT.has(label.kind)) return null
  const commit = label.commit.slice(0, 8) || 'an unnamed commit'
  const mark = (tone: MarkTone, head: string, lines: string[]): ReviewMark => ({
    key: 'label', id: `label-${label.kind}`, labelKind: label.kind, tone, head, lines,
  })
  switch (label.kind) {
    case 'outdated':
    case 'code_diverges':
      return mark('warning', divergenceHead(claim, label, commit), divergenceLines(label))
    case 'verified_on_other_code':
      return otherCodeMark(claim, label, commit, mark)
    case 'check_pending':
      return mark('neutral', `Held at ${commit}; not fully compared with this branch yet`, [pendingLine(label)])
    case 'measured':
      return mark('neutral', `Measured ${label.measured_at.slice(0, 10) || 'at an unknown date'}`, [])
    default:
      return mark('neutral', `Review label: ${label.kind}`, [])
  }
}

function divergenceHead(claim: ReviewClaim, label: ReviewLabel, commit: string): string {
  if (label.kind === 'outdated') return `Outdated at ${commit}`
  const subject = claim.kind === 'decision' ? 'this decision' : 'this description'
  return `The code diverges from ${subject} at ${commit}`
}

function divergenceLines(label: ReviewLabel): string[] {
  const divergence = label.divergence.trim()
  const lines: string[] = []
  if (divergence) lines.push(label.kind === 'outdated' ? `The code now: ${divergence}` : divergence)
  if (label.kind === 'code_diverges' && label.code_predates_entry === true) lines.push(OLDER_CODE)
  if (label.differs.length > 0) lines.push(OTHER_CODE)
  return lines
}

function otherCodeMark(
  claim: ReviewClaim, label: ReviewLabel, commit: string,
  mark: (tone: MarkTone, head: string, lines: string[]) => ReviewMark,
): ReviewMark {
  const n = label.differs.length
  // R-KR-58: under a decision the label means more than a lag — nothing re-checks it against code.
  if (claim.kind === 'decision') {
    return mark('warning', `A decision; the code under it has moved since it was checked (${commit})`, [
      `${n} symbol(s) changed on this branch — it is not re-reviewed against code; read the code.`,
    ])
  }
  return mark('warning', `Held on other code (${commit})`, [
    `${n} ${n === 1 ? 'symbol has' : 'symbols have'} changed on this branch since — read the code.`,
  ])
}

function pendingLine(label: ReviewLabel): string {
  const pending = label.pending.length
  const total = pending + label.measured
  return (
    `${pending} of ${total} ${total === 1 ? 'symbol' : 'symbols'} it names ` +
    `${pending === 1 ? 'is' : 'are'} not compared with this branch's code — read ` +
    `${pending === 1 ? 'it' : 'them'} yourself.`
  )
}

/** One badge of the listing — the words of mcp-server's `review_badge`, in this listing's case. */
export interface ReviewBadge {
  id: string
  text: string
  title: string
  tone: MarkTone
}

const LABEL_BADGES: Record<string, string> = {
  outdated: 'outdated',
  code_diverges: 'code diverges',
  verified_on_other_code: 'checked on other code',
  check_pending: 'not compared yet',
}

/** The listing's badges, in `review_badge`'s order; each titled with the head of the mark it stands for. */
export function reviewBadges(claim: ReviewClaim | null | undefined): ReviewBadge[] {
  const marks = reviewMarks(claim)
  const badges: ReviewBadge[] = []
  const label = marks.find((m) => m.key === 'label')
  const text = claim?.label ? LABEL_BADGES[claim.label.kind] : undefined
  if (label && text) badges.push({ id: 'label', text, title: label.head, tone: label.tone })
  const by = rows(claim?.replaced_by)
  if (by.length > 0) {
    badges.push({ id: 'superseded', text: SUPERSEDED_BADGE, title: by.map(supersededSentence).join('\n'), tone: 'warning' })
  }
  const disputed = marks.filter((m) => m.key === 'disputed_by')
  if (disputed.length > 0) {
    badges.push({ id: 'disputed', text: 'disputed', title: disputed.map((m) => m.head).join('\n'), tone: 'warning' })
  }
  return badges
}

/** What one supersession says beside the entry review found superseded, in mcp-server's words (KR-41). */
function supersededSentence(relation: ReviewRelation): string {
  const words = relation.wording.trim()
  const name = relation.title || relation.fqn
  return words ? `Superseded by ${name}: ${words}` : `Superseded by ${name} — read that one before relying on this.`
}

/** The project an entry's graph address names — `<project>::knowledge/<type>/<id>` — or undefined. */
export function projectOf(fqn: string): string | undefined {
  const at = fqn.indexOf('::')
  return at > 0 ? fqn.slice(0, at) : undefined
}
