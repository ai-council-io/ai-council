// How far back a ticket source imports (ADR-174): a number of months, or the whole history.
// The binding stores one instant (`import_since`, epoch seconds; null = the whole history);
// these are the choices a person is offered for it and the words it reads back as.

export type HorizonId = 'm1' | 'm3' | 'm6' | 'm12' | 'all'

export interface Horizon {
  id: HorizonId
  /** Calendar months back from today; null = the whole history. */
  months: number | null
  label: string
}

/** Narrowest first — the order the choices are read in. */
export const HORIZONS: readonly Horizon[] = [
  { id: 'm1', months: 1, label: 'Last month' },
  { id: 'm3', months: 3, label: 'Last 3 months' },
  { id: 'm6', months: 6, label: 'Last 6 months' },
  { id: 'm12', months: 12, label: 'Last year' },
  { id: 'all', months: null, label: 'Whole history' },
]

/**
 * The instant a horizon starts at, epoch seconds: midnight UTC on the same day `months`
 * calendar months before `now` (the last day of that month when it is shorter — 31 March
 * minus one month is 28/29 February, not 3 March). null for the whole history.
 *
 * Midnight on purpose: the count a person chooses by and the horizon stored on bind are
 * the same instant only if both are computed from the same day, not the same millisecond.
 */
export function horizonStart(months: number | null, now: Date): number | null {
  if (months === null) return null
  const year = now.getUTCFullYear()
  const month = now.getUTCMonth() - months
  const lastDay = new Date(Date.UTC(year, month + 1, 0)).getUTCDate()
  return Date.UTC(year, month, Math.min(now.getUTCDate(), lastDay)) / 1000
}

/**
 * The horizon offered first: the widest one whose count the tracker gave and that brings
 * at most `budget` tickets — else the narrowest. An unknown count is never assumed small.
 *
 * `budget` is a default for a person to change, not a measured capacity: every imported
 * ticket is read and distilled by the agent, so a wide horizon on a large tracker is days
 * of work, and the person should choose that knowingly rather than inherit it.
 */
export function defaultHorizon(
  counts: Partial<Record<HorizonId, number | null>>,
  budget = 500,
): HorizonId {
  for (const horizon of [...HORIZONS].reverse()) {
    const count = counts[horizon.id]
    if (count !== null && count !== undefined && count <= budget) return horizon.id
  }
  return 'm1'
}

/** How a stored horizon reads: "since 28 Jun 2026", or "the whole history". */
export function describeHorizon(importSince: number | null | undefined): string {
  if (!importSince) return 'the whole history'
  return `since ${new Date(importSince * 1000).toLocaleDateString(undefined, {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    timeZone: 'UTC',
  })}`
}

/** A count as a person reads it — "—" when the tracker could not say, never 0. */
export function formatCount(count: number | null | undefined): string {
  return count === null || count === undefined ? '—' : count.toLocaleString()
}
