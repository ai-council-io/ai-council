import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * Platform-admin view of a single user account (global fields the company
 * members list doesn't carry: the platform role, active flag, last login).
 * Backed by `/api/v1/admin/users/{id}`, which is platform-admin only — the
 * profile page fetches it only when the caller is a platform admin.
 */

export interface AdminUser {
  id: string
  email: string
  name: string
  role: string // "admin" | "user"
  is_active: boolean
  created_at: string | null
  last_login_at: string | null
}

function userKey(userId: string) {
  return ['admin', 'user', userId] as const
}

export function useAdminUser(userId: string, enabled = true) {
  return useQuery<AdminUser>({
    queryKey: userKey(userId),
    queryFn: async () => {
      const resp = await apiClient.get<AdminUser>(`/admin/users/${userId}`)
      return resp.data
    },
    enabled: Boolean(userId) && enabled,
    staleTime: 15_000,
  })
}

export interface UpdateAdminUserPayload {
  name?: string
  role?: string
  is_active?: boolean
}

export function useUpdateAdminUser(userId: string) {
  const qc = useQueryClient()
  return useMutation<AdminUser, Error, UpdateAdminUserPayload>({
    mutationFn: async (body) => {
      const resp = await apiClient.patch<AdminUser>(`/admin/users/${userId}`, body)
      return resp.data
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: userKey(userId) })
    },
  })
}
