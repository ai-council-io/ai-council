import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { GraphDataResponse } from '@/types/api'

interface UseGraphParams {
  projectId: string | undefined
  level?: string
  depth?: number
  startFqn?: string | null
}

export function useGraph({ projectId, level = 'package', depth = 2, startFqn }: UseGraphParams) {
  return useQuery({
    queryKey: ['graph', projectId, level, depth, startFqn],
    queryFn: async () => {
      const params: Record<string, string | number> = { level, depth }
      if (startFqn) params.start_fqn = startFqn
      const resp = await apiClient.get<GraphDataResponse>(`/projects/${projectId}/graph`, { params })
      return resp.data
    },
    enabled: !!projectId,
    staleTime: 60_000,
  })
}
