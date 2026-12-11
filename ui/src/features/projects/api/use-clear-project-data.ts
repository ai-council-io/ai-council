import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ProjectPurgeAccepted } from '@/types/api'

/**
 * Ask for the project's analysis data to be cleared (ADR-180).
 *
 * The answer is 202: the orchestrator marks the project and clears in the background. What the
 * clear removed and kept is read afterwards from the project itself (`last_clear`), where it
 * stays; while it runs the project says so (`purge`), and `useProject` polls.
 */
export function useClearProjectData() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async (projectId: string) => {
      const { data } = await apiClient.post<ProjectPurgeAccepted>(
        `/projects/${projectId}/clear-data`,
      )
      return data
    },
    onSuccess: (_data, projectId) => {
      queryClient.invalidateQueries({ queryKey: ['project', projectId] })
      queryClient.invalidateQueries({ queryKey: ['projects'] })
      queryClient.invalidateQueries({ queryKey: ['project-stats', projectId] })
      queryClient.invalidateQueries({ queryKey: ['graph', projectId] })
    },
  })
}
