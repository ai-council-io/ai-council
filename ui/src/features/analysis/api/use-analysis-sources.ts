import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { AnalysisSourcesResponse } from '@/types/api'

/**
 * Analysis sources (engines) registered for a project (source-first, ADR-040).
 *
 * Returns the native AI Council engine plus any external analyzers (SonarQube, …)
 * that have produced data. The start-analysis selector renders external sources
 * as opt-in toggles and stays hidden when none exist (optionality invariant).
 */
export function useAnalysisSources(projectId: string | undefined) {
  return useQuery({
    queryKey: ['analysis-sources', projectId],
    queryFn: async () => {
      const { data } = await apiClient.get<AnalysisSourcesResponse>(
        `/projects/${projectId}/analysis-sources`,
      )
      return data
    },
    enabled: !!projectId,
  })
}
