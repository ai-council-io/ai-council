import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { Project } from '@/types/api'

/** What `PUT /projects/{id}/mr-watch` answers (`ProjectMrWatchResponse`). */
export interface MrWatchResponse {
  enabled: boolean
  /** The server's stamp — the sweep's watermark; null when watching is off. */
  enabled_at: string | null
}

/**
 * Start or stop reviewing this project's NEW merge requests (review Step 6).
 *
 * The answer is written into the cached project rather than echoed from the
 * click: `enabled_at` is the server's clock, which is the one the sweep reads.
 */
export function useSetMrWatch(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation<MrWatchResponse, Error, boolean>({
    mutationFn: async (enabled) => {
      const { data } = await apiClient.put<MrWatchResponse>(
        `/projects/${encodeURIComponent(projectId)}/mr-watch`,
        { enabled },
      )
      return data
    },
    onSuccess: (data) => {
      queryClient.setQueryData<Project>(['project', projectId], (project) =>
        project ? { ...project, mr_watch_enabled_at: data.enabled_at } : project,
      )
      void queryClient.invalidateQueries({ queryKey: ['project', projectId] })
    },
  })
}
