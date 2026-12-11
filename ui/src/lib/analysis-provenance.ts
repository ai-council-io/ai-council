/**
 * How an external analysis is named on screen: its date, its commit, and whether it is of the
 * commit Council analysed. One module, so the project page and the Metrics tab cannot word the
 * same fact two ways.
 */

import type { AnalysedUnit, DimensionProvenance } from '@/types/api'

/**
 * Per external source, whether its analysis is of the commit Council analysed — read from the
 * health score's provenance, where graph-service decided it. Every dimension a source rated
 * carries the same answer for it (one set of units), so the first one found speaks.
 */
export function currentnessBySource(
  provenance: Record<string, DimensionProvenance> | undefined,
): Record<string, boolean | null> {
  const bySource: Record<string, boolean | null> = {}
  for (const dimension of Object.values(provenance ?? {})) {
    const external = dimension.external
    if (external && !(external.source in bySource)) bySource[external.source] = external.current
  }
  return bySource
}

/** One source's analyses as a single dating: the oldest date, and a revision only for one unit. */
export function datingOf(units: AnalysedUnit[], current: boolean | null): AnalysisDating {
  const oldest = (values: (string | null)[]) => {
    const known = values.filter((v): v is string => !!v).sort()
    return known.length > 0 ? known[0] : null
  }
  return {
    analyzed_at: oldest(units.map((u) => u.analyzed_at)),
    pulled_at: oldest(units.map((u) => u.pulled_at)),
    revision: units.length === 1 ? units[0].revision : null,
    current,
  }
}

/**
 * SonarQube writes offsets without a colon (`+0000`), which `Date` parses only by the engine's
 * goodwill; ISO 8601 with `+00:00` it parses everywhere.
 */
export function parseAnalysisDate(value: string | null | undefined): Date | null {
  if (!value) return null
  const date = new Date(value.replace(/([+-]\d{2})(\d{2})$/, '$1:$2'))
  return Number.isNaN(date.getTime()) ? null : date
}

/** "21 Aug 2026" in the reader's locale, or null when there is no date to show. */
export function analysisDay(value: string | null | undefined): string | null {
  const date = parseAnalysisDate(value)
  return date
    ? date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
    : null
}

/** The first seven characters, the way git shows a commit to a person. */
export function shortRevision(revision: string | null | undefined): string | null {
  return revision ? revision.slice(0, 7) : null
}

export interface AnalysisDating {
  analyzed_at: string | null
  pulled_at: string | null
  revision: string | null
  current: boolean | null
}

/**
 * One sentence about which code an external analysis describes. A known date is the source's own
 * (`analyzed_at`); when the source never said, the date Council read it is named as such.
 */
export function describeAnalysis(source: string, dating: AnalysisDating): string {
  const scanned = analysisDay(dating.analyzed_at)
  const pulled = analysisDay(dating.pulled_at)
  const when = scanned ? `scanned ${scanned}` : pulled ? `read ${pulled}` : 'date unknown'
  const commit = shortRevision(dating.revision)
  if (dating.current === true) return `${source} scan of this commit, ${when}`
  if (dating.current === false) {
    return commit
      ? `${source} scan of another commit (${commit}), ${when}`
      : `${source} scan of another commit, ${when}`
  }
  return `${source} scan of an unknown commit, ${when}`
}
