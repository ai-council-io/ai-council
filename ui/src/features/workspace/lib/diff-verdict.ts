/**
 * What the diff enrichment amounts to, in one line a person can act on.
 *
 * The backend has computed all of this since EnrichTaskDiff v2 and the gateway
 * has sent it since AF-75. Only the agent ever read it: `check_diff_conventions`
 * prints `<smell>` and `<impact>`, and the workspace panel — the surface a human
 * looks at while changing code — showed neither (audit AF-151).
 *
 * The verdict is computed here, away from the DOM, because it has real rules and
 * they are worth testing on their own:
 *
 *   * an empty problem list means TWO different things. Beside a `degraded` marker
 *     it means "not read"; without one it means "nothing found". Rendering both
 *     as quiet is the failure this exists to prevent, so they get different
 *     tones and different words.
 *   * the severity shown is the WORST present, not a list. What the reader does
 *     next depends on the worst one.
 *   * `0` entities is a claim. When the impact half is degraded there is no claim
 *     to make, and the line says the reach was not computed rather than printing
 *     a confident zero.
 *
 * ## The words say what the data is, 2026-10-16
 *
 * Two of them used to promise more than the backend computes:
 *
 *   * "no NEW smells" promised a comparison with the code before the change.
 *     There is none: `smells_delta` is every problem the graph already holds for
 *     the code this diff touches — "what is wrong with what you just touched",
 *     not "what your diff introduced". Only RUN ANALYSIS looks at the new
 *     version. The line now says `known problems in the touched code`.
 *   * "reaches nothing else in the graph" was printed off
 *     `affected_entities_count`, which counts the entities the diff TOUCHES, not
 *     what depends on them (that is `total_dependent_count`). A zero there means
 *     no graph entity was matched to the changed files at all — a fact about
 *     recognition, not about reach — and it reads as reassurance. The line now
 *     says what it counts: `touches N entities, M dependents`, and
 *     `touches nothing the graph knows` for the zero.
 *
 * Both were measured on the live keycloak task that also exposed the path-spelling
 * defect behind the zeros (`knowledge/note/bb491d8b23ec44d8966d571a0f038d57`).
 */

import type { DegradedSource, TaskDiffEnrichmentResponse } from '@/types/api'

export type DiffVerdictTone = 'clean' | 'alarming' | 'unread'

export interface DiffVerdict {
  tone: DiffVerdictTone
  /** The headline, upper-cased by the renderer. Says what IS. */
  verdict: string
  /** The quieter half. Says what it means or what to do. */
  tail: string
}

/** Worst-first, so the first match wins. */
const SEVERITY_ORDER = ['critical', 'high', 'medium', 'low'] as const

function worstSeverity(severities: readonly string[]): string | null {
  const seen = new Set(severities.map((s) => s.toLowerCase()))
  return SEVERITY_ORDER.find((rank) => seen.has(rank)) ?? null
}

/**
 * Which half of the enrichment each marker speaks about, by its `kind`.
 *
 * The enrichment has exactly four producers of a marker, all in
 * `task_workspace_service.servicer`: the two section fetches name themselves
 * (`smells_delta`, `impact_summary`), a truncated diff means FEWER FILES were
 * read at all, and an ambiguous path means one changed file was not identified —
 * so the last two speak about both halves.
 *
 * This used to be a regular expression over `kind`, `target` and `detail`
 * together (`/smell|diff|convention/`, `/impact|depend|graph/`), which decided
 * the question by whichever words happened to be in the prose: `ambiguous_path`
 * would have landed in a half by the accident of a sentence. A marker whose kind
 * is not listed counts for BOTH halves, deliberately — an unrecognised failure
 * must read as "not checked" rather than slip past as a clean bill.
 */
const SMELL_HALF = new Set(['smells_delta', 'diff_truncated', 'ambiguous_path'])
const IMPACT_HALF = new Set(['impact_summary', 'diff_truncated', 'ambiguous_path'])
const KNOWN_KINDS = new Set([...SMELL_HALF, ...IMPACT_HALF])

/** Does anything in `degraded` speak about this half of the enrichment? */
function degradedAbout(degraded: readonly DegradedSource[], half: 'smell' | 'impact'): boolean {
  const names = half === 'smell' ? SMELL_HALF : IMPACT_HALF
  return degraded.some((d) => !KNOWN_KINDS.has(d.kind) || names.has(d.kind))
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`
}

function reachClause(
  data: Pick<TaskDiffEnrichmentResponse, 'impact_summary' | 'degraded'>,
): string {
  const degraded = data.degraded ?? []
  const impact = data.impact_summary
  if (!impact || degradedAbout(degraded, 'impact')) {
    return 'reach not computed'
  }
  if (impact.affected_entities_count === 0) {
    // Not "reaches nothing": nothing was matched to the changed files, so there
    // is no entity whose dependents could have been counted.
    return 'touches nothing the graph knows'
  }
  return (
    `touches ${plural(impact.affected_entities_count, 'entity', 'entities')}, ` +
    `${plural(impact.total_dependent_count, 'dependent', 'dependents')}`
  )
}

export function summariseDiffEnrichment(
  data: Pick<TaskDiffEnrichmentResponse, 'smells_delta' | 'impact_summary' | 'degraded'>,
): DiffVerdict {
  const degraded = data.degraded ?? []
  const problems = data.smells_delta ?? []
  const reach = reachClause(data)

  // Order matters: an unread problem half outranks everything, because every other
  // line this function can produce would be a claim it has no grounds for.
  if (problems.length === 0 && degradedAbout(degraded, 'smell')) {
    const why = degraded.find((d) => !KNOWN_KINDS.has(d.kind) || SMELL_HALF.has(d.kind))
    return {
      tone: 'unread',
      verdict: 'problems not checked',
      tail: `${why?.detail || why?.kind || 'the enrichment is incomplete'} — an empty list here is not a clean bill`,
    }
  }

  if (problems.length === 0) {
    return { tone: 'clean', verdict: 'no known problems in the touched code', tail: reach }
  }

  const worst = worstSeverity(problems.map((s) => s.severity))
  const worstCount = worst
    ? problems.filter((s) => s.severity.toLowerCase() === worst).length
    : 0
  const headline = worst
    ? `${plural(problems.length, 'known problem', 'known problems')} in the touched code (${worstCount} ${worst})`
    : `${plural(problems.length, 'known problem', 'known problems')} in the touched code`

  return {
    tone: 'alarming',
    verdict: headline,
    // A partially-read enrichment with findings is still incomplete, and the
    // reader has to know the list may be short — otherwise the count reads as
    // the whole truth.
    tail: degraded.length > 0 ? `${reach} — the list is incomplete` : reach,
  }
}
