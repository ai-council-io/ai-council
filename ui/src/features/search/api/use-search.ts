import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { SearchResultsResponse } from '@/types/api'

export function useSearch(projectId: string | undefined, query: string) {
  return useQuery({
    queryKey: ['search', projectId, query],
    queryFn: async () => {
      const resp = await apiClient.get<SearchResultsResponse>(
        `/projects/${projectId}/search`,
        { params: { q: query, limit: 30 } },
      )
      return resp.data
    },
    enabled: !!projectId && query.length >= 2,
    staleTime: 30_000,
  })
}
