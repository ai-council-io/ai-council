import type { DefectRow } from './defect-register'

/**
 * Which components the defects name that are neither an architecture group nor a top directory of
 * the project (ADR-234, DF-7.3) — the line `list_defects` prints, read from the same answer.
 *
 * The vocabulary is graph-service's (`GET /projects/<id>/components`); this module only asks whether
 * each name is in it. A name outside it was never refused: the line is where a misspelt or stale
 * component shows. With no vocabulary to compare with, the verdict says which of the two reasons it
 * is and calls nothing foreign — an empty vocabulary is not "every component is foreign".
 */

/** graph-service's answer, field for field (`ComponentVocabularyResponse`). */
export interface ComponentVocabulary {
  analysed: boolean
  groups: string[]
  path_segments: string[]
  components: string[]
}

/** The vocabulary read failed, and why. */
export interface VocabularyUnread {
  unread: string
}

export interface OutsideComponent {
  component: string
  /** Entries naming it. */
  entries: number
}

export type VocabularyVerdict =
  | { state: 'reading' }
  | { state: 'unread'; cause: string }
  | { state: 'unanalysed' }
  /** `outside` sorted by name; `entries` counts each entry naming any of them once. */
  | { state: 'read'; outside: OutsideComponent[]; entries: number }

/** Counted over every row, like the register's counts — the filters on the page do not narrow it. */
export function vocabularyVerdict(
  rows: readonly DefectRow[],
  vocabulary: ComponentVocabulary | VocabularyUnread | undefined,
): VocabularyVerdict {
  if (!vocabulary) return { state: 'reading' }
  if ('unread' in vocabulary) return { state: 'unread', cause: vocabulary.unread }
  if (!vocabulary.analysed) return { state: 'unanalysed' }
  const known = new Set(vocabulary.components)
  const counts = new Map<string, number>()
  let entries = 0
  for (const row of rows) {
    const foreign = row.components.filter((c) => !known.has(c))
    if (foreign.length > 0) entries += 1
    for (const c of foreign) counts.set(c, (counts.get(c) ?? 0) + 1)
  }
  const outside = [...counts.entries()]
    .map(([component, n]) => ({ component, entries: n }))
    .sort((a, b) => a.component.localeCompare(b.component))
  return { state: 'read', outside, entries }
}
