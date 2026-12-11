/**
 * Row helpers for the "corrected" measurement that {@link CorrectedBadge} renders.
 *
 * Separate from the component so that module stays components-only and keeps its
 * fast-refresh boundary — a plain function exported beside a component costs the
 * whole file its hot reload.
 */

/** How many rows carry no measurement at all — they predate the field. */
export function unmeasuredCount(rows: { corrected: boolean | null }[]): number {
  return rows.filter((r) => r.corrected === null || r.corrected === undefined).length
}
