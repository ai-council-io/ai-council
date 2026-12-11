import type { ConventionItem } from '../api/use-conventions'

export type SeverityFilter = 'all' | 'must' | 'should' | 'note'

/**
 * Which slice of the rulebook the operator is looking at.
 *
 * `current` is the rulebook: everything except what a human deleted.
 * `deleted` is the recycle bin, and it is the only place deletions appear.
 */
export type ConventionView = 'current' | 'deleted'

export interface ConventionFilter {
  severity: SeverityFilter
  search: string
  view: ConventionView
  /** Only rules written in Draft Mode (ADR-167). The server lists a draft to its author alone,
   *  so every draft this narrows to is the viewer's own. */
  draftsOnly?: boolean
}

/**
 * True only while an operator's deletion is in effect.
 *
 * Three things can switch a convention off and they must not be confused:
 * policy retirement (`retired_by`), a plain toggle (`enabled: false`), and an
 * operator deletion. Two traps live in this one predicate:
 *
 * - `deleted_at` is kept as history after a restore, so the stamp alone is not
 *   the state — `enabled` has to be false as well.
 * - retirement can land on a rule that already carries a stamp, and a retired
 *   rule belongs in the rulebook (superseded, still explanatory), not the bin.
 */
export function isDeleted(c: ConventionItem): boolean {
  return !c.enabled && Boolean(c.deleted_at) && !c.retired_by
}

/**
 * Narrow a convention list to what the operator asked to see.
 *
 * The view is applied first and the other filters inside it, so a severity or
 * search filter can never pull a deleted rule back into the rulebook.
 */
export function filterConventions(
  conventions: ConventionItem[],
  { severity, search, view, draftsOnly = false }: ConventionFilter,
): ConventionItem[] {
  let list = conventions.filter((c) => (view === 'deleted' ? isDeleted(c) : !isDeleted(c)))

  if (severity !== 'all') {
    list = list.filter((c) => c.severity === severity)
  }

  if (draftsOnly) {
    list = list.filter(isDraft)
  }

  const q = search.trim().toLowerCase()
  if (q) {
    list = list.filter(
      (c) =>
        c.name.toLowerCase().includes(q) ||
        c.description.toLowerCase().includes(q) ||
        c.category.toLowerCase().includes(q),
    )
  }

  return list
}

/** How many deletions are sitting in the bin — the chip needs a real number. */
export function countDeleted(conventions: ConventionItem[]): number {
  return conventions.reduce((n, c) => n + (isDeleted(c) ? 1 : 0), 0)
}

/** Written in Draft Mode and not approved yet — listed to its author alone. */
export function isDraft(c: ConventionItem): boolean {
  return c.is_draft === true
}

/** How many drafts a list holds — the Drafts chip counts its scope with it. */
export function countDrafts(conventions: ConventionItem[]): number {
  return conventions.reduce((n, c) => n + (isDraft(c) ? 1 : 0), 0)
}

const SEVERITY_ORDER = ['must', 'should', 'note'] as const

export interface SeverityFacet {
  severity: (typeof SEVERITY_ORDER)[number]
  count: number
}

/**
 * The severity chips: WHICH exist is decided by `base`, the number on each by `scope`.
 *
 * `base` is the rulebook before any chip narrows it, so the row does not reflow as chips are
 * pressed; `scope` is what the other chips leave, so a severity they empty reads 0 rather than
 * vanishing — together with the active filter it would otherwise hide. A deleted rule is
 * counted in neither: the chips describe what is in force.
 */
export function severityFacets(
  base: ConventionItem[],
  scope: ConventionItem[] = base,
): SeverityFacet[] {
  const present = new Set(base.filter((c) => !isDeleted(c)).map((c) => c.severity))
  return SEVERITY_ORDER.filter((sev) => present.has(sev)).map((severity) => ({
    severity,
    count: scope.reduce((n, c) => n + (c.severity === severity && !isDeleted(c) ? 1 : 0), 0),
  }))
}
