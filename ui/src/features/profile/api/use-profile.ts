import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type {
  ApiKeyListResponse,
  ChangePasswordRequest,
  ContextDeliveryLimits,
  UserInfo,
} from '@/types/api'
import type { ApiKeyCreatedResponse } from './types'

export function useProfile() {
  return useQuery<UserInfo>({
    queryKey: ['profile'],
    queryFn: async () => {
      const resp = await apiClient.get('/profile')
      return resp.data
    },
    staleTime: 60_000,
  })
}

export function useChangePassword() {
  return useMutation({
    mutationFn: async (data: ChangePasswordRequest) => {
      const resp = await apiClient.post('/profile/change-password', data)
      return resp.data
    },
  })
}

/** One's own API keys. `enabled` is `Profile · View` (ADR-120): without it the
 *  gateway refuses the list, so the page does not ask. */
export function useApiKeys(enabled: boolean) {
  return useQuery<ApiKeyListResponse>({
    queryKey: ['profile', 'api-keys'],
    queryFn: async () => {
      const resp = await apiClient.get('/profile/api-keys')
      return resp.data
    },
    enabled,
    staleTime: 30_000,
  })
}

export function useCreateApiKey() {
  const qc = useQueryClient()
  return useMutation<ApiKeyCreatedResponse, Error, string>({
    mutationFn: async (name: string) => {
      const resp = await apiClient.post(`/profile/api-keys?name=${encodeURIComponent(name)}`)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['profile', 'api-keys'] })
    },
  })
}

export function useRevokeApiKey() {
  const qc = useQueryClient()
  return useMutation<{ already_revoked: boolean }, Error, string>({
    mutationFn: async (keyId: string) => {
      const resp = await apiClient.delete(`/profile/api-keys/${keyId}`)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['profile', 'api-keys'] })
    },
  })
}

/** Deletes one's revoked keys for good; the answer is how many the server removed. */
export function useDeleteRevokedApiKeys() {
  const qc = useQueryClient()
  return useMutation<{ deleted: number }, Error, void>({
    mutationFn: async () => {
      const resp = await apiClient.delete('/profile/api-keys/revoked')
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['profile', 'api-keys'] })
    },
  })
}

export function useRegenerateApiKey() {
  const qc = useQueryClient()
  return useMutation<ApiKeyCreatedResponse, Error, string>({
    mutationFn: async (name: string) => {
      const resp = await apiClient.post(`/profile/api-keys/regenerate?name=${encodeURIComponent(name)}`)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['profile', 'api-keys'] })
    },
  })
}

export function useToggleDraftMode() {
  const qc = useQueryClient()
  return useMutation<{ draft_mode: boolean }, Error, boolean>({
    mutationFn: async (enabled: boolean) => {
      const resp = await apiClient.put('/profile/draft-mode', { enabled })
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['profile'] })
    },
  })
}

export function useClearAllDrafts() {
  const qc = useQueryClient()
  return useMutation<{ knowledge_deleted: number; conventions_deleted: number }, Error, string>({
    mutationFn: async (projectId: string) => {
      const resp = await apiClient.delete(`/projects/${projectId}/drafts`)
      return resp.data
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['knowledge'] })
      qc.invalidateQueries({ queryKey: ['conventions'] })
    },
  })
}

const CONTEXT_DELIVERY_KEY = ['profile', 'context-delivery'] as const

/** One's own context-delivery limits (ADR-149). Never refused: the hooks read the same. */
export function useContextDelivery() {
  return useQuery<ContextDeliveryLimits>({
    queryKey: CONTEXT_DELIVERY_KEY,
    queryFn: async () => {
      const resp = await apiClient.get<ContextDeliveryLimits>('/profile/context-delivery')
      return resp.data
    },
    staleTime: 30_000,
  })
}

/** Replace one's own limits — `Profile · Edit` (ADR-120/142). The answer is the stored value. */
export function useSetContextDelivery() {
  const qc = useQueryClient()
  return useMutation<ContextDeliveryLimits, Error, ContextDeliveryLimits>({
    mutationFn: async (limits) => {
      const resp = await apiClient.put<ContextDeliveryLimits>('/profile/context-delivery', limits)
      return resp.data
    },
    onSuccess: (stored) => {
      qc.setQueryData(CONTEXT_DELIVERY_KEY, stored)
    },
  })
}
