import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { MetricsDashboardResponse } from '@/types/api'

export function useQualityScores(projectId: string | undefined) {
  return useQuery({
    queryKey: ['quality-scores', projectId],
    queryFn: async () => {
      const resp = await apiClient.get<MetricsDashboardResponse>(
        `/projects/${projectId}/quality-scores`,
      )
      return resp.data
    },
    enabled: !!projectId,
    staleTime: 60_000,
  })
}
