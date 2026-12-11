import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * Role membership (ADR-041 phase 6.2.b.ii). Thin wrappers over the gateway admin
 * surface (`/api/v1/admin/roles/{id}/members`). The endpoint returns bare user
 * ids; the page resolves them to emails/names via `useCompanyMembers`, so this
 * hook stays a minimal id-level CRUD.
 */

interface RoleMembersResponse {
  user_ids: string[]
}

function membersKey(companyId: string, roleId: string) {
  return ['admin', 'role-members', companyId, roleId] as const
}

export function useRoleMembers(companyId: string, roleId: string) {
  return useQuery<RoleMembersResponse>({
    queryKey: membersKey(companyId, roleId),
    queryFn: async () => {
      const resp = await apiClient.get<RoleMembersResponse>(
        `/admin/roles/${roleId}/members`,
        { params: { company_id: companyId } },
      )
      return resp.data
    },
    enabled: Boolean(companyId && roleId),
    staleTime: 10_000,
  })
}

export function useAssignRoleMember(companyId: string, roleId: string) {
  const qc = useQueryClient()
  return useMutation<unknown, Error, string>({
    mutationFn: async (userId) => {
      const resp = await apiClient.post(
        `/admin/roles/${roleId}/members`,
        { user_id: userId },
        { params: { company_id: companyId } },
      )
      return resp.data
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: membersKey(companyId, roleId) })
    },
  })
}

export function useUnassignRoleMember(companyId: string, roleId: string) {
  const qc = useQueryClient()
  return useMutation<void, Error, string>({
    mutationFn: async (userId) => {
      await apiClient.delete(`/admin/roles/${roleId}/members/${userId}`, {
        params: { company_id: companyId },
      })
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: membersKey(companyId, roleId) })
    },
  })
}
