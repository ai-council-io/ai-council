import { Link, useParams } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { cn } from '@/lib/utils'
import { AnalysisDatingLine } from '@/components/common/AnalysisDatingLine'
import type { DimensionProvenance, ExternalRating, HealthScoreResponse } from '@/types/api'
import { useHealthScore } from '@/features/projects/api/use-health-score'
import { useProjectOverviewMetrics } from '../api/use-overview-metrics'
import { PACKAGE_LABELS } from '@/lib/graph-labels'
import {
  Activity, Package, Code2, FunctionSquare, FileCode,
  AlertTriangle, Shield, ChevronRight, HeartPulse,
} from 'lucide-react'

interface ProjectOverviewStatsProps {
  projectId: string
  onStartAnalysis: () => void
}

const STAT_KEYS: Array<{ types: readonly string[]; label: string; icon: React.ReactNode }> = [
  { types: PACKAGE_LABELS, label: 'Packages', icon: <Package className="h-4 w-4" /> },
  { types: ['Class'], label: 'Classes', icon: <Code2 className="h-4 w-4" /> },
  { types: ['Function'], label: 'Functions', icon: <FunctionSquare className="h-4 w-4" /> },
  { types: ['File'], label: 'Files', icon: <FileCode className="h-4 w-4" /> },
]

const BAR_COLORS = ['bg-red-500', 'bg-amber-500', 'bg-sky-500', 'bg-sky-400', 'bg-sky-300']

const HEALTH_COLORS: Record<string, { ring: string; text: string; bg: string }> = {
  green: { ring: 'ring-green-500/30', text: 'text-green-500', bg: 'bg-green-500/10' },
  yellow: { ring: 'ring-amber-500/30', text: 'text-amber-500', bg: 'bg-amber-500/10' },
  red: { ring: 'ring-red-500/30', text: 'text-red-500', bg: 'bg-red-500/10' },
}

// The four ISO 25010 dimensions of the health score (source-first, ADR-040). Each is shown in
// the form of whoever decided it — Council's share as a percentage, an external rating as its
// letter — tinted by how good it is, so a weak dimension reads at a glance.
const BREAKDOWN_LABELS: Array<{ key: 'maintainability' | 'reliability' | 'security' | 'structure'; label: string }> = [
  { key: 'maintainability', label: 'Maintainability' },
  { key: 'reliability', label: 'Reliability' },
  { key: 'security', label: 'Security' },
  { key: 'structure', label: 'Packages outside DSM cyclic groups' },
]

// A dimension nothing measured (security without SonarQube: nothing native inspects code for
// vulnerabilities) is null. It reads "not measured" in a neutral tone — never 0% and never red.
const NOT_MEASURED_HEALTH = { ring: 'ring-muted-foreground/20', text: 'text-muted-foreground', bg: 'bg-muted' }

function dimensionTint(value: number | null): string {
  if (value === null) return 'text-muted-foreground italic'
  if (value >= 0.7) return 'text-green-600 dark:text-green-400'
  if (value >= 0.4) return 'text-amber-600 dark:text-amber-400'
  return 'text-red-600 dark:text-red-400'
}

/**
 * State of the code: health score, graph counts, and the issue kinds that
 * dominate. Navigation into each surface lives in `ProjectExploreGrid`, which
 * the page places full-width below — this component is the reading, not the
 * routing.
 */
