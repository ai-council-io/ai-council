/**
 * Comparators for lists whose order must not depend on who is looking.
 *
 * What this does NOT give you: a human-friendly ordering. `byCodeUnit` puts
 * `B.txt` before `a.txt` and sorts every accented letter after `z`, because it
 * compares UTF-16 code units and nothing else. For anything a person reads and
 * scans — a branch list, a template list — use `localeCompare`, which is the
 * whole point of the split.
 */

/**
 * UTF-16 code-unit order — the SAME order in every browser, locale and timezone.
 *
 * Use it when the ordering leaves the viewer's machine or is compared against
 * another ordering: a value that goes on the wire, a cache key that must not
 * fragment per browser, a gate's failure message that must read identically on
 * every machine that runs it. `localeCompare` is wrong in exactly those places
 * — it orders by the VIEWER's locale, so two viewers disagree.
 *
 * This is what a bare `Array.prototype.sort()` already does for strings. It is
 * spelled out as a comparator so the choice is legible, and so `typescript:S2871`
 * ("sort without a comparator") does not report every deliberate use of it.
 */
export function byCodeUnit(a: string, b: string): number {
  if (a < b) return -1
  if (a > b) return 1
  return 0
}
