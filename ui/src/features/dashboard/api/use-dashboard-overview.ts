import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { DashboardOverviewResponse } from '@/types/api'


// Hero-strip aggregate. The endpoint fans out per-project on the gateway
// so the UI gets a single round-trip + the four tiles can never disagree
// with each other in time. 60s staleTime mirrors useProjectStats — the
// counters drift slowly and a poll every minute keeps the dashboard
// responsive without thrashing the gateway.
export function useDashboardOverview() {
  return useQuery({
    queryKey: ['dashboard-overview'],
    queryFn: async () => {
      const { data } = await apiClient.get<DashboardOverviewResponse>(
        '/dashboard/overview',
      )
      return data
    },
    staleTime: 60_000,
  })
}
