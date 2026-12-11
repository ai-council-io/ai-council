import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ProjectPurgeAccepted } from '@/types/api'

interface DeleteProjectArgs {
  projectId: string
  confirmName: string
}

/**
 * Ask for the project to be deleted (ADR-180). Asking again after a step stopped resumes it.
 *
 * The answer is 202: the project is not gone yet. It leaves every list at once except the
 * dashboard's, which shows it going away; its knowledge and conventions are archived before
 * anything is deleted, and its row goes last. So the caches are refreshed, not dropped — the
 * project still answers until the last step.
 */
export function useDeleteProject() {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: async ({ projectId, confirmName }: DeleteProjectArgs) => {
      // Axios DELETE with a body needs the explicit { data } wrapper —
      // unlike POST/PUT, the body argument isn't positional.
      const { data } = await apiClient.delete<ProjectPurgeAccepted>(`/projects/${projectId}`, {
        data: { confirm_name: confirmName },
      })
      return data
    },
    onSuccess: (_data, { projectId }) => {
      queryClient.invalidateQueries({ queryKey: ['project', projectId] })
      queryClient.invalidateQueries({ queryKey: ['projects'] })
    },
  })
}
