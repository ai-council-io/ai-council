/**
 * Tests for ADR-028 client-side single-flight refresh.
 *
 * The whole point of this module is to make sure we hit `/api/v1/auth/refresh`
 * exactly once even when 5 tabs/hooks ask for a fresh token at the same time,
 * so most of these tests assert "fetch was called N times" against a vi.fn()
 * stub of global fetch.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  _resetInFlightForTests,
  getValidAccessToken,
  isAccessTokenExpired,
  refreshAccessToken,
  type RefreshResult,
} from './auth-refresh'

const TOKEN_KEY = 'ai-council-token'
const USER_KEY = 'ai-council-user'

const FRESH_USER = { name: 'A', email: 'a@b.c', role: 'user', draft_mode: false }

function farFutureToken(): string {
  // Synthetic JWT with exp far in the future — payload only matters for atob.
  const header = btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' }))
  const payload = btoa(
    JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 }),
  )
  return `${header}.${payload}.signature`
}

function expiredToken(): string {
  const header = btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' }))
  const payload = btoa(
    JSON.stringify({ exp: Math.floor(Date.now() / 1000) - 3600 }),
  )
  return `${header}.${payload}.signature`
}

function mockFetchOk(token: string = 'NEW_TOKEN'): ReturnType<typeof vi.fn> {
  const stub = vi.fn(async () => ({
    ok: true,
    status: 200,
    json: async () => ({ access_token: token, user: FRESH_USER }),
  }))
  vi.stubGlobal('fetch', stub)
  return stub
}

function setLocks(stub: object | null): void {
  Object.defineProperty(navigator, 'locks', {
    value: stub ?? undefined,
    configurable: true,
  })
}

beforeEach(() => {
  localStorage.clear()
  _resetInFlightForTests()
  // Default: a passthrough lock manager — synchronously calls the callback.
  setLocks({
    request: async (
      _name: string,
      _opts: unknown,
      cb: (lock: unknown) => unknown,
    ) => cb(null),
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  _resetInFlightForTests()
  localStorage.clear()
  setLocks(null)
})

describe('isAccessTokenExpired', () => {
  it('reports a far-future token as fresh', () => {
    expect(isAccessTokenExpired(farFutureToken())).toBe(false)
  })
  it('reports an expired token as expired', () => {
    expect(isAccessTokenExpired(expiredToken())).toBe(true)
  })
  it('reports a malformed token as expired', () => {
    expect(isAccessTokenExpired('not-a-jwt')).toBe(true)
  })
  it('respects the margin parameter', () => {
    // Token expiring in 5s — fresh with 1s margin, expired with 30s.
    const header = btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' }))
    const payload = btoa(
      JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 5 }),
    )
    const token = `${header}.${payload}.sig`
    expect(isAccessTokenExpired(token, 1)).toBe(false)
    expect(isAccessTokenExpired(token, 30)).toBe(true)
  })
})

describe('getValidAccessToken — the egress chokepoint', () => {
  it('returns the stored token WITHOUT refreshing when it is still fresh', async () => {
    const fetchStub = mockFetchOk('SHOULD_NOT_BE_USED')
    localStorage.setItem(TOKEN_KEY, farFutureToken())
    const tok = await getValidAccessToken()
    expect(tok).toBe(localStorage.getItem(TOKEN_KEY))
    expect(fetchStub).not.toHaveBeenCalled()
  })

  it('refreshes when the stored token is within the expiry margin', async () => {
    const fetchStub = mockFetchOk('FRESH_TOKEN')
    localStorage.setItem(TOKEN_KEY, expiredToken())
    const tok = await getValidAccessToken()
    expect(tok).toBe('FRESH_TOKEN')
    expect(fetchStub).toHaveBeenCalledTimes(1)
  })

  it('refreshes when there is no stored token', async () => {
    const fetchStub = mockFetchOk('FRESH_TOKEN')
    const tok = await getValidAccessToken()
    expect(tok).toBe('FRESH_TOKEN')
    expect(fetchStub).toHaveBeenCalledTimes(1)
  })

  it('returns null when the refresh chain is dead (so the caller can bail)', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 401 })))
    localStorage.setItem(TOKEN_KEY, expiredToken())
    expect(await getValidAccessToken()).toBeNull()
  })
})

describe('refreshAccessToken — in-tab single flight', () => {
  it('5 parallel calls produce exactly one fetch', async () => {
    const fetchStub = mockFetchOk('SHARED_TOKEN')

    const results = await Promise.all([
      refreshAccessToken(),
      refreshAccessToken(),
      refreshAccessToken(),
      refreshAccessToken(),
      refreshAccessToken(),
    ])

    expect(fetchStub).toHaveBeenCalledTimes(1)
    expect(results.every((r) => r?.access_token === 'SHARED_TOKEN')).toBe(true)
  })

  it('falls back to in-tab dedup when navigator.locks is missing', async () => {
    setLocks(null)
    const fetchStub = mockFetchOk('FALLBACK_TOKEN')

    const results = await Promise.all([
      refreshAccessToken(),
      refreshAccessToken(),
      refreshAccessToken(),
      refreshAccessToken(),
      refreshAccessToken(),
    ])

    expect(fetchStub).toHaveBeenCalledTimes(1)
    expect(results.every((r) => r?.access_token === 'FALLBACK_TOKEN')).toBe(true)
  })
})

describe('refreshAccessToken — storage shortcut', () => {
  it('returns the cached token without fetching when storage is fresh', async () => {
    const fresh = farFutureToken()
    localStorage.setItem(TOKEN_KEY, fresh)
    localStorage.setItem(USER_KEY, JSON.stringify(FRESH_USER))
    const fetchStub = mockFetchOk('SHOULD_NOT_BE_CALLED')

    const result = await refreshAccessToken()

    expect(fetchStub).not.toHaveBeenCalled()
    expect(result?.access_token).toBe(fresh)
    expect(result?.user.email).toBe(FRESH_USER.email)
  })
})

describe('refreshAccessToken — failure paths', () => {
  it('returns null on 401 without redirecting', async () => {
    const originalHref = window.location.href
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: false,
      status: 401,
      json: async () => ({}),
    })))

    const result = await refreshAccessToken()

    expect(result).toBeNull()
    // Utility must not redirect — that's the caller's job.
    expect(window.location.href).toBe(originalHref)
  })

  it('retries on 502 and succeeds on the second attempt', async () => {
    let calls = 0
    vi.stubGlobal('fetch', vi.fn(async () => {
      calls += 1
      if (calls === 1) {
        return { ok: false, status: 502, json: async () => ({}) }
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({ access_token: 'AFTER_502', user: FRESH_USER }),
      }
    }))

    const result = await refreshAccessToken()

    expect(calls).toBe(2)
    expect(result?.access_token).toBe('AFTER_502')
  })

  it('falls back to a direct fetch when the cross-tab lock times out', async () => {
    const fetchStub = mockFetchOk('AFTER_LOCK_TIMEOUT')
    setLocks({
      request: async () => {
        // Simulate AbortSignal.timeout firing on a frozen lock holder.
        throw Object.assign(new Error('Lock acquisition aborted'), {
          name: 'TimeoutError',
        })
      },
    })

    const result = await refreshAccessToken()

    expect(fetchStub).toHaveBeenCalledTimes(1)
    expect(result?.access_token).toBe('AFTER_LOCK_TIMEOUT')
  })
})

describe('refreshAccessToken — side effects', () => {
  it('persists token + user and dispatches CustomEvent on success', async () => {
    mockFetchOk('PERSISTED_TOKEN')
    let captured: RefreshResult | null = null
    const handler = (e: Event) => {
      captured = (e as CustomEvent<RefreshResult>).detail
    }
    window.addEventListener('ai-council-token-updated', handler)

    try {
      const result = await refreshAccessToken()

      expect(result?.access_token).toBe('PERSISTED_TOKEN')
      expect(localStorage.getItem(TOKEN_KEY)).toBe('PERSISTED_TOKEN')
      expect(JSON.parse(localStorage.getItem(USER_KEY) ?? 'null')).toEqual(
        FRESH_USER,
      )
      expect(captured).not.toBeNull()
      expect((captured as RefreshResult | null)?.user.email).toBe(
        FRESH_USER.email,
      )
    } finally {
      window.removeEventListener('ai-council-token-updated', handler)
    }
  })
})
