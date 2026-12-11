import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ContextDeliveryLimits } from '@/types/api'

/**
 * A company member's context-delivery limits (ADR-149), for whoever administers the company's
 * members: reading needs `User Management · View`, changing needs `… · Edit` — and a manager's
 * limits are changed by a manager, a platform admin's by a platform admin. The server decides;
 * `enabled` only keeps the page from asking what it would be refused.
 */
function key(companyId: string, userId: string) {
  return ['admin', 'member-context-delivery', companyId, userId] as const
}

function path(companyId: string, userId: string) {
  return `/companies/${encodeURIComponent(companyId)}/members/${encodeURIComponent(userId)}/context-delivery`
}

export function useMemberContextDelivery(companyId: string, userId: string, enabled: boolean) {
  return useQuery<ContextDeliveryLimits>({
    queryKey: key(companyId, userId),
    queryFn: async () => {
      const resp = await apiClient.get<ContextDeliveryLimits>(path(companyId, userId))
      return resp.data
    },
    enabled: Boolean(companyId && userId) && enabled,
    staleTime: 15_000,
  })
}

export function useSetMemberContextDelivery(companyId: string, userId: string) {
  const qc = useQueryClient()
  return useMutation<ContextDeliveryLimits, Error, ContextDeliveryLimits>({
    mutationFn: async (limits) => {
      const resp = await apiClient.put<ContextDeliveryLimits>(path(companyId, userId), limits)
      return resp.data
    },
    onSuccess: (stored) => {
      qc.setQueryData(key(companyId, userId), stored)
    },
  })
}
