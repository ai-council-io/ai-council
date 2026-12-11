import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { CodeSearchResponse } from '@/types/api'

export function useCodeSearch(
  projectId: string | undefined,
  query: string,
  glob?: string,
) {
  return useQuery({
    queryKey: ['code-search', projectId, query, glob],
    queryFn: async () => {
      const resp = await apiClient.get<CodeSearchResponse>(
        `/projects/${projectId}/code-search`,
        { params: { q: query, ...(glob ? { glob } : {}) } },
      )
      return resp.data
    },
    enabled: !!projectId && query.length >= 2,
    staleTime: 30_000,
  })
}
