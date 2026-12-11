import type { DefectRow } from './defect-register'

/**
 * The address of one defect on the Defects page (DF-8.2): `/projects/<id>/defects/<short id>`.
 *
 * The short id — the first 8 characters of the entry's hash (ADR-234, decision 3) — is what agents and
 * people quote, it is URL-safe, and the project is already in the route. The query string keeps the
 * page's view (tab, order, filters, branch), so opening and closing a defect never loses the list's view.
 */
export function defectsHref(projectId: string, search: string): string {
  return `/projects/${projectId}/defects${search}`
}

export function defectHref(projectId: string, id: string, search: string): string {
  return `/projects/${projectId}/defects/${encodeURIComponent(id)}${search}`
}

export type FoundDefect =
  | { state: 'found'; row: DefectRow }
  | { state: 'missing' }
  | { state: 'ambiguous'; rows: DefectRow[] }

/**
 * The defect an address names, among EVERY row of the line — not the filtered list, so a link opens
 * its defect whatever tab or filter the page is on. Two entries whose hashes start alike are both
 * named rather than one chosen.
 */
export function findDefect(rows: readonly DefectRow[], id: string): FoundDefect {
  const matching = rows.filter((r) => r.id === id)
  if (matching.length === 0) return { state: 'missing' }
  if (matching.length > 1) return { state: 'ambiguous', rows: matching }
  return { state: 'found', row: matching[0] }
}
