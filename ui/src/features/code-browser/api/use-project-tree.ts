import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { TreeLevelResponse, TreePathResponse } from '@/types/api'

/**
 * One level of the Code tree, page by page (ADR-161): the roots when `parentFqn` is empty, else
 * that node's children. The page size and the order are the server's; `next_offset` says where
 * the next page starts, so the reader asks for more instead of receiving the whole tree.
 */
export function useTreeLevel(projectId: string | undefined, parentFqn: string, enabled = true) {
  return useInfiniteQuery({
    queryKey: ['project-tree-level', projectId, parentFqn],
    queryFn: async ({ pageParam }) => {
      const resp = await apiClient.get<TreeLevelResponse>(`/projects/${projectId}/tree`, {
        params: { parent: parentFqn || undefined, offset: pageParam || undefined },
      })
      return resp.data
    },
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_offset ?? undefined,
    enabled: !!projectId && enabled,
    staleTime: 60_000,
  })
}

/** The levels to open to see `fqn` in the tree, and where it stands in each (empty: not drawn). */
export function useTreePath(projectId: string | undefined, fqn: string | null) {
  return useQuery({
    queryKey: ['project-tree-path', projectId, fqn],
    queryFn: async () => {
      const resp = await apiClient.get<TreePathResponse>(`/projects/${projectId}/tree/path`, {
        params: { fqn },
      })
      return resp.data
    },
    enabled: !!projectId && !!fqn,
    staleTime: 60_000,
  })
}
