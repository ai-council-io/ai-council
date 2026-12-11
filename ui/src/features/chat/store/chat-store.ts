import { create } from 'zustand'
import type { ChatMessage } from '../types'

// ---------------------------------------------------------------------------
// Chat store — in-memory, conversation-keyed (migration 025).
//
// History is now owned by the backend (conversation_messages). This store is
// the live view for the active session: hydrated from the persisted
// transcript on conversation open (`setMessages`) and appended to optimistically
// while a turn streams (`addMessage`). It is intentionally NOT persisted to
// localStorage — a refresh re-hydrates from the DB, which is the source of
// truth and survives across tabs/devices/users (the old localStorage +
// BroadcastChannel scheme is gone).
// ---------------------------------------------------------------------------

interface ChatStore {
  messagesByConversation: Record<string, ChatMessage[]>
  /** Replace a conversation's messages (hydrate from the persisted transcript). */
  setMessages: (conversationId: string, msgs: ChatMessage[]) => void
  /** Append one message (optimistic user echo / finalized assistant turn). */
  addMessage: (conversationId: string, msg: ChatMessage) => void
  /** Take back THIS message (by identity) — an optimistic echo the server refused. */
  removeMessage: (conversationId: string, msg: ChatMessage) => void
  /**
   * The bridge took THIS echo and named the turn it opened. The poll retires
   * the echo once that turn is in the transcript — see
   * `mergeHistoryWithPendingSends`. The message object is replaced, so a
   * caller holding the old one can no longer `removeMessage` it; by then the
   * send is answered and nothing tries to.
   */
  ackPendingSend: (
    conversationId: string, msg: ChatMessage, promptRequestId: string, queued?: boolean,
  ) => void
  /**
   * The running turn moved on to message `promptRequestId`: its waiting echo (if
   * this tab holds it) joins the conversation, and `held` — the piece of answer
   * streamed before it — goes right above it, so the order on screen is the order
   * the model worked in.
   */
  takeQueued: (conversationId: string, promptRequestId: string, held: ChatMessage | null) => void
  /** Drop a conversation's in-memory messages. */
  clearConversation: (conversationId: string) => void
  /** Reset everything (logout on a shared browser). */
  reset: () => void
}

export const useChatStore = create<ChatStore>()((set) => ({
  messagesByConversation: {},

  setMessages: (conversationId, msgs) =>
    set((state) => ({
      messagesByConversation: {
        ...state.messagesByConversation,
        [conversationId]: msgs,
      },
    })),

  addMessage: (conversationId, msg) =>
    set((state) => {
      const existing = state.messagesByConversation[conversationId] ?? []
      return {
        messagesByConversation: {
          ...state.messagesByConversation,
          [conversationId]: [...existing, msg],
        },
      }
    }),

  removeMessage: (conversationId, msg) =>
    set((state) => {
      const existing = state.messagesByConversation[conversationId]
      if (!existing?.includes(msg)) return state
      return {
        messagesByConversation: {
          ...state.messagesByConversation,
          [conversationId]: existing.filter((m) => m !== msg),
        },
      }
    }),

  ackPendingSend: (conversationId, msg, promptRequestId, queued = false) =>
    set((state) => {
      const existing = state.messagesByConversation[conversationId]
      if (!existing?.includes(msg)) return state
      const acked = queued ? { ...msg, promptRequestId, queued } : { ...msg, promptRequestId }
      return {
        messagesByConversation: {
          ...state.messagesByConversation,
          [conversationId]: existing.map((m) => (m === msg ? acked : m)),
        },
      }
    }),

  takeQueued: (conversationId, promptRequestId, held) =>
    set((state) => {
      const existing = state.messagesByConversation[conversationId] ?? []
      const at = existing.findIndex((m) => m.queued && m.promptRequestId === promptRequestId)
      const before = at >= 0 ? existing.slice(0, at) : existing
      const taken = at >= 0 ? [{ ...existing[at], queued: false }] : []
      const after = at >= 0 ? existing.slice(at + 1) : []
      if (!held && taken.length === 0) return state
      return {
        messagesByConversation: {
          ...state.messagesByConversation,
          [conversationId]: [...before, ...(held ? [held] : []), ...taken, ...after],
        },
      }
    }),

  clearConversation: (conversationId) =>
    set((state) => {
      const { [conversationId]: _removed, ...rest } = state.messagesByConversation
      return { messagesByConversation: rest }
    }),

  reset: () => set({ messagesByConversation: {} }),
}))
