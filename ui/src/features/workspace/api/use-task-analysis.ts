import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AxiosError } from 'axios'

import { apiClient } from '@/lib/api-client'
import type {
  StartTaskAnalysisResponse,
  TaskAnalysisReportResponse,
} from '@/types/api'

// --------------------------------------------------------------------------- #
// useTaskAnalysisReport / useRunTaskAnalysis — task-local pre-merge analysis  #
// (T11.6 UI over the T11.5 backend).                                         #
//                                                                             #
// The GET endpoint answers 404 until an analysis has produced a cached        #
// report — that's an expected "nothing yet" state, NOT an error, so the       #
// query maps 404 → null. The run is minutes-long and async (Temporal), so     #
// the pane drives polling: after POSTing it sets ``poll`` true and we refetch  #
// on a tight cadence until a fresh report (changed ``computed_at``) lands.     #
// --------------------------------------------------------------------------- #


export const taskAnalysisQueryKey = (taskId: string) =>
  ['workspace', 'task', taskId, 'analysis'] as const

/** Tight cadence while an analysis is in flight (it lands minutes later). */
const POLL_INTERVAL_RUNNING_MS = 3_000


export interface UseTaskAnalysisReportOptions {
  /** Query enabled gate — tie to the quality tab being mounted/visible. */
  enabled?: boolean
  /** The report ``computed_at`` captured at run-click (``''`` when no prior
   *  report existed), or ``null`` when no run is in flight. While the held
   *  report still equals this baseline, an analysis is running → poll; once a
   *  report with a *different* ``computed_at`` lands, the run is done → stop.
   *  Mirrors DevServerModePane's data-driven ``refetchInterval``. */
  runBaseline?: string | null
}


export function useTaskAnalysisReport(
  taskId: string | undefined,
  { enabled = true, runBaseline = null }: UseTaskAnalysisReportOptions = {},
) {
  return useQuery<TaskAnalysisReportResponse | null>({
    queryKey: taskAnalysisQueryKey(taskId ?? ''),
    queryFn: async () => {
      if (!taskId) throw new Error('taskId is required')
      try {
        const resp = await apiClient.get<TaskAnalysisReportResponse>(
          `/tasks/${encodeURIComponent(taskId)}/analysis`,
        )
        return resp.data
      } catch (err) {
        // 404 = no analysis has run yet (or the cached entry expired).
        // Expected state, not an error — surface as null.
        if (err instanceof AxiosError && err.response?.status === 404) {
          return null
        }
        throw err
      }
    },
    enabled: enabled && Boolean(taskId),
    // Poll while a requested run hasn't produced a fresh report yet. Reading
    // the latest snapshot inside the fn (vs a static prop) avoids the
    // circular "poll depends on running depends on data" knot.
    refetchInterval: (query) => {
      if (runBaseline === null) return false
      // Workflow failed (server-authoritative, T14.3/KI-13) — stop polling
      // so the tab doesn't spin forever; the pane shows the failure instead.
      if (query.state.data?.status === 'failed') return false
      const current = query.state.data?.computed_at ?? ''
      return current === runBaseline ? POLL_INTERVAL_RUNNING_MS : false
    },
    // The person started this analysis and is waiting for the report, so a
    // hidden tab must not stop the wait. Only reached while a run is in
    // flight — every other branch above returns false, so an idle tab costs
    // nothing.
    refetchIntervalInBackground: true,
  })
}


export function useRunTaskAnalysis() {
  const qc = useQueryClient()
  return useMutation<StartTaskAnalysisResponse, Error, { task_id: string }>({
    mutationFn: async ({ task_id }) => {
      const resp = await apiClient.post<StartTaskAnalysisResponse>(
        `/tasks/${encodeURIComponent(task_id)}/analysis`,
      )
      return resp.data
    },
    onSuccess: (_data, { task_id }) => {
      // The workflow is in flight; the cached report updates minutes later.
      // Invalidate so the pane's next poll re-reads (still 404/stale until
      // the fresh report lands, which the pane detects via computed_at).
      qc.invalidateQueries({ queryKey: taskAnalysisQueryKey(task_id) })
    },
  })
}
