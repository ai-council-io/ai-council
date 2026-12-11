import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { TaskTokenSummary } from '@/types/api'

/**
 * What a task's turns spent, by kind of token, beside the caps its budget gate reads.
 *
 * The same figures the gateway refuses a turn by (`GET /tasks/{id}/token-summary`), so the meter
 * cannot read "under the limit" while the gate refuses. Summing the loaded transcript instead would
 * count only its window, and a long task's window is a tail. Refetched when a turn ends
 * (`use-task-ws`).
 */
export const taskTokenSummaryQueryKey = (taskId: string) =>
  ['workspace', 'task-token-summary', taskId] as const

export function useTaskTokenSummary(taskId: string | undefined) {
  return useQuery<TaskTokenSummary>({
    queryKey: taskTokenSummaryQueryKey(taskId ?? ''),
    queryFn: async () => {
      if (!taskId) throw new Error('taskId is required')
      const resp = await apiClient.get<TaskTokenSummary>(
        `/tasks/${encodeURIComponent(taskId)}/token-summary`,
      )
      return resp.data
    },
    enabled: Boolean(taskId),
    staleTime: 5_000,
  })
}
