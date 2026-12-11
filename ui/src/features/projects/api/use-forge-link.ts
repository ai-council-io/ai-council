import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ForgeProvider, Project } from '@/types/api'

/**
 * Link a `provider=local` project to an existing forge repository (Tier 2).
 *
 * Persists the forge identity server-side (state-service
 * `UpdateProjectForgeIdentity`), which unblocks the push/MR gate that
 * rejects `provider='local'`. On success the project detail + dashboard list
 * queries are invalidated so the new provider/identity is reflected.
 */
export interface ForgeLinkVars {
  provider: ForgeProvider
  provider_repo_id: string
  canonical_url: string
  default_branch?: string
}

export function useForgeLink(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation<Project, Error, ForgeLinkVars>({
    mutationFn: async (vars) => {
      const { data } = await apiClient.post<Project>(
        `/projects/${projectId}/forge-link`,
        vars,
      )
      return data
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['project', projectId] })
      queryClient.invalidateQueries({ queryKey: ['projects'] })
    },
  })
}
