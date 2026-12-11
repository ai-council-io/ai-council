import { Cpu, Plug, type LucideIcon } from 'lucide-react'

// Single source of truth for the Quality page's source-first visual vocabulary
// (ADR-040). Native AI Council issues and external findings share these tokens so
// the same severity always looks the same and source identity is consistent.

// The full normalized severity scale (providers.types.Severity): critical, high,
// medium, low, info. `info` is a real value an external engine can report, so it
// needs a badge, an accent and a rank like every other — otherwise it shows up in
// totals but has no tile and cannot be filtered.
const SEVERITY_BADGE_CLASS: Record<string, string> = {
  critical: 'bg-red-500/10 text-red-700 dark:text-red-400 border-red-500/20',
  high: 'bg-orange-500/10 text-orange-700 dark:text-orange-400 border-orange-500/20',
  medium: 'bg-yellow-500/10 text-yellow-700 dark:text-yellow-400 border-yellow-500/20',
  low: 'bg-gray-500/10 text-gray-700 dark:text-gray-400 border-gray-500/20',
  info: 'bg-sky-500/10 text-sky-700 dark:text-sky-400 border-sky-500/20',
}

/** Tailwind classes for a severity badge (unknown → medium). */
export function severityBadgeClass(severity: string): string {
  return SEVERITY_BADGE_CLASS[severity] ?? SEVERITY_BADGE_CLASS.medium
}

export interface SeverityAccent {
  /** Numeral tint. */
  text: string
  /** Status dot fill. */
  dot: string
  /** Surface + border for the tile when this severity is an active filter. */
  selected: string
}

// Number-tint, dot and selected-surface colors for severity stat tiles — the same
// red/orange/yellow/gray heat ramp as the badges (sky for `info`, which is off the
// ramp by design: it reports, it doesn't warn). The tiles double as the severity
// filter, so selection is expressed in the severity's OWN color rather than the
// app accent — the page already speaks this color language.
const SEVERITY_ACCENT: Record<string, SeverityAccent> = {
  critical: {
    text: 'text-red-600 dark:text-red-400',
    dot: 'bg-red-500',
    selected: 'border-red-500/50 bg-red-500/10',
  },
  high: {
    text: 'text-orange-600 dark:text-orange-400',
    dot: 'bg-orange-500',
    selected: 'border-orange-500/50 bg-orange-500/10',
  },
  medium: {
    text: 'text-yellow-600 dark:text-yellow-500',
    dot: 'bg-yellow-500',
    selected: 'border-yellow-500/50 bg-yellow-500/10',
  },
  low: {
    text: 'text-muted-foreground',
    dot: 'bg-muted-foreground/50',
    selected: 'border-muted-foreground/40 bg-muted-foreground/10',
  },
  info: {
    text: 'text-sky-600 dark:text-sky-400',
    dot: 'bg-sky-500',
    selected: 'border-sky-500/50 bg-sky-500/10',
  },
}

/** Numeral-tint, dot and selected-surface colors for a tile (unknown → neutral). */
export function severityAccent(severity: string): SeverityAccent {
  return (
    SEVERITY_ACCENT[severity] ?? {
      text: 'text-foreground',
      dot: 'bg-foreground/40',
      selected: 'border-foreground/40 bg-foreground/10',
    }
  )
}

const SEVERITY_RANK: Record<string, number> = {
  critical: 0,
  high: 1,
  medium: 2,
  low: 3,
  info: 4,
}

/** Sort rank for a severity, worst first (unknown sorts last). */
export function severityRank(severity: string): number {
  return SEVERITY_RANK[severity] ?? 5
}

const LANGUAGE_LABELS: Record<string, string> = {
  python: 'Python',
  php: 'PHP',
  typescript: 'TypeScript',
  javascript: 'JavaScript',
  csharp: 'C#',
  c: 'C',
  cpp: 'C++',
  go: 'Go',
  java: 'Java',
  kotlin: 'Kotlin',
  rust: 'Rust',
}

/** Friendly label for a parser-service language name (unknown → as-is). */
export function languageLabel(language: string): string {
  return LANGUAGE_LABELS[language] ?? language
}

const SMELL_TYPE_LABELS: Record<string, string> = {
  cyclic_dependency: 'Cyclic Dependencies',
  god_component: 'God Components',
  god_class: 'God Classes',
  long_method: 'Long Methods',
  too_many_parameters: 'Too Many Parameters',
  data_class: 'Data Classes',
  hub_like_dependency: 'Hub-like Dependencies',
  dense_structure: 'Dense Structures',
  unstable_interface: 'Unstable Interfaces',
  layer_violation: 'Layer Violations',
  excessive_inheritance: 'Excessive Inheritance',
}

/** Friendly label for a native smell type (unknown → de-underscored). */
export function smellLabel(type: string): string {
  return SMELL_TYPE_LABELS[type] ?? type.replace(/_/g, ' ')
}

export interface SourceKindMeta {
  label: string
  Icon: LucideIcon
  badgeVariant: 'secondary' | 'outline'
}

/** Consistent visual identity for an analysis source by kind (native vs external). */
export function sourceKindMeta(kind: string): SourceKindMeta {
  return kind === 'native'
    ? { label: 'native', Icon: Cpu, badgeVariant: 'secondary' }
    : { label: 'external', Icon: Plug, badgeVariant: 'outline' }
}
