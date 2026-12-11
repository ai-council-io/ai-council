/**
 * TanStack Query hooks for AI Chat conversations (migration 025).
 *
 * Conversations are the persistent, per-user, shareable replacement for the
 * old localStorage-only chat. This module owns the list + all mutations
 * (create / rename / delete / share-by-email / share-by-link / import-link).
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/** One conversation row. Mirrors `ConversationOut` in the api-gateway. */
export interface Conversation {
  id: string
  user_id: string
  project_id: string
  title: string
  is_snapshot: boolean
  public_token: string
  forked_from_conversation_id: string
  forked_from_user_id: string
  /** Resolved sharer email for the "shared by" badge; "" on originals. */
  shared_by_email: string
  created_at: number
  updated_at: number
}

interface ConversationListResponse {
  conversations: Conversation[]
}

export interface ShareLinkResponse {
  token: string
  url: string
  conversation_id: string
}

export const conversationsQueryKey = (projectId: string) =>
  ['chat', 'conversations', projectId] as const

/** List the caller's conversations for a project (newest-updated first). */
export function useConversations(projectId: string | undefined) {
  return useQuery<ConversationListResponse>({
    queryKey: projectId
      ? conversationsQueryKey(projectId)
      : ['chat', 'conversations', ''],
    queryFn: async () => {
      if (!projectId) throw new Error('projectId is required')
      const resp = await apiClient.get<ConversationListResponse>(
        '/conversations',
        { params: { project_id: projectId } },
      )
      return resp.data
    },
    enabled: Boolean(projectId),
    staleTime: 10_000,
    refetchOnWindowFocus: false,
  })
}

export function useCreateConversation(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (title?: string): Promise<Conversation> => {
      if (!projectId) throw new Error('projectId is required')
      const resp = await apiClient.post<Conversation>('/conversations', {
        project_id: projectId,
        title: title ?? '',
      })
      return resp.data
    },
    onSuccess: () => {
      if (projectId) {
        void qc.invalidateQueries({ queryKey: conversationsQueryKey(projectId) })
      }
    },
  })
}

export function useRenameConversation(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (vars: { id: string; title: string }) => {
      const resp = await apiClient.patch<Conversation>(
        `/conversations/${encodeURIComponent(vars.id)}`,
        { title: vars.title },
      )
      return resp.data
    },
    onSuccess: () => {
      if (projectId) {
        void qc.invalidateQueries({ queryKey: conversationsQueryKey(projectId) })
      }
    },
  })
}

export function useDeleteConversation(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) => {
      await apiClient.delete(`/conversations/${encodeURIComponent(id)}`)
      return id
    },
    onSuccess: () => {
      if (projectId) {
        void qc.invalidateQueries({ queryKey: conversationsQueryKey(projectId) })
      }
    },
  })
}

export function useShareByEmail() {
  return useMutation({
    mutationFn: async (vars: { id: string; email: string }) => {
      const resp = await apiClient.post<Conversation>(
        `/conversations/${encodeURIComponent(vars.id)}/share/email`,
        { email: vars.email },
      )
      return resp.data
    },
  })
}

export function useShareByLink() {
  return useMutation({
    mutationFn: async (id: string): Promise<ShareLinkResponse> => {
      const resp = await apiClient.post<ShareLinkResponse>(
        `/conversations/${encodeURIComponent(id)}/share/link`,
      )
      return resp.data
    },
  })
}

export function useImportSharedConversation(projectId: string | undefined) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (token: string): Promise<Conversation> => {
      const resp = await apiClient.post<Conversation>(
        `/shared/${encodeURIComponent(token)}/import`,
      )
      return resp.data
    },
    onSuccess: (conv) => {
      const pid = projectId ?? conv.project_id
      void qc.invalidateQueries({ queryKey: conversationsQueryKey(pid) })
    },
  })
}
