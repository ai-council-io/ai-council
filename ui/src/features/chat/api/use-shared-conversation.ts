/**
 * Public read-only view of a link-shared conversation snapshot (migration 025).
 *
 * Backs `SharedConversationPage`. The endpoint is unauthenticated — anyone
 * with the link sees the frozen transcript. Registered users additionally
 * get an "Import a copy" action (handled by the page, not this hook).
 */
import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ChatMessage } from '../types'
import type { Conversation } from './use-conversations'
import { rowsToMessages, type ConversationMessageRow } from './use-conversation-messages'

interface SharedConversationResponse {
  conversation: Conversation
  messages: ConversationMessageRow[]
}

export interface SharedConversationView {
  conversation: Conversation
  messages: ChatMessage[]
}

export function useSharedConversation(token: string | undefined) {
  return useQuery<SharedConversationView>({
    queryKey: ['chat', 'shared', token ?? ''],
    queryFn: async () => {
      if (!token) throw new Error('token is required')
      const resp = await apiClient.get<SharedConversationResponse>(
        `/shared/${encodeURIComponent(token)}`,
      )
      return {
        conversation: resp.data.conversation,
        messages: rowsToMessages(resp.data.messages),
      }
    },
    enabled: Boolean(token),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
    retry: false,
  })
}
