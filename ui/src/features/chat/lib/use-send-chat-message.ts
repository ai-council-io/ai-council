import { useCallback, useRef } from 'react'
import { useNavigate } from 'react-router'
import { extractApiError } from '@/lib/api-errors'
import type { SendResult } from '@/lib/send-result'
import {
  useConversations,
  useCreateConversation,
  useRenameConversation,
} from '../api/use-conversations'
import { useChatStore } from '../store/chat-store'
import type { Attachment } from '../types'

// The placeholder title a conversation gets when created without one (the
// sidebar "New chat" button / backend default). A still-default title is the
// signal that the chat hasn't been named yet, so its first message titles it.
export const DEFAULT_CHAT_TITLE = 'New chat'

/** Derive a starter title from the first user message. */
export function deriveTitle(content: string): string {
  const firstLine = content.trim().split('\n')[0] ?? ''
  return firstLine.slice(0, 60)
}

type SendOnSocket = (
  content: string,
  langSuffix?: string,
  attachments?: Attachment[],
  conversationId?: string,
) => Promise<SendResult>

/**
 * The page's half of sending a chat message — which conversation it goes to —
 * answered with the bridge's word, which `sendMessage` (the socket's half)
 * produces. Nothing here decides a message was sent; it only passes the answer
 * on, so the composer clears on the server's `ok` alone.
 *
 * On the "New chat" screen the conversation is created first, and the page
 * moves into it only once the message is taken. A refused first message keeps
 * the person on the screen where they typed it, with the reason; the retry goes
 * into the conversation already created, so refusals do not leave a trail of
 * empty chats. An untitled chat is named from its first message only once that
 * message is taken — a title from words the server never took would lie.
 */
export function useSendChatMessage({
  projectId,
  conversationId,
  sendMessage,
}: {
  projectId: string | undefined
  conversationId: string | undefined
  sendMessage: SendOnSocket
}): (content: string, langSuffix?: string, attachments?: Attachment[]) => Promise<SendResult> {
  const navigate = useNavigate()
  const createConversation = useCreateConversation(projectId)
  const renameConversation = useRenameConversation(projectId)
  const { data: convData } = useConversations(projectId)
  // A conversation created for a first message the bridge then refused.
  const createdButEmptyRef = useRef<string | null>(null)

  return useCallback(
    async (content: string, langSuffix = '', attachments?: Attachment[]): Promise<SendResult> => {
      if (conversationId) {
        const firstMessage =
          (useChatStore.getState().messagesByConversation[conversationId] ?? []).length === 0
        const title = deriveTitle(content)
        const result = await sendMessage(content, langSuffix, attachments, conversationId)
        const active = convData?.conversations.find((c) => c.id === conversationId)
        if (result.ok && firstMessage && active?.title === DEFAULT_CHAT_TITLE && title) {
          renameConversation.mutate({ id: conversationId, title })
        }
        return result
      }
      if (!projectId) return { ok: false, reason: 'There is no project to chat about.' }

      let target = createdButEmptyRef.current
      if (!target) {
        try {
          target = (await createConversation.mutateAsync(deriveTitle(content))).id
        } catch (err) {
          return { ok: false, reason: extractApiError(err, 'Could not start the conversation.') }
        }
      }
      const result = await sendMessage(content, langSuffix, attachments, target)
      if (!result.ok) {
        createdButEmptyRef.current = target
        return result
      }
      createdButEmptyRef.current = null
      navigate(`/projects/${projectId}/chat/${target}`, { replace: true })
      return result
    },
    [conversationId, projectId, sendMessage, convData, renameConversation, createConversation, navigate],
  )
}
