import type { ReviewFinding } from '../api/use-review-state'

/**
 * How a finding is NAMED and said as plain text — one place, so the card, the copy
 * button and the published comment cannot name one finding three ways.
 *
 * ## What it does NOT do
 *
 * It never invents a title. A finding stored before reviewers wrote titles (ADR-160)
 * is named by its category — a real attribute the reviewer gave — not by a sentence
 * cut out of its judgement, which would put words in the reviewer's mouth.
 */

/**
 * A category as a person reads it. A coined token (`project-layout`,
 * `code_quality`) opens into words; anything else — prose the reviewer wrote —
 * is left exactly as it came, because rewriting it would lose what they said.
 */
const CODED_TOKEN = /^[a-z0-9]+(?:[-_][a-z0-9]+)*$/
export function humanizeCategory(category: string): string {
  if (!CODED_TOKEN.test(category)) return category
  const words = category.replaceAll(/[-_]/g, ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

/**
 * The finding's name: the reviewer's title, else its category, else its rule. Takes
 * only those three, so the Quality feed names a review finding by the same rule
 * rather than a copy of it.
 */
export function findingTitle(finding: Pick<ReviewFinding, 'title' | 'category' | 'rule'>): string {
  if (finding.title.trim()) return finding.title.trim()
  if (finding.category) return humanizeCategory(finding.category)
  return finding.rule
}

/** `path:line`, or the path alone when no line was recorded — never `path:0`. */
export function placeLabel(place: { file_path: string; line: number | null }): string {
  return place.line === null ? place.file_path : `${place.file_path}:${place.line}`
}

/**
 * One finding as plain text, for pasting into an editor, a ticket or a coding
 * agent: the grade, the name, where, what, and how to fix — the reviewer's own
 * words, with nothing added.
 */
export function findingAsText(finding: ReviewFinding): string {
  const grade = finding.severity === '' ? 'ungraded' : finding.severity
  const where = finding.places.map(placeLabel).join(', ')
  const head = [findingTitle(finding), where].filter(Boolean).join(' — ')
  const lines = [`[${grade}] ${head}`, finding.judgement]
  if (finding.suggestion) lines.push(`How to fix: ${finding.suggestion}`)
  return lines.join('\n')
}
