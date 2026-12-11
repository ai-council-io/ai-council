/**
 * The proactive refresher must not spin when refresh is permanently failing.
 *
 * 2026-08-10: a tab holding an expired access token with no refresh cookie sent
 * 29 881 `POST /auth/refresh` in three minutes — ~166/s, for hours — and pushed
 * api-gateway to ~48 % of a core.
 *
 * The arithmetic:
 *
 *   refreshIn = max(min(lifetime * 0.7, timeUntilExpiry - 60_000), 0)
 *
 * For an already-expired token `timeUntilExpiry - 60_000` is negative, so
 * `refreshIn` is 0 — correct for the FIRST attempt, you do want it immediately.
 * Then the old code did:
 *
 *   await refreshAccessToken()
 *   scheduleRefresh()          // rebuild from the CURRENT token
 *
 * The refresh fails, localStorage still holds the same expired token, so the next
 * delay is 0 again. The comment said "whether refresh succeeded or not" — the
 * failure case was considered; its consequence, an unbounded loop, was not.
 *
 * Timers are faked, so "no delay" shows up as a test that never stops advancing
 * rather than as a slow test.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'

const mockRefresh = vi.fn()
const mockLogout = vi.fn()

vi.mock('@/lib/auth-refresh', () => ({
  refreshAccessToken: () => mockRefresh(),
}))
vi.mock('@/lib/logout', () => ({
  logoutAndClearState: () => mockLogout(),
}))

const TOKEN_KEY = 'ai-council-token'

/** A JWT whose exp/iat we control. Signature is irrelevant — the hook only
 *  base64-decodes the payload. */
function token({ ageSec, lifetimeSec }: { ageSec: number; lifetimeSec: number }) {
  const iat = Math.floor(Date.now() / 1000) - ageSec
  const payload = { iat, exp: iat + lifetimeSec }
  return `h.${btoa(JSON.stringify(payload))}.s`
}

async function renderTokenRefresh() {
  const { useTokenRefresh } = await import('./use-token-refresh')
  return renderHook(() => useTokenRefresh())
}

describe('a permanently failing refresh must not spin', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    mockRefresh.mockReset()
    mockLogout.mockReset()
    localStorage.clear()
    vi.resetModules()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('does not retry immediately after a failure', async () => {
    // Expired token + failing refresh = the exact 2026-08-10 state.
    localStorage.setItem(TOKEN_KEY, token({ ageSec: 7300, lifetimeSec: 7200 }))
    mockRefresh.mockResolvedValue(null)

    await renderTokenRefresh()
    await vi.advanceTimersByTimeAsync(0)
    const afterFirst = mockRefresh.mock.calls.length

    // One second of wall clock. The old code fitted as many attempts in here as
    // the event loop allowed.
    await vi.advanceTimersByTimeAsync(1000)

    expect(mockRefresh.mock.calls.length).toBe(afterFirst)
  })

  it('backs off further with each consecutive failure', async () => {
    localStorage.setItem(TOKEN_KEY, token({ ageSec: 7300, lifetimeSec: 7200 }))
    mockRefresh.mockResolvedValue(null)

    await renderTokenRefresh()
    await vi.advanceTimersByTimeAsync(0)

    // Two windows of equal length: the second must contain no more attempts than
    // the first, because the delay is growing.
    await vi.advanceTimersByTimeAsync(30_000)
    const inFirstWindow = mockRefresh.mock.calls.length
    await vi.advanceTimersByTimeAsync(30_000)
    const inSecondWindow = mockRefresh.mock.calls.length - inFirstWindow

    expect(inSecondWindow).toBeLessThanOrEqual(inFirstWindow)
    // And the whole minute must stay in single digits, not thousands.
    expect(mockRefresh.mock.calls.length).toBeLessThan(10)
  })

  it('gives up and logs out rather than retrying forever', async () => {
    // A dead session cannot be recovered by asking again. The 401 interceptor
    // already answers this case with logout; the scheduler had no such path, so
    // it looped instead — and because /auth/* is skipped by that interceptor,
    // nothing else ever forced the issue.
    localStorage.setItem(TOKEN_KEY, token({ ageSec: 7300, lifetimeSec: 7200 }))
    mockRefresh.mockResolvedValue(null)

    await renderTokenRefresh()
    await vi.advanceTimersByTimeAsync(10 * 60_000)

    expect(mockLogout).toHaveBeenCalled()
  })
})

describe('the healthy path is unchanged', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    mockRefresh.mockReset()
    mockLogout.mockReset()
    localStorage.clear()
    vi.resetModules()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('refreshes at ~70% of a fresh token lifetime, not before', async () => {
    localStorage.setItem(TOKEN_KEY, token({ ageSec: 0, lifetimeSec: 3600 }))
    mockRefresh.mockResolvedValue({ access_token: 'new', user: {} })

    await renderTokenRefresh()
    await vi.advanceTimersByTimeAsync(30 * 60_000)
    expect(mockRefresh).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(15 * 60_000)
    expect(mockRefresh).toHaveBeenCalled()
  })

  it('never logs out while refresh is succeeding', async () => {
    localStorage.setItem(TOKEN_KEY, token({ ageSec: 0, lifetimeSec: 600 }))
    mockRefresh.mockImplementation(async () => {
      // A successful rotation replaces the token, which is what resets the
      // cadence in production.
      localStorage.setItem(TOKEN_KEY, token({ ageSec: 0, lifetimeSec: 600 }))
      return { access_token: 'new', user: {} }
    })

    await renderTokenRefresh()
    await vi.advanceTimersByTimeAsync(60 * 60_000)

    expect(mockLogout).not.toHaveBeenCalled()
    expect(mockRefresh).toHaveBeenCalled()
  })

  it('does nothing at all without a token', async () => {
    await renderTokenRefresh()
    await vi.advanceTimersByTimeAsync(60_000)

    expect(mockRefresh).not.toHaveBeenCalled()
    expect(mockLogout).not.toHaveBeenCalled()
  })
})
