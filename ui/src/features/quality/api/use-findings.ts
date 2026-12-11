import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { FindingsResponse } from '@/types/api'

/**
 * Findings for a project (source-first, ADR-040), read on one line of development.
 *
 * `:Finding` nodes from external analyzers (SonarQube, …) live on the base, and a
 * review's findings live in the overlay of the branch it judged (ADR-162) — so a
 * read that names no branch gets the base alone, and one that names a branch gets
 * the base PLUS that branch, every row saying which in `origin`. The name travels
 * without a repository: the server binds it to every repository that has it.
 */
export function useFindings(projectId: string | undefined, branch = '') {
  return useQuery({
    queryKey: ['findings', projectId, branch],
    queryFn: async () => {
      const { data } = await apiClient.get<FindingsResponse>(
        `/projects/${projectId}/findings`,
        { params: branch ? { branch } : undefined },
      )
      return data
    },
    enabled: !!projectId,
    staleTime: 60_000,
  })
}
