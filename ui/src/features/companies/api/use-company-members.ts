import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * Company membership + inline access management (ADR-041 phase 6.2.b). Thin wrappers
 * over the company-context surface (`/api/v1/companies/{id}/members`) plus the
 * role-assignment surface, gated on platform admin / Company Manager. Powers the
 * unified Access screen: a company's users, their role chips, Manager flag, and
 * the "add existing or new user" flow — all without leaving the page.
 */

export interface RoleRef {
  id: string
  name: string
}

export interface CompanyMember {
  user_id: string
  email: string
  name: string
  is_company_manager: boolean
  status: string // "active" | "suspended"
  roles: RoleRef[]
}

interface MembersResponse {
  members: CompanyMember[]
}

export interface AddMemberPayload {
  email: string
  name?: string
  password?: string
  is_company_manager?: boolean
  role_ids?: string[]
}

export interface UserSearchResult {
  id: string
  email: string
  name: string
}

interface UserSearchResponse {
  users: UserSearchResult[]
}

function membersKey(companyId: string) {
  return ['companies', companyId, 'members'] as const
}

export function useCompanyMembers(companyId: string, enabled = true) {
  return useQuery<MembersResponse>({
    queryKey: membersKey(companyId),
    queryFn: async () => {
      const resp = await apiClient.get<MembersResponse>(
        `/companies/${companyId}/members`,
      )
      return resp.data
    },
    enabled: Boolean(companyId) && enabled,
    staleTime: 15_000,
  })
}

export function useAddMember(companyId: string) {
  const qc = useQueryClient()
  return useMutation<unknown, Error, AddMemberPayload>({
    mutationFn: async (payload) => {
      const resp = await apiClient.post(`/companies/${companyId}/members`, payload)
      return resp.data
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: membersKey(companyId) })
    },
  })
}

export function useRemoveMember(companyId: string) {
  const qc = useQueryClient()
  return useMutation<void, Error, string>({
    mutationFn: async (userId) => {
      await apiClient.delete(`/companies/${companyId}/members/${userId}`)
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: membersKey(companyId) })
    },
  })
}

export interface UpdateMemberPayload {
  userId: string
  is_company_manager?: boolean
  status?: string
}

export function useUpdateMember(companyId: string) {
  const qc = useQueryClient()
  return useMutation<unknown, Error, UpdateMemberPayload>({
    mutationFn: async ({ userId, ...body }) => {
      const resp = await apiClient.patch(
        `/companies/${companyId}/members/${userId}`,
        body,
      )
      return resp.data
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: membersKey(companyId) })
    },
  })
}

/**
 * Assign/remove a company role to a user inline, from the user's row. Both hit
 * the role-assignment surface but invalidate the members list so the role chips
 * refresh in place — no navigation to a per-role page.
 */
export function useAssignUserRole(companyId: string) {
  const qc = useQueryClient()
  return useMutation<unknown, Error, { userId: string; roleId: string }>({
    mutationFn: async ({ userId, roleId }) => {
      const resp = await apiClient.post(
        `/admin/roles/${roleId}/members`,
        { user_id: userId },
        { params: { company_id: companyId } },
      )
      return resp.data
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: membersKey(companyId) })
    },
  })
}

export function useRemoveUserRole(companyId: string) {
  const qc = useQueryClient()
  return useMutation<void, Error, { userId: string; roleId: string }>({
    mutationFn: async ({ userId, roleId }) => {
      await apiClient.delete(`/admin/roles/${roleId}/members/${userId}`, {
        params: { company_id: companyId },
      })
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: membersKey(companyId) })
    },
  })
}

/**
 * Reset a member's password (admin/manager, no old-password check). Company path
 * is the authorization context; the password itself is global to the user.
 */
export function useSetMemberPassword(companyId: string) {
  return useMutation<void, Error, { userId: string; newPassword: string }>({
    mutationFn: async ({ userId, newPassword }) => {
      await apiClient.post(
        `/companies/${companyId}/members/${userId}/set-password`,
        { new_password: newPassword },
      )
    },
  })
}

/**
 * Search all users by email/name to link an existing account to the company
 * (the "add existing user" picker). The company path is the authorization
 * context; results span every company.
 */
export function useUserSearch(companyId: string, q: string, enabled: boolean) {
  return useQuery<UserSearchResult[]>({
    queryKey: ['companies', companyId, 'user-search', q],
    queryFn: async () => {
      const resp = await apiClient.get<UserSearchResponse>(
        `/companies/${companyId}/user-search`,
        { params: { q } },
      )
      return resp.data.users
    },
    enabled: Boolean(companyId) && enabled,
    staleTime: 5_000,
  })
}
