import { useCallback, useMemo } from 'react'
import { useSearchParams } from 'react-router'
import { severityRank } from './source-display'

// Severity is the second facet of the Quality → Issues view, alongside category
// (source-first, ADR-040). It lives in the URL so a triage state ("show me the
// criticals") is shareable and survives a reload, exactly like `category`,
// `source` and `type`. Native smells and external findings share one severity
// vocabulary, so ONE filter serves both the unified list and the native-only view.

/** URL search param carrying the active severity filter (comma-separated). */
export const SEVERITY_PARAM = 'severity'

export interface SeverityFacet {
  severity: string
  count: number
}

/**
 * Severity tiles for a set of problems, worst first.
 *
 * WHICH tiles exist comes from `base` (everything in view before any facet
 * filter); the COUNT on each comes from `scope` (what the other facet leaves).
 * So the row of tiles holds still while you filter — a tile that reads 0 is a
 * fact about the current slice, not a control that vanished from under the
 * cursor — and an active filter can never become invisible.
 *
 * The set is derived from the data rather than a fixed critical/high/medium/low
 * list: that is what keeps an `info` finding — or any severity a future external
 * engine reports — visible and filterable, instead of counting toward the total
 * while having no tile of its own.
 */
export function severityFacets<T extends { severity: string }>(
  base: readonly T[],
  scope: readonly T[] = base,
): SeverityFacet[] {
  const counts = new Map<string, number>()
  for (const item of base) counts.set(item.severity, 0)
  for (const item of scope) {
    if (counts.has(item.severity)) counts.set(item.severity, counts.get(item.severity)! + 1)
  }
  return [...counts.entries()]
    .map(([severity, count]) => ({ severity, count }))
    .sort(
      (a, b) =>
        severityRank(a.severity) - severityRank(b.severity) ||
        a.severity.localeCompare(b.severity),
    )
}

/** Read the filter out of its URL param; missing or empty means "no filter". */
export function parseSeverities(raw: string | null): string[] {
  if (!raw) return []
  return [...new Set(raw.split(',').map((s) => s.trim()).filter(Boolean))]
}

/** Write the filter back to its URL param; `null` removes the param entirely. */
export function serializeSeverities(severities: readonly string[]): string | null {
  return severities.length > 0 ? severities.join(',') : null
}

/** Add or remove one severity, keeping the selection ordered worst-first. */
export function toggleSeverity(selected: readonly string[], severity: string): string[] {
  const next = selected.includes(severity)
    ? selected.filter((s) => s !== severity)
    : [...selected, severity]
  return [...next].sort((a, b) => severityRank(a) - severityRank(b) || a.localeCompare(b))
}

export interface SeverityFilter {
  /** Selected severities, worst first; empty means every severity passes. */
  selected: string[]
  isActive: boolean
  /** Whether an item survives the filter — stable identity, safe as a memo dep. */
  matches: (item: { severity: string }) => boolean
  toggle: (severity: string) => void
  clear: () => void
}

/**
 * The severity filter, backed by the `severity` URL param. Multi-select: severity
 * is ordinal but triage is not — "criticals and highs" is the question an analyst
 * actually asks, and one tile per click gets there without a second control.
 */
export function useSeverityFilter(): SeverityFilter {
  const [searchParams, setSearchParams] = useSearchParams()
  const raw = searchParams.get(SEVERITY_PARAM)
  const selected = useMemo(() => parseSeverities(raw), [raw])

  const write = useCallback(
    (next: readonly string[]) => {
      const params = new URLSearchParams(searchParams)
      const value = serializeSeverities(next)
      if (value) params.set(SEVERITY_PARAM, value)
      else params.delete(SEVERITY_PARAM)
      setSearchParams(params)
    },
    [searchParams, setSearchParams],
  )

  const matches = useCallback(
    (item: { severity: string }) => selected.length === 0 || selected.includes(item.severity),
    [selected],
  )

  return useMemo(
    () => ({
      selected,
      isActive: selected.length > 0,
      matches,
      toggle: (severity: string) => write(toggleSeverity(selected, severity)),
      clear: () => write([]),
    }),
    [selected, matches, write],
  )
}
