/**
 * Centralised logout helper.
 *
 * The auth flow used to scatter token-clearing + redirect across three
 * call sites (``lib/api-client.ts`` on 401, ``features/chat/api/use-claude-ws.ts``
 * on refresh failure, ``features/workspace/api/use-task-ws.ts`` same).
 * Each site removed the token from localStorage and redirected to ``/``
 * — but NONE cleared user-owned client state.  On a shared computer
 * that means the next user to log in saw the previous user's chat
 * history (audit finding N4: chat-store ``persist(...)`` middleware
 * keeps ``messagesByProject`` indefinitely).
 *
 * It is THE single logout action: the interactive "Sign out" button and
 * every involuntary-logout path (401, dead WebSocket refresh) funnel
 * through here.  Adding a new piece of per-user state (e.g. future
 * settings cache, draft messages) is a one-line edit instead of grepping
 * for ``localStorage.removeItem``.
 */

import { useChatStore } from '@/features/chat/store/chat-store'
import { useDraftStore } from '@/stores/draft-store'

// Best-effort deadline for the server-side revoke.  Long enough to complete
// on a healthy gateway, short enough that a down/offline gateway can never
// trap the user on a dead screen — we clear the client and redirect anyway.
const LOGOUT_TIMEOUT_MS = 4000


/**
 * End the session: revoke it server-side, clear all per-user client state,
 * and redirect to ``/``.
 *
 * Order matters. We ``await`` ``POST /api/v1/auth/logout`` FIRST because that
 * is the step that actually ends the session — it revokes the refresh-token
 * family and clears the httpOnly ``refresh_token`` / ``ai_council_access``
 * cookies. Without it the refresh cookie survives, and the very next
 * ``/auth/refresh`` (fired by the request interceptor right after we redirect)
 * silently re-mints an access token: the user "signs out", reloads, and lands
 * right back where they were. Awaiting (not fire-and-forget) closes that race
 * deterministically before the reload. The call is best-effort and bounded by
 * ``LOGOUT_TIMEOUT_MS`` + ``keepalive`` so an offline / down gateway degrades
 * to a purely local logout rather than wedging the UI.
 *
 * Then scrubs, in order:
 *   - ``localStorage["ai-council-token"]`` + ``["ai-council-user"]``
 *   - the in-memory chat store (``messagesByConversation``) so the next
 *     user on a shared browser doesn't see the previous user's live
 *     session view. Conversation history itself is backend-owned and
 *     scoped per user, so there's nothing else to purge — but resetting
 *     the in-memory view is still required (audit finding N4).
 *   - the in-memory draft store (per-conversation / per-task compose
 *     buffers), for the same reason.
 *   - legacy ``localStorage["chat-store"]`` + ``sessionStorage["claude-session:*"]``
 *     keys (from the pre-migration-025 localStorage scheme) as a one-time
 *     belt-and-suspenders cleanup; harmless once they're gone.
 *
 * Then redirects to ``/`` (the login page when unauthenticated).
 */
export async function logoutAndClearState(): Promise<void> {
  try {
    await fetch('/api/v1/auth/logout', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
      keepalive: true,
      signal: AbortSignal.timeout(LOGOUT_TIMEOUT_MS),
    })
  } catch {
    /* offline / gateway down / timeout — clear the client and redirect anyway */
  }

  try {
    localStorage.removeItem('ai-council-token')
    localStorage.removeItem('ai-council-user')
  } catch {
    /* localStorage unavailable (private mode quirks) */
  }

  try {
    useChatStore.getState().reset()
    // Half-written messages are user-owned too — a shared browser must not hand
    // the next user someone else's compose buffer. Drafts survive a reload now
    // (they are the only copy of text the server has never seen), so clearing
    // the in-memory map is no longer enough — the persisted key goes too.
    useDraftStore.getState().reset()
    useDraftStore.persist.clearStorage()
  } catch {
    /* defensive — never let store errors block the redirect */
  }

  try {
    // Legacy keys from the old localStorage-backed chat (pre-025).
    localStorage.removeItem('chat-store')
    const sessionKeys: string[] = []
    for (let i = 0; i < sessionStorage.length; i += 1) {
      const k = sessionStorage.key(i)
      if (k && k.startsWith('claude-session:')) sessionKeys.push(k)
    }
    for (const k of sessionKeys) sessionStorage.removeItem(k)
  } catch {
    /* ignore */
  }

  window.location.href = '/'
}
