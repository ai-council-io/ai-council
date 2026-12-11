import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { apiClient } from '@/lib/api-client'
import type {
  DevServerResponse,
  StartDevServerRequest,
  StartDevServerResponse,
  StopDevServerResponse,
} from '@/types/api'

// --------------------------------------------------------------------------- #
// useDevServer / useStartDevServer / useStopDevServer — TanStack Query        #
// hooks for the dev-server preview surface (T10.4.d backend, T10.5 UI).      #
//                                                                             #
// GET is polled while the status is non-terminal (starting → user expects    #
// state to flip soon).  Terminal states (running / stopped / crashed /      #
// not_registered) poll less aggressively — the C-4 reconciliation sweep      #
// updates the row server-side within ~60s, so we don't need tight UI         #
// polling to learn about agent restarts.                                      #
// --------------------------------------------------------------------------- #


export const devServerQueryKey = (taskId: string) =>
  ['workspace', 'task', taskId, 'dev-server'] as const

/** Tight polling while the dev server is transitioning (starting →
 *  running/crashed).  The C-3 bind-verification window is ~5s, so a 2s
 *  cadence catches the flip within 1-2 polls. */
const POLL_INTERVAL_ACTIVE_MS = 2_000

/** Loose polling for steady states (running / stopped / crashed /
 *  not_registered).  The reconciliation sweep server-side is 60s; this
 *  matches that cadence so the UI surfaces drift within a sweep cycle
 *  without hammering the gateway. */
const POLL_INTERVAL_IDLE_MS = 60_000


export interface UseDevServerOptions {
  /** TanStack Query enabled gate — typically tied to the dev-server
   *  tab being mounted/visible.  When false, no polling fires. */
  enabled?: boolean
}


export function useDevServer(
  taskId: string | undefined,
  { enabled = true }: UseDevServerOptions = {},
) {
  return useQuery<DevServerResponse>({
    queryKey: devServerQueryKey(taskId ?? ''),
    queryFn: async () => {
      if (!taskId) throw new Error('taskId is required')
      const resp = await apiClient.get<DevServerResponse>(
        `/tasks/${encodeURIComponent(taskId)}/dev-server`,
      )
      return resp.data
    },
    enabled: enabled && Boolean(taskId),
    // Refetch interval is a function of the current snapshot — TanStack
    // calls it with the latest query result, so we can pick fast vs
    // slow cadence dynamically.  Returning ``false`` disables polling.
    refetchInterval: (query) => {
      if (!enabled) return false
      const data = query.state.data
      if (!data) return POLL_INTERVAL_ACTIVE_MS
      // ``starting`` is the only intermediate state we actively race —
      // poll fast.  Everything else (running / stopped / crashed /
      // not_registered) is steady-ish; rely on the server-side
      // reconciliation sweep + the slow cadence.
      return data.status === 'starting'
        ? POLL_INTERVAL_ACTIVE_MS
        : POLL_INTERVAL_IDLE_MS
    },
    // The person started this server and is waiting for its URL — a switch
    // to another tab must not stop the wait. `refetchIntervalInBackground`
    // defaults to FALSE; measured on the review button 2026-09-09, that is
    // one read and then silence while the pane's own clock keeps running.
    refetchIntervalInBackground: true,
  })
}


export interface StartDevServerVars extends StartDevServerRequest {
  task_id: string
}


export function useStartDevServer() {
  const qc = useQueryClient()
  return useMutation<StartDevServerResponse, Error, StartDevServerVars>({
    mutationFn: async ({ task_id, ...body }) => {
      const resp = await apiClient.post<StartDevServerResponse>(
        `/tasks/${encodeURIComponent(task_id)}/dev-server`,
        body,
      )
      return resp.data
    },
    onSuccess: (_data, { task_id }) => {
      // Workflow id is in flight; the durable row will appear shortly
      // (state.Register is the first activity).  Invalidate so the
      // user's next GET picks up the ``starting`` row instead of
      // ``not_registered``.
      qc.invalidateQueries({ queryKey: devServerQueryKey(task_id) })
    },
  })
}


export interface StopDevServerVars {
  task_id: string
  vm_id: string
}


export function useStopDevServer() {
  const qc = useQueryClient()
  return useMutation<StopDevServerResponse, Error, StopDevServerVars>({
    mutationFn: async ({ task_id, vm_id }) => {
      const params = new URLSearchParams({ vm_id })
      const resp = await apiClient.delete<StopDevServerResponse>(
        `/tasks/${encodeURIComponent(task_id)}/dev-server?${params.toString()}`,
      )
      return resp.data
    },
    onSuccess: (_data, { task_id }) => {
      // Same shape as Start — invalidate so the row appears as
      // ``stopped`` (or ``not_registered`` after full teardown) on the
      // next poll.
      qc.invalidateQueries({ queryKey: devServerQueryKey(task_id) })
    },
  })
}