export function ProjectOverviewStats({ projectId, onStartAnalysis }: ProjectOverviewStatsProps) {
  const { id } = useParams<{ id: string }>()
  const { data: healthData } = useHealthScore(projectId)
  const {
    isLoading,
    totalNodes,
    nodesByType,
    issuesCount,
    criticalCount,
    topKinds,
    sourceNameById,
  } = useProjectOverviewMetrics(projectId)

  if (isLoading) {
    return (
      <div className="flex justify-center py-4">
        <LoadingSpinner size={20} />
      </div>
    )
  }

  if (totalNodes === 0) {
    return (
      <div className="flex flex-col items-center gap-3 rounded-lg border border-dashed py-10 text-center">
        <p className="text-sm text-muted-foreground">
          No analysis data available. Run an analysis to see project metrics.
        </p>
        <Button variant="outline" onClick={onStartAnalysis}>
          <Activity className="mr-2 h-4 w-4" />
          Run Analysis
        </Button>
      </div>
    )
  }

  const maxKindCount = topKinds.length > 0 ? topKinds[0].count : 1
  const basePath = `/projects/${id}`

  const healthScore = typeof healthData?.score === 'number' ? healthData.score : null
  const hc = !healthData
    ? null
    : healthScore === null
      ? NOT_MEASURED_HEALTH
      : HEALTH_COLORS[healthData.color ?? ''] ?? HEALTH_COLORS.yellow

  return (
    <div className="space-y-6">
      {/* Health Score */}
      {healthData && hc && (
        <div className="rounded-lg border bg-card p-5" data-testid="health-score">
          <div className="flex items-center gap-5">
            <div
              className={cn(
                'flex h-16 w-16 shrink-0 items-center justify-center rounded-full ring-4',
                hc.ring,
                hc.bg,
              )}
            >
              <span className={cn('text-2xl font-bold tabular-nums', hc.text)}>
                {healthScore === null ? '—' : healthScore.toFixed(1)}
              </span>
            </div>
            <div className="flex-1 min-w-0">
              <p className="text-sm font-medium flex items-center gap-1.5 mb-2">
                <HeartPulse className={cn('h-4 w-4', hc.text)} />
                Health Score
                {healthScore === null && (
                  <span className="text-xs font-normal text-muted-foreground">
                    · Not measured — no dimension could be measured
                  </span>
                )}
              </p>
              <HealthBreakdown health={healthData} sourceNameById={sourceNameById} />
            </div>
          </div>
        </div>
      )}

      {/* Key Stats */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4" data-testid="overview-stats">
        {STAT_KEYS.map(({ types, label, icon }) => {
          const value = types.reduce((sum, t) => sum + (nodesByType[t] ?? 0), 0)
          return (
            <div
              key={label}
              className="rounded-lg border bg-card p-4 transition-colors hover:border-primary/30"
            >
              <div className="flex items-center gap-2 text-muted-foreground mb-2">
                {icon}
                <span className="text-xs font-medium uppercase tracking-wider">{label}</span>
              </div>
              <p className="text-3xl font-bold tabular-nums tracking-tight">
                {fmt(value)}
              </p>
            </div>
          )
        })}
      </div>

      {/* Top Issues — unified across sources (source-first, ADR-040) */}
      {topKinds.length > 0 && (
        <div className="rounded-lg border bg-card p-4 space-y-3" data-testid="overview-top-issues">
          <div className="flex items-center justify-between">
            <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground flex items-center gap-2">
              <AlertTriangle className="h-3.5 w-3.5" />
              Top Issues
            </p>
            <div className="flex items-center gap-2">
              {/* Critical findings (e.g. external vulnerabilities) are low-count
                  but high-stakes — surface them explicitly so they aren't buried
                  under the high-frequency code smells. */}
              {criticalCount > 0 && (
                <Link
                  to={`${basePath}/quality`}
                  className="inline-flex items-center gap-1 rounded-full border border-red-500/30 bg-red-500/10 px-2 py-0.5 text-[10px] font-medium text-red-600 transition-colors hover:bg-red-500/20 dark:text-red-400"
                >
                  <Shield className="h-3 w-3" />
                  {criticalCount} critical
                </Link>
              )}
              <Link
                to={`${basePath}/quality`}
                className="text-xs text-primary hover:underline flex items-center gap-1"
              >
                View all {issuesCount}
                <ChevronRight className="h-3 w-3" />
              </Link>
            </div>
          </div>
          <div className="space-y-2.5">
            {topKinds.map((kind, idx) => {
              const barColor = BAR_COLORS[idx] ?? BAR_COLORS[BAR_COLORS.length - 1]
              const pct = Math.max((kind.count / maxKindCount) * 100, 4)
              return (
                <div key={kind.label} className="flex items-center gap-3">
                  <span className="text-sm w-44 truncate shrink-0" title={kind.label}>{kind.label}</span>
                  <div className="flex-1 h-2 rounded-full bg-muted overflow-hidden">
                    <div
                      className={cn('h-full rounded-full', barColor)}
                      style={{ width: `${pct}%` }}
                    />
                  </div>
                  <Badge variant="outline" className="text-[10px] tabular-nums font-mono shrink-0 min-w-[3rem] justify-center">
                    {kind.count}
                  </Badge>
                </div>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

// A source's rating is a LETTER, not a share: E means one blocker anywhere in the project, so
// "0%" told the reader something nobody measured (2026-10-21).
function letterTint(rating: string | null): string {
  if (rating === 'A' || rating === 'B') return 'text-green-600 dark:text-green-400'
  if (rating === 'C') return 'text-amber-600 dark:text-amber-400'
  if (rating === 'D' || rating === 'E') return 'text-red-600 dark:text-red-400'
  return 'text-muted-foreground'
}

function percent(value: number | null): string {
  return value === null ? 'not measured' : `${Math.round(value * 100)}%`
}

interface HealthBreakdownProps {
  health: HealthScoreResponse
  sourceNameById: Record<string, string>
}

/** The four dimensions, and how many critical issues come from a scan of another commit. */
function HealthBreakdown({ health, sourceNameById }: HealthBreakdownProps) {
  const { breakdown } = health
  return (
    <>
      {/* One column on a phone: beside the score ring a half-width column is ~90 px, too narrow for
          a rating's source and the line naming its scan (measured at 390 px, 2026-10-21). */}
      <div className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-4">
        {BREAKDOWN_LABELS.map(({ key, label }) => (
          <HealthDimension
            key={key}
            dimension={key}
            label={label}
            value={breakdown[key]}
            provenance={health.provenance[key]}
            sourceNameById={sourceNameById}
          />
        ))}
      </div>
      {breakdown.critical_issues_not_current > 0 && (
        <p className="mt-2 text-[11px] leading-snug text-amber-600 dark:text-amber-400" data-testid="health-critical-not-current">
          {notCurrentShare(breakdown.critical_issues_not_current, breakdown.critical_issues)} critical
          issues come from an external scan not confirmed for this commit
        </p>
      )}
    </>
  )
}

function notCurrentShare(notCurrent: number, total: number): string {
  return notCurrent === total ? `All ${total}` : `${notCurrent} of the ${total}`
}

interface HealthDimensionProps {
  dimension: string
  label: string
  value: number | null
  provenance: DimensionProvenance
  sourceNameById: Record<string, string>
}

/**
 * One dimension in the form of whoever decided it: a share from Council's own analysis, or the
 * external source's letter. Beneath it, what the other side said and which commit the external
 * scan describes — a rating of another commit still counts in the score (the owner's decision,
 * 2026-10-21), so the screen has to say so.
 */
function HealthDimension({ dimension, label, value, provenance, sourceNameById }: HealthDimensionProps) {
  const external = provenance.external
  const sourceName = external ? (sourceNameById[external.source] ?? external.source) : ''
  const decidedExternally = external !== null && provenance.decided_by === external.source
  return (
    <div className="min-w-0" data-testid={`health-dimension-${dimension}`}>
      <div className="flex flex-wrap items-baseline gap-x-1.5">
        <span className="text-xs text-muted-foreground">{label}</span>
        {decidedExternally ? (
          <span className="flex items-baseline gap-1">
            <span className={cn('text-xs font-semibold', letterTint(external.rating))}>{external.rating ?? '?'}</span>
            <span className="text-[11px] text-muted-foreground">{sourceName}</span>
          </span>
        ) : (
          <span className={cn('text-xs font-medium tabular-nums', dimensionTint(value))}>{percent(value)}</span>
        )}
      </div>
      {external && (
        <ProvenanceLines
          dimension={dimension}
          external={external}
          sourceName={sourceName}
          other={decidedExternally ? `AI Council ${percent(provenance.native)}` : `${sourceName} ${external.rating ?? '?'}`}
        />
      )}
    </div>
  )
}

interface ProvenanceLinesProps {
  dimension: string
  external: ExternalRating
  sourceName: string
  /** What the side that did NOT decide said: Council's share, or the source's letter. */
  other: string
}

function ProvenanceLines({ dimension, external, sourceName, other }: ProvenanceLinesProps) {
  return (
    <div className="text-[11px] leading-snug text-muted-foreground" data-testid={`health-provenance-${dimension}`}>
      <p>{other}</p>
      <AnalysisDatingLine source={sourceName} dating={external} />
    </div>
  )
}

function fmt(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return String(n)
}
