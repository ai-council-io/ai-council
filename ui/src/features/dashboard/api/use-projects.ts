import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ProjectListResponse } from '@/types/api'
import { PURGE_POLL_MS, anyPurgeRunning } from '@/features/projects/lib/purge-state'

interface UseProjectsOptions {
  /**
   * Also list projects whose deletion is under way (ADR-180). Only the dashboard asks: it shows
   * a project going away and, when a step stopped, why. Every other reader — pickers, palettes,
   * the chat — must not offer a project that is being deleted, so the default leaves them out.
   */
  includeDeleting?: boolean
}

export function useProjects({ includeDeleting = false }: UseProjectsOptions = {}) {
  return useQuery({
    // Both lists live under 'projects', so one invalidation refreshes either.
    queryKey: includeDeleting ? ['projects', 'with-deleting'] : ['projects'],
    queryFn: async () => {
      const { data } = await apiClient.get<ProjectListResponse>(
        '/projects',
        includeDeleting ? { params: { include_deleting: true } } : undefined,
      )
      return data
    },
    refetchInterval: (query) =>
      anyPurgeRunning(query.state.data?.projects) ? PURGE_POLL_MS : false,
    // No `refetchIntervalInBackground`: a card going away counts no time on screen and nothing
    // has to happen while the tab is hidden, so the pause shows nothing false. On return the
    // interval's next tick (at most PURGE_POLL_MS) brings the list current — not the focus
    // refetch, which `defaultQueryOptions`' five-minute `staleTime` keeps from firing.
  })
}
