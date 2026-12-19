import { useState } from 'react'
import { useParams } from 'react-router'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { ExplainPanel } from '@/components/common/ExplainPanel'
import { useQualityScores } from '../api/use-quality-scores'
import { useMeasures } from '../api/use-measures'
import { useHealthScore } from '@/features/projects/api/use-health-score'
import { currentnessBySource } from '@/lib/analysis-provenance'
import { useAnalysisSources } from '@/features/analysis/api/use-analysis-sources'
import { FitnessFunctionCard } from './FitnessFunctionCard'
import { ExternalMeasures } from './ExternalMeasures'
import { Gauge, ChevronDown, ChevronRight } from 'lucide-react'
import { EmptyState } from '@/components/common/EmptyState'
import type { AnalysisSource, QualityScore, ConventionsSummary } from '@/types/api'

const NOT_MEASURED = 'Not measured'

// An unmeasured score gets a NEUTRAL colour, never red. Red is a verdict, and
// the whole point of nullable scores is that no verdict was reached.
function scoreColor(score: number | null): string {
  if (score === null) return 'bg-muted-foreground/25'
  if (score >= 0.7) return 'bg-green-500'
  if (score >= 0.4) return 'bg-yellow-500'
  return 'bg-red-500'
}

function scoreTextColor(score: number | null): string {
  if (score === null) return 'text-muted-foreground'
  if (score >= 0.7)
    return 'text-green-700 dark:text-green-400'
  if (score >= 0.4)
    return 'text-yellow-700 dark:text-yellow-400'
  return 'text-red-700 dark:text-red-400'
}

function scoreLabel(score: number | null): string {
  return score === null ? NOT_MEASURED : `${(score * 100).toFixed(0)}%`
}

/** Average of the sub-scores that were actually measured, or null if none were. */
function measuredAverage(subs: QualityScore[]): number | null {
  const measured = subs.filter((s): s is QualityScore & { score: number } => s.score !== null)
  if (measured.length === 0) return null
  return measured.reduce((a, s) => a + s.score, 0) / measured.length
}

/** The attribute's own row: L9 writes it with sub_attribute 'overall' (a string, not null). */
function isOwnScore(qs: QualityScore): boolean {
  return !qs.sub_attribute || qs.sub_attribute === 'overall'
}

/**
 * What a score stands on, or why an attribute has none — the sentence L9 writes into the
 * evidence (`basis` for reliability's package counts, `reason` for security's absence).
 */
function scoreNote(qs: QualityScore | null): string | null {
  if (!qs) return null
  const text = qs.score === null ? qs.evidence?.reason : qs.evidence?.basis
  return typeof text === 'string' && text ? text : null
}

function QualityBar({
  attribute,
  score,
  subScores,
  note,
  projectId,
}: {
  attribute: string
  score: number | null
  subScores: QualityScore[]
  note: string | null
  projectId?: string
}) {
  const [expanded, setExpanded] = useState(false)

  return (
    <div className="space-y-1">
      <button
        className="w-full flex items-center gap-3 hover:bg-muted/30 rounded p-1 transition-colors"
        onClick={() => subScores.length > 0 && setExpanded(!expanded)}
      >
        {subScores.length > 0 ? (
          expanded ? (
            <ChevronDown className="h-3.5 w-3.5 text-muted-foreground" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 text-muted-foreground" />
          )
        ) : (
          <span className="w-3.5" />
        )}
        <span className="text-sm font-medium capitalize flex-1 text-left">
          {attribute}
        </span>
        <span className={`text-sm font-semibold tabular-nums ${scoreTextColor(score)}`}>
          {scoreLabel(score)}
        </span>
      </button>
      <div className="ml-7 h-2 bg-muted rounded-full overflow-hidden">
        <div
          className={`h-full rounded-full transition-all ${scoreColor(score)}`}
          style={{ width: `${(score ?? 0) * 100}%` }}
        />
      </div>
      {note && <p className="ml-7 text-xs text-muted-foreground">{note}</p>}
      {expanded && subScores.length > 0 && (
        <div className="ml-7 mt-2 space-y-2 pb-2">
          {subScores.map((sub) => (
            <div key={sub.sub_attribute} className="space-y-0.5">
              <div className="flex justify-between text-xs">
                <span className="text-muted-foreground capitalize">
                  {sub.sub_attribute}
                </span>
                <span className={`font-medium tabular-nums ${scoreTextColor(sub.score)}`}>
                  {scoreLabel(sub.score)}
                </span>
              </div>
              <div className="h-1 bg-muted rounded-full overflow-hidden">
                <div
                  className={`h-full rounded-full ${scoreColor(sub.score)}`}
                  style={{ width: `${(sub.score ?? 0) * 100}%` }}
                />
              </div>
            </div>
          ))}
        </div>
      )}
      {score !== null && score < 0.7 && projectId && (
        <div className="ml-7">
          <ExplainPanel
            projectId={projectId}
            question={`${attribute} quality metric`}
          />
        </div>
      )}
    </div>
  )
}

/**
 * Each score beside what it stands on. A score nothing could measure (JavaScript cannot state
 * a type) reads "Not measured" in a neutral tone — never 0%, which would claim a verdict.
 */
