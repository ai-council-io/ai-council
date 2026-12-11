import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ProjectStatsResponse } from '@/types/api'

export function useProjectStats(projectId: string | undefined) {
  return useQuery({
    queryKey: ['project-stats', projectId],
    queryFn: async () => {
      const resp = await apiClient.get<ProjectStatsResponse>(`/projects/${projectId}/stats`)
      return resp.data
    },
    enabled: !!projectId,
    staleTime: 60_000,
  })
}
