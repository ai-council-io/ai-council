/**
 * Tests for ``logoutAndClearState`` — the single canonical logout.
 *
 * Two goals:
 *   1. Session revocation: the server-side refresh-token family + cookies
 *      MUST be revoked (``POST /api/v1/auth/logout``), otherwise the next
 *      ``/auth/refresh`` silently re-mints a session and "sign out" does
 *      nothing on reload.
 *   2. Shared-computer hygiene (audit finding N4): no per-user client state
 *      survives for the next user who logs in on the same browser.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useChatStore } from '@/features/chat/store/chat-store'
import { logoutAndClearState } from './logout'


describe('logoutAndClearState', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    useChatStore.setState({ messagesByConversation: {} })
    fetchMock = vi.fn().mockResolvedValue({ ok: true })
    vi.stubGlobal('fetch', fetchMock)
    // ``window.location.href = '/'`` would navigate jsdom; spy on the
    // setter so we can assert the redirect happened without actually
    // triggering navigation in the test environment.
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...window.location, href: 'http://localhost/projects/foo' },
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('revokes the server session via POST /api/v1/auth/logout with the cookie', async () => {
    await logoutAndClearState()
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/auth/logout',
      expect.objectContaining({ method: 'POST', credentials: 'include' }),
    )
  })

  it('still clears local state and redirects when the server call fails', async () => {
    fetchMock.mockRejectedValue(new Error('offline'))
    localStorage.setItem('ai-council-token', 'secret')
    localStorage.setItem('ai-council-user', '{"name":"A"}')
    await logoutAndClearState()
    expect(localStorage.getItem('ai-council-token')).toBeNull()
    expect(localStorage.getItem('ai-council-user')).toBeNull()
    expect(window.location.href).toBe('/')
  })

  it('removes the auth token and user blob from localStorage', async () => {
    localStorage.setItem('ai-council-token', 'secret')
    localStorage.setItem('ai-council-user', '{"name":"A","email":"a@b.c","role":"user"}')
    await logoutAndClearState()
    expect(localStorage.getItem('ai-council-token')).toBeNull()
    expect(localStorage.getItem('ai-council-user')).toBeNull()
  })

  it('clears every claude-session sessionStorage entry', async () => {
    sessionStorage.setItem('claude-session:proj-1', 'sess-A')
    sessionStorage.setItem('claude-session:proj-2', 'sess-B')
    sessionStorage.setItem('unrelated-key', 'keep')
    await logoutAndClearState()
    expect(sessionStorage.getItem('claude-session:proj-1')).toBeNull()
    expect(sessionStorage.getItem('claude-session:proj-2')).toBeNull()
    // Non-prefixed keys are preserved
    expect(sessionStorage.getItem('unrelated-key')).toBe('keep')
  })

  it('wipes the chat-store messagesByConversation', async () => {
    useChatStore.setState({
      messagesByConversation: {
        'conv-1': [{ role: 'user', content: 'private question' }],
        'conv-2': [{ role: 'assistant', content: 'private answer' }],
      },
    })
    await logoutAndClearState()
    expect(useChatStore.getState().messagesByConversation).toEqual({})
  })

  it('wipes the legacy chat-store localStorage key too (belt + suspenders)', async () => {
    localStorage.setItem('chat-store', JSON.stringify({
      state: { messagesByConversation: { 'conv-1': [{ role: 'user', content: 'x' }] } },
      version: 0,
    }))
    await logoutAndClearState()
    expect(localStorage.getItem('chat-store')).toBeNull()
  })

  it('redirects to /', async () => {
    await logoutAndClearState()
    expect(window.location.href).toBe('/')
  })

  it('does not throw when localStorage/sessionStorage operations fail', async () => {
    // Simulate a quota-exceeded / SecurityError scenario.  Real Safari
    // Private mode used to throw on every write — the helper has to be
    // safe to call even there.
    const origRemoveItem = Storage.prototype.removeItem
    vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new DOMException('quota')
    })
    try {
      await expect(logoutAndClearState()).resolves.toBeUndefined()
      // The redirect still fires even when storage scrubbing errored.
      expect(window.location.href).toBe('/')
    } finally {
      Storage.prototype.removeItem = origRemoveItem
    }
  })
})
