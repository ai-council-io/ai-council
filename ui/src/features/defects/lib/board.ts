import { ACTIVE, SEVERITIES, type DefectRow } from './defect-register'

export interface BoardFilter {
  /** One severity, or `''` for all. */
  severity: string
  /** One component slug, or `''` for all. */
  component: string
  /** Only the entries tagged `defect-triage-needed`. */
  triage?: boolean
  /** Words every shown title holds, case ignored; `''` for all. */
  q?: string
}

/** The search's words, lower-cased: a title must hold each of them, in any order. */
function searchWords(q: string | undefined): string[] {
  return (q ?? '').toLowerCase().split(/\s+/).filter(Boolean)
}

export function filterRows(rows: readonly DefectRow[], f: BoardFilter): DefectRow[] {
  const words = searchWords(f.q)
  return rows.filter(
    (r) =>
      (!f.severity || r.severity === f.severity) &&
      (!f.component || r.component === f.component) &&
      (!f.triage || r.triage) &&
      (words.length === 0 || words.every((w) => r.title.toLowerCase().includes(w))),
  )
}

/** The page's tabs: one per question a reader asks of the register (DF-8.1). */
export const TABS = ['open', 'in-progress', 'closed', 'none'] as const
export type StatusTab = (typeof TABS)[number]
export const TAB_LABEL: Record<StatusTab, string> = {
  open: 'Open',
  'in-progress': 'In progress',
  closed: 'Closed',
  none: 'Without a status',
}

/** Closed holds fixed, won't fix and duplicates; an entry with no status or several is in none of the others. */
export function tabOf(r: DefectRow): StatusTab {
  if (r.status === 'open' || r.status === 'in-progress') return r.status
  if (r.status === 'fixed' || r.status === 'wontfix' || r.status === 'duplicate') return 'closed'
  return 'none'
}

export function tabCounts(rows: readonly DefectRow[]): Record<StatusTab, number> {
  const counts: Record<StatusTab, number> = { open: 0, 'in-progress': 0, closed: 0, none: 0 }
  for (const r of rows) counts[tabOf(r)] += 1
  return counts
}

export const SORTS = ['severity', 'oldest', 'newest', 'closed', 'component'] as const
export type SortKey = (typeof SORTS)[number]
export const SORT_LABEL: Record<SortKey, string> = {
  severity: 'Severity, then age',
  oldest: 'Oldest first',
  newest: 'Newest first',
  closed: 'Last changed first',
  component: 'Component',
}

/** What a tab is read in when the reader names no order: open work by what to fix first, history by when it closed. */
export function defaultSort(tab: StatusTab): SortKey {
  return tab === 'closed' ? 'closed' : 'severity'
}

function severityRank(severity: string): number {
  const at = (SEVERITIES as readonly string[]).indexOf(severity)
  return at === -1 ? SEVERITIES.length : at
}

/** Created-at ascending; a row without a readable date goes last either way. */
function byAge(a: DefectRow, b: DefectRow, newestFirst: boolean): number {
  if (!a.createdAt || !b.createdAt) return (a.createdAt ? 0 : 1) - (b.createdAt ? 0 : 1)
  return newestFirst ? b.createdAt.localeCompare(a.createdAt) : a.createdAt.localeCompare(b.createdAt)
}

/** Last written first; a row whose answer carried no such date goes last. */
function byLastChange(a: DefectRow, b: DefectRow): number {
  if (!a.updatedAt || !b.updatedAt) return (a.updatedAt ? 0 : 1) - (b.updatedAt ? 0 : 1)
  return Date.parse(b.updatedAt) - Date.parse(a.updatedAt)
}

export function sortRows(rows: readonly DefectRow[], sort: SortKey): DefectRow[] {
  const ordered = [...rows]
  if (sort === 'closed') return ordered.sort(byLastChange)
  if (sort === 'oldest' || sort === 'newest') return ordered.sort((a, b) => byAge(a, b, sort === 'newest'))
  if (sort === 'component') {
    return ordered.sort(
      (a, b) => a.component.localeCompare(b.component) || severityRank(a.severity) - severityRank(b.severity),
    )
  }
  return ordered.sort((a, b) => severityRank(a.severity) - severityRank(b.severity) || byAge(a, b, false))
}

const DEFECT_PREFIX = /^(?:Дефект|Defect)\s*:\s*/i

/**
 * A title as the list shows it: without the leading "Defect:" every row would repeat, and without a trailing
 * "— <component>" when it is the component the row already names. The entry's title is not changed (ADR-234,
 * decision 4); a title that would be left empty is shown whole.
 */
export function displayTitle(title: string, component: string): string {
  let shown = title.replace(DEFECT_PREFIX, '')
  const suffix = shown.match(/\s+[—–-]\s+([^—–]+)$/)
  if (suffix && suffix[1].trim().toLowerCase() === component.toLowerCase()) shown = shown.slice(0, suffix.index)
  shown = shown.trim()
  return shown || title
}

function isActive(r: DefectRow): boolean {
  return r.status !== '' && ACTIVE.includes(r.status)
}

export interface SeverityFacet {
  severity: string
  /** Open defects (open and in progress) of this severity within the scope. */
  count: number
}

/**
 * The severity bar: the register's three severities always, plus any other value the base holds
 * (`none`, `several`) — counted over the OPEN defects of `scope`. Base decides which, scope how many,
 * so a facet that reads 0 stays on screen and an active one never vanishes.
 */
export function severityFacets(base: readonly DefectRow[], scope: readonly DefectRow[]): SeverityFacet[] {
  const extra = [...new Set(base.map((r) => r.severity))].filter((s) => !(SEVERITIES as readonly string[]).includes(s))
  return [...SEVERITIES, ...extra.sort()].map((severity) => ({
    severity,
    count: scope.filter((r) => isActive(r) && r.severity === severity).length,
  }))
}

export interface ComponentFacet {
  component: string
  /** Open defects of this component within the scope. */
  count: number
}

/**
 * Every component the base names, counted over the open defects of `scope`. Ordered by the base's open defects,
 * most first: the order is where defects accumulate in the register, and it does not move while other filters
 * change the counts under the reader's cursor.
 */
export function componentFacets(base: readonly DefectRow[], scope: readonly DefectRow[]): ComponentFacet[] {
  const inBase = openPerComponent(base)
  const inScope = openPerComponent(scope)
  return [...inBase.keys()]
    .map((component) => ({ component, count: inScope.get(component) ?? 0 }))
    .sort((a, b) => inBase.get(b.component)! - inBase.get(a.component)! || a.component.localeCompare(b.component))
}

function openPerComponent(rows: readonly DefectRow[]): Map<string, number> {
  const counts = new Map<string, number>()
  for (const r of rows) counts.set(r.component, (counts.get(r.component) ?? 0) + (isActive(r) ? 1 : 0))
  return counts
}
