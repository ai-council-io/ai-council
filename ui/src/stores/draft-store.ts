import { useCallback } from 'react'
import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'

// ---------------------------------------------------------------------------
// Compose drafts — keyed by whatever the message is being composed FOR
// (an AI Chat conversation, a workspace task).
//
// A draft must NOT live in the input component's local state. Neither the chat
// page nor the task page remounts when the route's id changes, so a `useState`
// draft survives the switch and shows up in the next chat — from the user's
// side the half-written message looks duplicated into every conversation.
// Keying by conversation/task fixes that and gives each chat its own draft back
// when the user returns to it.
//
// PERSISTED (changed 2026-08-17). It used to be in-memory on purpose, reasoning
// that a draft belongs to the tab it is typed in. Then a workspace message was
// lost for good: the send failed silently, the composer cleared anyway, and an
// in-memory draft meant there was no copy of the text left anywhere in the
// system. A half-written message is the one piece of state in this app the user
// authored and the server has never seen — it must outlive a reload, a crashed
// tab and a closed browser. Only `text` is stored: attachment chips carry
// per-tab upload state and server-side paths that go stale, so rehydrating them
// would offer the user files that are no longer there.
//
// Two browser tabs on the SAME conversation now share one slot — last writer
// wins on the next reload. That is the price, and it is far cheaper than the
// loss it replaces.
//
// Per-user state: `logoutAndClearState()` resets the store AND drops the
// persisted key, so a shared computer never hands the next user someone else's
// half-written message.
// ---------------------------------------------------------------------------

export interface Draft {
  text: string
  /** Staged attachments. Shape is owned by the caller (base64 blobs in AI Chat,
   *  upload chips in the workspace), so the store keeps them opaque. */
  attachments: unknown[]
}

/** Stable empty value — a fresh object per read would re-render on every store
 *  change (the "getSnapshot should be cached" trap in React 19). */
const EMPTY_DRAFT: Draft = { text: '', attachments: [] }

interface DraftStore {
  draftsByKey: Record<string, Draft>
  setDraft: (key: string, patch: Partial<Draft>) => void
  clearDraft: (key: string) => void
  /** Reset everything (logout on a shared browser). */
  reset: () => void
}

export const DRAFT_STORAGE_KEY = 'ai-council-drafts'

export const useDraftStore = create<DraftStore>()(persist((set) => ({
  draftsByKey: {},

  setDraft: (key, patch) =>
    set((state) => ({
      draftsByKey: {
        ...state.draftsByKey,
        [key]: { ...(state.draftsByKey[key] ?? EMPTY_DRAFT), ...patch },
      },
    })),

  clearDraft: (key) =>
    set((state) => {
      const { [key]: _removed, ...rest } = state.draftsByKey
      void _removed
      return { draftsByKey: rest }
    }),

  reset: () => set({ draftsByKey: {} }),
}), {
  name: DRAFT_STORAGE_KEY,
  version: 1,
  storage: createJSONStorage(() => localStorage),
  // Text only — see the header note on stale attachment chips.
  partialize: (state) => ({
    draftsByKey: Object.fromEntries(
      Object.entries(state.draftsByKey)
        .filter(([, d]) => d.text !== '')
        .map(([key, d]) => [key, { text: d.text, attachments: [] }]),
    ),
  }),
}))

/** Draft key for an AI Chat conversation. A chat that has no conversation yet
 *  (the "New chat" screen) still gets a slot of its own. */
export function chatDraftKey(conversationId: string | undefined): string {
  return `chat:${conversationId ?? 'new'}`
}

/** Draft key for a workspace task. */
export function taskDraftKey(taskId: string): string {
  return `task:${taskId}`
}

interface UseDraftResult<A> {
  text: string
  attachments: A[]
  setText: (text: string) => void
  setAttachments: (update: A[] | ((prev: A[]) => A[])) => void
  /** Drop the whole draft — call after a message is sent. */
  clear: () => void
}

/**
 * Read/write the draft stored under `key`, typed to the caller's attachment
 * shape. Switching `key` swaps the draft under the input without remounting it.
 */
export function useDraft<A>(key: string): UseDraftResult<A> {
  const draft = useDraftStore((s) => s.draftsByKey[key]) ?? EMPTY_DRAFT
  const setDraft = useDraftStore((s) => s.setDraft)
  const clearDraft = useDraftStore((s) => s.clearDraft)

  const setText = useCallback(
    (text: string) => setDraft(key, { text }),
    [key, setDraft],
  )

  const setAttachments = useCallback(
    (update: A[] | ((prev: A[]) => A[])) => {
      // Read through the store (not the render-time snapshot) so several
      // updates within one tick — e.g. parallel uploads resolving — compose
      // instead of overwriting each other.
      const prev = (useDraftStore.getState().draftsByKey[key] ?? EMPTY_DRAFT)
        .attachments as A[]
      const next = typeof update === 'function'
        ? (update as (p: A[]) => A[])(prev)
        : update
      setDraft(key, { attachments: next })
    },
    [key, setDraft],
  )

  const clear = useCallback(() => clearDraft(key), [key, clearDraft])

  return {
    text: draft.text,
    attachments: draft.attachments as A[],
    setText,
    setAttachments,
    clear,
  }
}