function ConventionsSection({ conventions }: { conventions: ConventionsSummary }) {
  const items = [
    {
      label: 'Type Hint Coverage',
      value: conventions.type_hint_coverage,
      basis: countOf(conventions.type_hint_measured, 'function', 'functions'),
    },
    {
      label: 'Docstring Coverage',
      value: conventions.docstring_coverage,
      basis: countOf(conventions.docstring_applicable, 'public entity', 'public entities'),
    },
    {
      label: 'Naming Style Score',
      value: conventions.naming_style_score,
      basis: countOf(conventions.naming_judged, 'name', 'names'),
    },
  ]

  return (
    <div className="space-y-3">
      {items.map((item) => (
        <div key={item.label} className="space-y-1">
          <div className="flex items-baseline justify-between gap-3 text-sm">
            <span>
              {item.label}
              <span className="ml-2 text-xs text-muted-foreground">
                {item.value === null ? 'nothing here could be measured' : `over ${item.basis}`}
              </span>
            </span>
            <span className={`font-medium tabular-nums ${scoreTextColor(item.value)}`}>
              {scoreLabel(item.value)}
            </span>
          </div>
          <div className="h-2 bg-muted rounded-full overflow-hidden">
            <div
              className={`h-full rounded-full ${scoreColor(item.value)}`}
              style={{ width: `${(item.value ?? 0) * 100}%` }}
            />
          </div>
        </div>
      ))}
    </div>
  )
}

function countOf(count: number, one: string, many: string): string {
  return `${count.toLocaleString()} ${count === 1 ? one : many}`
}

/** The source a measure set came from; one the listing does not know is named by its id. */
function sourceById(sources: AnalysisSource[] | undefined, sourceId: string): AnalysisSource {
  return sources?.find((s) => s.source_id === sourceId)
    ?? { source_id: sourceId, name: sourceId, kind: 'external', finding_count: 0 }
}

// A status nobody measured is neither green nor red.
function fitnessBadgeClass(status: string): string {
  if (status === 'fail') return 'border-red-300 text-red-700 dark:text-red-400'
  if (status === 'warning') return 'border-yellow-300 text-yellow-700 dark:text-yellow-400'
  if (status === 'pass') return 'border-green-300 text-green-700 dark:text-green-400'
  return 'text-muted-foreground'
}

export function MetricsTab() {
  const { id: projectId } = useParams<{ id: string }>()
  const { data, isLoading, error } = useQualityScores(projectId)
  const { data: measuresData } = useMeasures(projectId)
  const { data: health } = useHealthScore(projectId)
  const { data: sourcesData } = useAnalysisSources(projectId)

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-64">
        <LoadingSpinner />
      </div>
    )
  }

  if (error || !data) {
    return (
      <div className="text-destructive">Failed to load metrics data</div>
    )
  }

  // Group quality scores by attribute
  const grouped = new Map<string, { top: QualityScore | null; subs: QualityScore[] }>()
  for (const qs of data.quality_scores) {
    const entry = grouped.get(qs.attribute) ?? { top: null, subs: [] }
    if (isOwnScore(qs)) entry.top = qs
    else entry.subs.push(qs)
    grouped.set(qs.attribute, entry)
  }

  const measuresBySource = measuresData?.by_source ?? {}
  const hasExternalMeasures = (measuresData?.total ?? 0) > 0
  // Whether a source's analysis is of the commit Council analysed: graph-service decides it once,
  // in the health score (the only reader holding both commits), and this panel reads that answer.
  const currentBySource = currentnessBySource(health?.provenance)

  const isEmpty =
    data.quality_scores.length === 0 &&
    data.fitness_functions.length === 0 &&
    !data.conventions &&
    !hasExternalMeasures

  return (
    <div className="space-y-6" data-testid="metrics-tab">
      {isEmpty && (
        <EmptyState
          icon={<Gauge className="h-10 w-10" />}
          title="No metrics data"
          description="Run a full analysis (L1-L9) to generate quality metrics and fitness functions."
          projectId={projectId}
          compact
        />
      )}

      {/* Quality Scores */}
      {grouped.size > 0 && (
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-base">
              ISO 25010 Quality Scores
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            {Array.from(grouped.entries()).map(([attr, { top, subs }]) => (
              <QualityBar
                key={attr}
                attribute={attr}
                score={top?.score ?? measuredAverage(subs)}
                subScores={subs}
                note={scoreNote(top)}
                projectId={projectId}
              />
            ))}
          </CardContent>
        </Card>
      )}

      {/* Fitness Functions */}
      {data.fitness_functions.length > 0 && (
        <Card>
          <CardHeader className="pb-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <CardTitle className="text-base">Fitness Functions</CardTitle>
              <div className="flex min-w-0 flex-wrap gap-2">
                {Object.entries(data.fitness_summary).map(([status, count]) => (
                  <Badge
                    key={status}
                    variant="outline"
                    className={`text-xs ${fitnessBadgeClass(status)}`}
                  >
                    {count} {status.replace('_', ' ')}
                  </Badge>
                ))}
              </div>
            </div>
          </CardHeader>
          <CardContent>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {data.fitness_functions.map((ff) => (
                <FitnessFunctionCard key={ff.name} item={ff} projectId={projectId} />
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      {/* Conventions */}
      {data.conventions && (
        <Card>
          <CardHeader className="pb-3">
            <CardTitle className="text-base">Code Conventions</CardTitle>
          </CardHeader>
          <CardContent>
            <ConventionsSection conventions={data.conventions} />
          </CardContent>
        </Card>
      )}

      {/* External project metrics (source-first, ADR-040) — shown alongside the
          native scores, never merged. Hidden entirely when no external source. */}
      {Object.entries(measuresBySource).map(([sourceId, measures]) => (
        <ExternalMeasures
          key={sourceId}
          source={sourceById(sourcesData?.sources, sourceId)}
          projectId={projectId}
          measures={measures}
          analyses={measuresData?.analyses[sourceId] ?? []}
          current={currentBySource[sourceId] ?? null}
        />
      ))}
    </div>
  )
}
