import type { AffectedEntity, ArchSmellItem, FindingItem } from '@/types/api'
import type { AnalysisDating } from '@/lib/analysis-provenance'
import { findingTitle, humanizeCategory } from '@/features/review/lib/finding-text'
import { severityRank, smellLabel } from './source-display'

// Unified problem model (source-first, ADR-040). Native AI Council smells and
// external findings are normalised onto ONE shape so the Quality → Issues view
// can present a single ranked list with shared category chips — source is just
// metadata (a badge), never a structural divider.

export const NATIVE_SOURCE = 'ai-council'
/** The source every review finding carries — a model's judgement of a change (ADR-162). */
export const REVIEW_SOURCE = 'model'

/**
 * Who reported a problem: Council's own analysis, an external engine, or the
 * reviewer of a change. Three, not two: a review finding is neither measured by
 * the analyser nor reported by an installed engine, and drawing it as either
 * would put its judgement under someone else's name.
 */
export type SourceKind = 'native' | 'external' | 'review'

export interface UnifiedProblem {
  source: string // 'ai-council' | 'model' | external source_id
  scan?: AnalysisDating
  sourceLabel: string // 'AI Council' | 'AI review' | source name
  sourceKind: SourceKind
  severity: string
  category: string // normalised: vulnerability|security_hotspot|bug|architecture|code_smell
  kind: string // smell_type | rule_id
  label: string // display label for the kind
  message: string
  /** The reviewer's name for a review finding; empty for every other source. */
  title: string
  /** `branch` when the row came from the branch the reader chose, else `base`. */
  origin: 'base' | 'branch'
  filePath: string | null
  line: number | null
  affected: AffectedEntity[]
}

// Native uses "code" for code smells; external engines use "code_smell" — same
// concept. Map onto one axis so the chips are genuinely shared across sources.
const CATEGORY_ALIASES: Record<string, string> = { code: 'code_smell' }

export function normalizeCategory(raw: string | null | undefined): string {
  const c = (raw ?? '').toLowerCase()
  return CATEGORY_ALIASES[c] ?? (c || 'other')
}

interface CategoryMeta {
  label: string
  rank: number
}

// Security/reliability first — what an external engine adds over native
// architectural analysis — then architecture, then the (largest) code-smell pile.
// Review findings share ONE chip whatever topic the model named: those topics are
// free words (security, testing, correctness…), and a chip per word would scatter
// one reviewer's judgements across a row of one-count chips. The topic stays on
// the row. Ranked after bugs: a judgement on a change a person is about to merge.
export const REVIEW_CATEGORY = 'ai_review'

const CATEGORY_META: Record<string, CategoryMeta> = {
  vulnerability: { label: 'Vulnerabilities', rank: 0 },
  security_hotspot: { label: 'Security Hotspots', rank: 1 },
  bug: { label: 'Bugs', rank: 2 },
  [REVIEW_CATEGORY]: { label: 'AI review', rank: 3 },
  architecture: { label: 'Architecture', rank: 4 },
  code_smell: { label: 'Code Smells', rank: 5 },
}

export function categoryMeta(category: string): CategoryMeta {
  return CATEGORY_META[category] ?? { label: category.replace(/_/g, ' ') || 'Other', rank: 9 }
}

function compareProblems(a: UnifiedProblem, b: UnifiedProblem): number {
  const bySeverity = severityRank(a.severity) - severityRank(b.severity)
  if (bySeverity !== 0) return bySeverity
  const byCategory = categoryMeta(a.category).rank - categoryMeta(b.category).rank
  if (byCategory !== 0) return byCategory
  return (a.filePath ?? '').localeCompare(b.filePath ?? '')
}

function nativeToUnified(s: ArchSmellItem): UnifiedProblem {
  return {
    source: NATIVE_SOURCE,
    sourceLabel: 'AI Council',
    sourceKind: 'native',
    severity: s.severity,
    category: normalizeCategory(s.category),
    kind: s.type,
    label: smellLabel(s.type),
    message: s.description,
    title: '',
    // Smells are not read by branch: every one is the base's.
    origin: 'base',
    filePath: s.file_path,
    line: s.start_line,
    affected: s.affected_entities,
  }
}

/**
 * A review finding: named by the reviewer's title (by its topic when it was stored
 * before titles), its judgement as the message, and the model's topic as the kind.
 * The title never becomes the kind LABEL: the dashboard's Top Issues groups by
 * kind, and one finding's title would name the whole group.
 */
function reviewToUnified(f: FindingItem): UnifiedProblem {
  const topic = f.category ?? f.rule_id ?? ''
  return {
    source: REVIEW_SOURCE,
    sourceLabel: 'AI review',
    sourceKind: 'review',
    severity: f.severity,
    category: REVIEW_CATEGORY,
    kind: topic,
    label: topic ? humanizeCategory(topic) : 'AI review',
    message: f.message ?? '',
    title: findingTitle({ title: f.title ?? '', category: topic, rule: f.rule_id ?? '' }),
    origin: f.origin === 'branch' ? 'branch' : 'base',
    filePath: f.file_path,
    line: f.line,
    affected: [],
  }
}

function findingToUnified(
  f: FindingItem,
  sourceNameById: Record<string, string>,
): UnifiedProblem {
  if (f.source === REVIEW_SOURCE) return reviewToUnified(f)
  const category = normalizeCategory(f.category)
  return {
    source: f.source,
    sourceLabel: sourceNameById[f.source] ?? f.source,
    sourceKind: 'external',
    scan: {
      revision: f.revision ?? null,
      analyzed_at: f.analyzed_at ?? null,
      pulled_at: null,
      current: f.current ?? null,
    },
    severity: f.severity,
    category,
    kind: f.rule_id ?? '',
    // Prefer the human rule name ("Cognitive Complexity …") over the bare rule
    // id; fall back to the id, then the category, so the label is never empty.
    label: f.rule_name ?? f.rule_id ?? categoryMeta(category).label,
    message: f.message ?? '',
    title: '',
    origin: f.origin === 'branch' ? 'branch' : 'base',
    filePath: f.file_path,
    line: f.line,
    affected: [],
  }
}

/** Merge native smells and external findings into one severity-ranked list. */
export function toUnifiedProblems(
  smells: ArchSmellItem[],
  findings: FindingItem[],
  sourceNameById: Record<string, string> = {},
): UnifiedProblem[] {
  return [
    ...smells.map(nativeToUnified),
    ...findings.map((f) => findingToUnified(f, sourceNameById)),
  ].sort(compareProblems)
}

export interface CategoryFacet {
  category: string
  label: string
  count: number
}

/**
 * Category chips, ordered by concern (vulnerabilities first), with counts.
 *
 * WHICH chips exist comes from `base`; the COUNT on each comes from `scope` —
 * the same base/scope split the severity tiles use, so the two facets can
 * cross-filter without either row rearranging itself as you click.
 */
export function categoryFacets(
  base: UnifiedProblem[],
  scope: UnifiedProblem[] = base,
): CategoryFacet[] {
  const counts = new Map<string, number>()
  for (const p of base) counts.set(p.category, 0)
  for (const p of scope) {
    if (counts.has(p.category)) counts.set(p.category, counts.get(p.category)! + 1)
  }
  return [...counts.entries()]
    .map(([category, count]) => ({ category, label: categoryMeta(category).label, count }))
    .sort((a, b) => categoryMeta(a.category).rank - categoryMeta(b.category).rank)
}
