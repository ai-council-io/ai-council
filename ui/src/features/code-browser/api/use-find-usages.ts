import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { UsagesResponse } from '@/types/api'

export function useFindUsages(
  projectId: string | undefined,
  fqn: string | null,
) {
  return useQuery({
    queryKey: ['find-usages', projectId, fqn],
    queryFn: async () => {
      const resp = await apiClient.get<UsagesResponse>(
        `/projects/${projectId}/usages/${fqn}`,
      )
      return resp.data
    },
    enabled: !!projectId && !!fqn,
    staleTime: 60_000,
  })
}
