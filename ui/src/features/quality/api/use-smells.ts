import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { SmellsResponse } from '@/types/api'

export function useSmells(projectId: string | undefined) {
  return useQuery({
    queryKey: ['smells', projectId],
    queryFn: async () => {
      const resp = await apiClient.get<SmellsResponse>(
        `/projects/${projectId}/smells`,
      )
      return resp.data
    },
    enabled: !!projectId,
    staleTime: 60_000,
  })
}
