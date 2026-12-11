import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ArchitectureResponse } from '@/types/api'

export function useArchitecture(projectId: string | undefined) {
  return useQuery({
    queryKey: ['architecture', projectId],
    queryFn: async () => {
      const resp = await apiClient.get<ArchitectureResponse>(
        `/projects/${projectId}/architecture`,
      )
      return resp.data
    },
    enabled: !!projectId,
    staleTime: 60_000,
  })
}
