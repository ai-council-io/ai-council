import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { Project } from '@/types/api'

/**
 * Merge a patch into a project's settings (ADR-035, T8.2.d.2.b).
 *
 * The patch is a top-level merge server-side — send a whole section to
 * change its sub-keys (e.g. `{ precommit: { lint_command, test_command } }`).
 * On success the `['project', id]` query is invalidated so the detail page
 * re-reads the persisted settings.
 */
export function useUpdateProjectSettings(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (settings: Record<string, unknown>) => {
      const { data } = await apiClient.patch<Project>(
        `/projects/${projectId}/settings`,
        { settings },
      )
      return data
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['project', projectId] })
    },
  })
}
