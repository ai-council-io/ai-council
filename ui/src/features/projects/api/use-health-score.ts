import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { HealthScoreResponse } from '@/types/api'

export function useHealthScore(projectId: string | undefined) {
  return useQuery({
    queryKey: ['health-score', projectId],
    queryFn: async () => {
      const resp = await apiClient.get<HealthScoreResponse>(
        `/projects/${projectId}/health-score`,
      )
      return resp.data
    },
    enabled: !!projectId,
    staleTime: 60_000,
    retry: 1,
  })
}
