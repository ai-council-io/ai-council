import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Gauge } from 'lucide-react'
import { AnalysisDatingLine } from '@/components/common/AnalysisDatingLine'
import { cn } from '@/lib/utils'
import { datingOf } from '@/lib/analysis-provenance'
import { CoverageNotice } from './CoverageNotice'
import type { AnalysedUnit, AnalysisSource, MeasureItem } from '@/types/api'

type MetricKind = 'int' | 'percent' | 'rating' | 'debt' | 'distribution'

interface MetricMeta {
  label: string
  kind: MetricKind
  /** true → higher is better (for color); false → lower is better. */
  higherBetter?: boolean
}

// Known SonarQube metric_keys → display config. Unknown keys fall back to raw.
const METRIC_META: Record<string, MetricMeta> = {
  ncloc: { label: 'Lines of Code', kind: 'int' },
  complexity: { label: 'Cyclomatic Complexity', kind: 'int' },
  cognitive_complexity: { label: 'Cognitive Complexity', kind: 'int' },
  coverage: { label: 'Coverage', kind: 'percent', higherBetter: true },
  duplicated_lines_density: { label: 'Duplications', kind: 'percent', higherBetter: false },
  sqale_index: { label: 'Technical Debt', kind: 'debt' },
  reliability_rating: { label: 'Reliability', kind: 'rating' },
  security_rating: { label: 'Security', kind: 'rating' },
  // The same A–E letter the health score reads for Maintainability (SonarQube's SQALE rating).
  sqale_rating: { label: 'Maintainability', kind: 'rating' },
  ncloc_language_distribution: { label: 'Lines by language', kind: 'distribution' },
}

const RATING_LETTERS = ['A', 'B', 'C', 'D', 'E']

function formatInt(value: string): string {
  const n = Number(value)
  return Number.isFinite(n) ? n.toLocaleString('en-US') : value
}

function formatPercent(value: string): string {
  const n = Number(value)
  return Number.isFinite(n) ? `${n.toFixed(1)}%` : value
}

/** SonarQube sqale_index is in minutes; render as a readable duration. */
function formatDebt(value: string): string {
  const minutes = Number(value)
  if (!Number.isFinite(minutes)) return value
  if (minutes < 60) return `${Math.round(minutes)}min`
  const hours = Math.floor(minutes / 60)
  const mins = Math.round(minutes % 60)
  if (hours < 8) return mins ? `${hours}h ${mins}min` : `${hours}h`
  const days = Math.floor(hours / 8) // SonarQube uses an 8h workday
  const remHours = hours % 8
  return remHours ? `${days}d ${remHours}h` : `${days}d`
}

/** SonarQube's `lang=lines;lang=lines` → "py 603,628 · ts 119,816", most lines first. */
function formatDistribution(value: string): string {
  const parts = value.split(';').map((pair) => pair.split('='))
  if (parts.some((pair) => pair.length !== 2 || !Number.isFinite(Number(pair[1])))) return value
  return parts
    .sort((a, b) => Number(b[1]) - Number(a[1]))
    .map(([lang, lines]) => `${lang} ${Number(lines).toLocaleString('en-US')}`)
    .join(' · ')
}

/** SonarQube rating 1.0..5.0 → letter grade A..E. */
function ratingLetter(value: string): string {
  const n = Math.round(Number(value))
  return RATING_LETTERS[Math.min(Math.max(n, 1), 5) - 1] ?? value
}

function ratingColor(letter: string): string {
  if (letter === 'A' || letter === 'B') return 'text-green-700 dark:text-green-400'
  if (letter === 'C') return 'text-yellow-700 dark:text-yellow-400'
  return 'text-red-700 dark:text-red-400'
}

function percentColor(value: string, higherBetter: boolean): string {
  const n = Number(value)
  if (!Number.isFinite(n)) return ''
  const good = higherBetter ? n >= 70 : n <= 5
  const bad = higherBetter ? n < 40 : n > 20
  if (good) return 'text-green-700 dark:text-green-400'
  if (bad) return 'text-red-700 dark:text-red-400'
  return 'text-yellow-700 dark:text-yellow-400'
}

function renderValue(metricKey: string, value: string): { text: string; className: string } {
  const meta = METRIC_META[metricKey]
  if (!meta) return { text: value, className: '' }
  switch (meta.kind) {
    case 'int':
      return { text: formatInt(value), className: '' }
    case 'percent':
      return {
        text: formatPercent(value),
        className: percentColor(value, meta.higherBetter ?? true),
      }
    case 'debt':
      return { text: formatDebt(value), className: '' }
    case 'distribution':
      return { text: formatDistribution(value), className: 'text-sm font-normal' }
    case 'rating': {
      const letter = ratingLetter(value)
      return { text: letter, className: ratingColor(letter) }
    }
  }
}

function metricLabel(metricKey: string): string {
  return METRIC_META[metricKey]?.label ?? metricKey.replace(/_/g, ' ')
}

// A long value (a language distribution) wraps inside its own tile: unwrapped, it ran across the
// next tile and covered the Reliability letter (2026-10-21).
function MeasureTile({ metricKey, value }: { metricKey: string; value: string }) {
  const { text, className } = renderValue(metricKey, value)
  return (
    <div className="min-w-0 rounded-lg border p-3" data-testid={`measure-${metricKey}`}>
      <div className="text-xs text-muted-foreground">{metricLabel(metricKey)}</div>
      <div className={cn('text-lg font-semibold tabular-nums [overflow-wrap:anywhere]', className)}>{text}</div>
    </div>
  )
}

interface ExternalMeasuresProps {
  source: AnalysisSource
  projectId: string | undefined
  measures: MeasureItem[]
  /** The analysis each scan unit's values come from; empty when the source named none. */
  analyses: AnalysedUnit[]
  /** Whether that analysis is of the commit Council analysed (null: unknown). */
  current: boolean | null
}

/**
 * Project-level metrics from one external source (source-first, ADR-040). These
 * are complementary to the native ISO-25010 scores — coverage, duplications and
 * technical debt are things AI Council does not compute — shown alongside, never
 * merged. Values are SonarQube's project-wide aggregates (phase 2.2.b.1), not summed.
 * A coverage notice flags project languages this source does not analyze.
 */
export function ExternalMeasures({ source, projectId, measures, analyses, current }: ExternalMeasuresProps) {
  const items = measures.filter((m) => m.metric_key)
  if (items.length === 0) return null

  return (
    <Card data-testid="external-measures">
      <CardHeader className="pb-3">
        <CardTitle className="flex items-center gap-2 text-base">
          <Gauge className="h-4 w-4 text-muted-foreground" />
          {source.name} · Project Metrics
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        <AnalysisDatingLine
          source={source.name}
          dating={datingOf(analyses, current)}
          className="text-xs text-muted-foreground"
          testId="external-measures-analysis"
        />
        <CoverageNotice source={source} projectId={projectId} />
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
          {items.map((m) => (
            <MeasureTile key={m.metric_key} metricKey={m.metric_key!} value={m.value ?? ''} />
          ))}
        </div>
      </CardContent>
    </Card>
  )
}
