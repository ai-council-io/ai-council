import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type {
  CreateUserRequest,
  UpdateUserRequest,
  UserListResponse,
  UserResponse,
} from '@/types/api'

export function useUsers(page = 1, pageSize = 50) {
  return useQuery<UserListResponse>({
    queryKey: ['admin', 'users', page, pageSize],
    queryFn: async () => {
      const resp = await apiClient.get('/admin/users', {
        params: { page, page_size: pageSize },
      })
      return resp.data
    },
    staleTime: 15_000,
  })
}

export function useCreateUser() {
  const qc = useQueryClient()
  return useMutation<UserResponse, Error, CreateUserRequest>({
    mutationFn: async (data) => {
      const resp = await apiClient.post('/admin/users', data)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['admin', 'users'] })
    },
  })
}

export function useUpdateUser() {
  const qc = useQueryClient()
  return useMutation<UserResponse, Error, { userId: string; data: UpdateUserRequest }>({
    mutationFn: async ({ userId, data }) => {
      const resp = await apiClient.patch(`/admin/users/${userId}`, data)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['admin', 'users'] })
    },
  })
}
