import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { DriftResponse } from '@/types/api'

export function useDrift(projectId: string | undefined) {
  return useQuery({
    queryKey: ['drift', projectId],
    queryFn: async () => {
      const resp = await apiClient.get<DriftResponse>(
        `/projects/${projectId}/drift`,
      )
      return resp.data
    },
    enabled: !!projectId,
    staleTime: 60_000,
  })
}
