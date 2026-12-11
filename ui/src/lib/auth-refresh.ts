/**
 * Single-flight access-token refresh.
 *
 * One concurrent rotation per browser instance, coordinated across tabs via
 * the Web Locks API.  Designed so the only place in the UI that should ever
 * hit `/api/v1/auth/refresh` is `doFetch` below — every other module imports
 * `refreshAccessToken()` and gets in-tab + cross-tab deduplication for free.
 *
 * The server-side mirror of this is the Lua-based atomic rotation with a 60s
 * replay-aware grace window (ADR-028); the client side keeps the volume of
 * concurrent rotations to ~1 per user so the grace window almost never has
 * to absorb anything in practice.
 */

const TOKEN_KEY = 'ai-council-token'
const USER_KEY = 'ai-council-user'
const LOCK_NAME = 'ai-council-auth-refresh'
const LOCK_TIMEOUT_MS = 15_000
const FETCH_RETRY_STATUSES = new Set([502, 503, 504])
const FETCH_RETRY_MAX = 2
const TOKEN_FRESH_MARGIN_SEC = 10
const PROACTIVE_REFRESH_MARGIN_SEC = 30

export interface UserInfo {
  name: string
  email: string
  role: string
  draft_mode?: boolean
}

export interface RefreshResult {
  access_token: string
  user: UserInfo
}

interface LockManager {
  request<T>(
    name: string,
    options: { mode?: 'exclusive' | 'shared'; signal?: AbortSignal },
    callback: (lock: unknown) => Promise<T>,
  ): Promise<T>
}

let inFlight: Promise<RefreshResult | null> | null = null

export function isAccessTokenExpired(
  token: string,
  marginSec: number = PROACTIVE_REFRESH_MARGIN_SEC,
): boolean {
  try {
    const segments = token.split('.')
    if (segments.length !== 3) return true
    const payload = JSON.parse(atob(segments[1])) as { exp?: number }
    if (typeof payload.exp !== 'number') return true
    return payload.exp * 1000 < Date.now() + marginSec * 1000
  } catch {
    return true
  }
}

function readResultFromStorage(): RefreshResult | null {
  const token = localStorage.getItem(TOKEN_KEY)
  const userRaw = localStorage.getItem(USER_KEY)
  if (!token || !userRaw) return null
  try {
    return { access_token: token, user: JSON.parse(userRaw) as UserInfo }
  } catch {
    return null
  }
}

async function sleep(ms: number): Promise<void> {
  await new Promise<void>((r) => setTimeout(r, ms))
}

async function doFetch(): Promise<RefreshResult | null> {
  for (let attempt = 0; attempt <= FETCH_RETRY_MAX; attempt++) {
    let resp: Response
    try {
      resp = await fetch('/api/v1/auth/refresh', {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      })
    } catch {
      if (attempt < FETCH_RETRY_MAX) {
        await sleep(1000 * (attempt + 1))
        continue
      }
      return null
    }

    if (resp.ok) {
      const data = (await resp.json()) as {
        access_token: string
        user: UserInfo
      }
      const result: RefreshResult = {
        access_token: data.access_token,
        user: data.user,
      }
      localStorage.setItem(TOKEN_KEY, result.access_token)
      localStorage.setItem(USER_KEY, JSON.stringify(result.user))
      window.dispatchEvent(
        new CustomEvent('ai-council-token-updated', { detail: result }),
      )
      return result
    }

    // Refresh chain dead — caller decides whether to redirect.
    if (resp.status === 401) return null

    if (FETCH_RETRY_STATUSES.has(resp.status) && attempt < FETCH_RETRY_MAX) {
      await sleep(1000 * (attempt + 1))
      continue
    }
    return null
  }
  return null
}

async function withCrossTabLock(): Promise<RefreshResult | null> {
  // A sibling tab may have refreshed while we waited for the lock.
  const cached = readResultFromStorage()
  if (cached && !isAccessTokenExpired(cached.access_token, TOKEN_FRESH_MARGIN_SEC)) {
    return cached
  }
  return doFetch()
}

function getLockManager(): LockManager | null {
  const navWithLocks = navigator as unknown as { locks?: LockManager }
  return navWithLocks.locks ?? null
}

/**
 * THE single chokepoint for obtaining an access token to attach to a request.
 *
 * Returns a token guaranteed fresh for at least `PROACTIVE_REFRESH_MARGIN_SEC`,
 * refreshing (single-flight, cross-tab) when the stored one is missing or
 * within that margin of expiry. Every egress path — the REST interceptor and
 * every WebSocket `auth` frame — MUST get its token from here rather than
 * reading `localStorage` directly, so a stale token (clock skew, a throttled
 * background-tab refresh timer, a sleeping laptop) can never reach the wire.
 * An ESLint guard forbids direct token-key reads elsewhere to keep it that way.
 */
export async function getValidAccessToken(): Promise<string | null> {
  const fresh = peekFreshAccessToken()
  if (fresh) return fresh
  const result = await refreshAccessToken()
  return result?.access_token ?? null
}

/**
 * Synchronous companion to {@link getValidAccessToken}: returns the stored
 * token IFF it is still fresh within the margin, else null. Lets a
 * latency-sensitive caller (opening a WebSocket) attach a token without an
 * async hop on the common fresh path — `peekFreshAccessToken() ?? await
 * getValidAccessToken()` opens immediately when fresh, refreshing only when not.
 */
export function peekFreshAccessToken(): string | null {
  const token = localStorage.getItem(TOKEN_KEY)
  return token && !isAccessTokenExpired(token) ? token : null
}

export async function refreshAccessToken(): Promise<RefreshResult | null> {
  if (inFlight) return inFlight

  const locks = getLockManager()
  if (!locks) {
    inFlight = doFetch()
    try {
      return await inFlight
    } finally {
      inFlight = null
    }
  }

  inFlight = (async () => {
    try {
      return await locks.request(
        LOCK_NAME,
        {
          mode: 'exclusive',
          signal: AbortSignal.timeout(LOCK_TIMEOUT_MS),
        },
        () => withCrossTabLock(),
      )
    } catch {
      // Lock acquisition timed out (e.g. holder tab is frozen or backgrounded
      // by the OS so its callback never resolves).  Fall back to a direct
      // fetch — concurrent in-tab callers still de-dupe via `inFlight`.
      return doFetch()
    }
  })()
  try {
    return await inFlight
  } finally {
    inFlight = null
  }
}

/**
 * Test-only: clear the in-flight promise so consecutive tests do not bleed
 * state.  Not exported as part of the public surface in production builds.
 */
export function _resetInFlightForTests(): void {
  inFlight = null
}
