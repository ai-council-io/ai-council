import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import { answeredNotFound } from '@/lib/api-errors'
import type { Project } from '@/types/api'
import { PURGE_POLL_MS, purgeRunning } from '../lib/purge-state'

export function useProject(projectId: string | undefined) {
  return useQuery({
    queryKey: ['project', projectId],
    queryFn: async () => {
      const { data } = await apiClient.get<Project>(`/projects/${projectId}`)
      return data
    },
    enabled: !!projectId,
    // While a deletion or clear runs the project changes under the reader: each step is seen as
    // it lands, and a stopped step's reason appears without a reload (ADR-180). A 404 ends it —
    // the deletion finished, and the cached "deleting" is older than that answer.
    refetchInterval: (query) => {
      if (answeredNotFound(query.state.error)) return false
      return query.state.data && purgeRunning(query.state.data) ? PURGE_POLL_MS : false
    },
    // No `refetchIntervalInBackground`, although a person may be waiting on this outcome: nothing
    // the purge surfaces show counts time locally (no elapsed clock; relative times are computed
    // at render), and nothing has to fire while the tab is hidden — the page simply changes state.
    // So a hidden tab paused here shows nothing false, and on return the interval's next tick
    // (at most PURGE_POLL_MS) brings it current. The focus refetch does not: data this young is
    // fresh under `defaultQueryOptions`' five-minute `staleTime`.
  })
}
