import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { EntityContextResponse } from '@/types/api'

export function useEntityContext(
  projectId: string | undefined,
  fqn: string | null,
) {
  return useQuery({
    queryKey: ['entity-context', projectId, fqn],
    queryFn: async () => {
      // A literal trailing "/." in the root directory FQN is stripped by URL normalization.
      const resp = await apiClient.get<EntityContextResponse>(
        `/projects/${projectId}/entity-context/${encodeURIComponent(fqn ?? '')}`,
      )
      return resp.data
    },
    enabled: !!projectId && !!fqn,
    staleTime: 60_000,
  })
}
