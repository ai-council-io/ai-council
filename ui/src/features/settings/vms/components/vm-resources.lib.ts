/**
 * Pure-ish helpers for the VM resources meters.
 *
 * Split out of `VmResources.tsx` for two reasons: a component file that also
 * exports functions breaks Fast Refresh, and the clock read belongs in a named
 * helper — the same shape `formatLastSeen` on this page already uses — rather
 * than inline in a component body, where React's purity rule (correctly) objects
 * to `Date.now()` during render.
 */

/** Above this a meter goes amber: worth a look, not yet urgent. */
export const WARN_PCT = 80
/** Above this, red. On a 39 GB disk this is the state that wedged a live task. */
export const CRIT_PCT = 90

/**
 * A reading older than this describes a VM that has gone quiet, not one that is
 * idle. The heartbeat is ~10 s, so two minutes is twelve missed beats —
 * comfortably past scheduling jitter, well inside the watchdog's own offline
 * threshold.
 */
export const STALE_AFTER_S = 120

export type Severity = 'crit' | 'warn' | 'ok'

export function pct(used: number, total: number): number | null {
  if (!Number.isFinite(used) || !Number.isFinite(total) || total <= 0) return null
  return Math.min(100, Math.max(0, Math.round((used / total) * 100)))
}

export function severityOf(value: number | null): Severity {
  if (value === null) return 'ok'
  if (value >= CRIT_PCT) return 'crit'
  if (value >= WARN_PCT) return 'warn'
  return 'ok'
}

/** Bytes → the shortest honest human string. Binary units, because every
 *  producer of these numbers (`/proc`, `statvfs`) is binary. */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0B'
  const units = ['B', 'K', 'M', 'G', 'T']
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value >= 10 || unit === 0 ? Math.round(value) : value.toFixed(1)}${units[unit]}`
}

/** How old a reading is, and whether that makes it stale. `now` is injectable
 *  so tests need no fake timers. */
export function readingAge(
  resourcesAt: number,
  now?: number,
): { ageS: number; stale: boolean } {
  const nowS = now ?? Math.floor(Date.now() / 1000)
  const ageS = Math.max(0, nowS - resourcesAt)
  return { ageS, stale: ageS > STALE_AFTER_S }
}
