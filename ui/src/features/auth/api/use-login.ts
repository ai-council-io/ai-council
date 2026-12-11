import { useMutation } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { LoginRequest, AuthResponse } from '@/types/api'

export function useLogin() {
  return useMutation({
    mutationFn: async (data: LoginRequest): Promise<AuthResponse> => {
      const res = await apiClient.post<AuthResponse>('/auth/login', data)
      return res.data
    },
  })
}
