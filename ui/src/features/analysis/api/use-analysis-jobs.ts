import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { JobListResponse } from '@/types/api'

export function useAnalysisJobs(projectId: string | undefined) {
  return useQuery({
    queryKey: ['analysis-jobs', projectId],
    queryFn: async () => {
      const resp = await apiClient.get<JobListResponse>(
        `/projects/${projectId}/jobs`,
      )
      return resp.data
    },
    enabled: !!projectId,
    staleTime: 30_000,
  })
}
