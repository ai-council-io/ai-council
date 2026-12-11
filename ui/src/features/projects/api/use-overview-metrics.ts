import { useMemo } from 'react'

import { useProjectStats } from '@/features/explorer/api/use-project-stats'
import { useSmells } from '@/features/quality/api/use-smells'
import { useFindings } from '@/features/quality/api/use-findings'
import { useAnalysisSources } from '@/features/analysis/api/use-analysis-sources'
import { toUnifiedProblems } from '@/features/quality/lib/unified-problems'
import type { AnalysisSource } from '@/types/api'
import { PACKAGE_LABELS } from '@/lib/graph-labels'

const TOP_KIND_LIMIT = 5

/**
 * The numbers the project overview is built from: graph counts plus the
 * unified issue set across all analysis sources (source-first, ADR-040).
 *
 * Shared by the metric tiles and the explore grid so the two can never
 * disagree on "how many issues". Every underlying query is a react-query
 * cache hit for the second caller, so calling this twice on one page costs
 * nothing.
 */
export function useProjectOverviewMetrics(projectId: string) {
  const { data: stats, isLoading: statsLoading } = useProjectStats(projectId)
  const { data: smellsData, isLoading: smellsLoading } = useSmells(projectId)
  const { data: findingsData, isLoading: findingsLoading } = useFindings(projectId)
  const { data: sourcesData } = useAnalysisSources(projectId)

  // With no external source there are no findings, so this is exactly the
  // native smell set — counts and items are unchanged for native-only
  // projects (optionality).
  const sourceNameById = useMemo(() => sourceNames(sourcesData?.sources), [sourcesData])

  const problems = useMemo(
    () => toUnifiedProblems(smellsData?.smells ?? [], findingsData?.findings ?? [], sourceNameById),
    [smellsData, findingsData, sourceNameById],
  )

  const criticalCount = useMemo(
    () => problems.filter((p) => p.severity === 'critical').length,
    [problems],
  )

  // Top issue kinds across sources, by frequency (native + external mixed).
  const topKinds = useMemo(() => {
    const grouped = new Map<string, number>()
    for (const p of problems) grouped.set(p.label, (grouped.get(p.label) ?? 0) + 1)
    return [...grouped.entries()]
      .sort((a, b) => b[1] - a[1])
      .slice(0, TOP_KIND_LIMIT)
      .map(([label, count]) => ({ label, count }))
  }, [problems])

  const nodesByType = stats?.nodes_by_type ?? {}

  return {
    isLoading: statsLoading || smellsLoading || findingsLoading,
    totalNodes: stats?.total_nodes ?? 0,
    nodesByType,
    packageCount: PACKAGE_LABELS.reduce((sum, t) => sum + (nodesByType[t] ?? 0), 0),
    classCount: nodesByType['Class'] ?? 0,
    issuesCount: problems.length,
    criticalCount,
    topKinds,
    sourceNameById,
  }
}

/** Display name per source id — what a problem's source and a health rating are labelled with. */
function sourceNames(sources: AnalysisSource[] | undefined): Record<string, string> {
  const names: Record<string, string> = {}
  for (const s of sources ?? []) names[s.source_id] = s.name
  return names
}
