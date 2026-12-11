import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { MeasuresResponse } from '@/types/api'

/**
 * Project-level external measures (source-first, ADR-040) — SonarQube's
 * project-wide aggregates (coverage, duplications, ratings, ncloc, debt),
 * computed by the engine itself. Empty when no external source has run, so the
 * Metrics-tab panel stays hidden (optionality invariant).
 */
export function useMeasures(projectId: string | undefined) {
  return useQuery({
    queryKey: ['measures', projectId],
    queryFn: async () => {
      const { data } = await apiClient.get<MeasuresResponse>(
        `/projects/${projectId}/measures`,
      )
      return data
    },
    enabled: !!projectId,
    staleTime: 60_000,
  })
}
