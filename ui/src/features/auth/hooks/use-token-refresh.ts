import { useEffect, useRef } from 'react'

import { refreshAccessToken } from '@/lib/auth-refresh'
import { logoutAndClearState } from '@/lib/logout'

const TOKEN_KEY = 'ai-council-token'

/**
 * Backoff after a FAILED proactive refresh, and the point at which we stop.
 *
 * 2026-08-10: a tab whose access token had expired and whose refresh cookie was
 * absent sent 29 881 `POST /auth/refresh` in three minutes — ~166/s, for hours,
 * holding api-gateway at ~48 % of a core.
 *
 * The loop was arithmetic, not a bug in the request path. `refreshIn` is
 * `max(min(lifetime*0.7, timeUntilExpiry - 60_000), 0)`, which is 0 for an
 * already-expired token — right for the first attempt. But the old code then
 * rebuilt the schedule from the SAME unchanged token after a failure, so the next
 * delay was 0 as well, forever.
 *
 * A dead session cannot be recovered by asking again, so we also stop: the 401
 * interceptor already answers this with a logout, and the scheduler had no such
 * path — nor could the interceptor cover it, because it skips `/auth/*` by design.
 */
const FAILURE_BACKOFF_START_MS = 5_000
const FAILURE_BACKOFF_MAX_MS = 5 * 60_000
/** ~5 s + 10 + 20 + 40 + 80 + 160 ≈ 5 minutes of trying before giving up. */
const FAILURE_GIVE_UP_AFTER = 6

/**
 * Proactively refreshes the JWT access token before it expires.
 * Parses the token's exp claim and schedules a refresh at ~70% of lifetime.
 * The refresh endpoint uses httpOnly cookie (refresh token) — no manual handling needed.
 *
 * All actual rotation goes through `refreshAccessToken` (lib/auth-refresh) so
 * concurrent tabs and ad-hoc refresh paths share a single in-flight request.
 */
export function useTokenRefresh() {
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const failuresRef = useRef(0)

  useEffect(() => {
    let cancelled = false

    function scheduleRefresh() {
      if (cancelled) return
      if (timerRef.current) {
        clearTimeout(timerRef.current)
        timerRef.current = null
      }

      const token = localStorage.getItem(TOKEN_KEY)
      if (!token) return

      try {
        const payload = JSON.parse(atob(token.split('.')[1]))
        const exp = payload.exp as number
        const iat = (payload.iat as number) || Date.now() / 1000
        const lifetime = (exp - iat) * 1000
        const timeUntilExpiry = exp * 1000 - Date.now()

        // Refresh at 70% of lifetime, minimum 0ms
        const healthyIn = Math.max(
          Math.min(lifetime * 0.7, timeUntilExpiry - 60_000),
          0,
        )
        // After a failure the delay comes from the backoff, NOT from the token —
        // a failed refresh leaves the token untouched, so deriving the delay from
        // it again is what produced the unbounded loop.
        const failures = failuresRef.current
        const refreshIn = failures
          ? Math.min(
              FAILURE_BACKOFF_START_MS * 2 ** (failures - 1),
              FAILURE_BACKOFF_MAX_MS,
            )
          : healthyIn

        timerRef.current = setTimeout(async () => {
          const result = await refreshAccessToken()
          if (cancelled) return
          if (result) {
            failuresRef.current = 0
          } else {
            failuresRef.current += 1
            if (failuresRef.current >= FAILURE_GIVE_UP_AFTER) {
              // Stop asking. Leaving the tab in a silent retry loop is how one
              // browser reached 166 req/s, and a session this far gone cannot
              // serve the user anyway — the same verdict the 401 interceptor
              // reaches for every other endpoint.
              void logoutAndClearState()
              return
            }
          }
          // Rebuild the cadence: on success from the new token, on failure from
          // the backoff above.
          scheduleRefresh()
        }, refreshIn)
      } catch {
        // Invalid token format — ignore
      }
    }

    scheduleRefresh()

    // Re-schedule on storage changes (sibling-tab refresh fires StorageEvent).
    function onStorage(e: StorageEvent) {
      if (e.key === TOKEN_KEY) {
        // A sibling tab landing a new token is evidence the session is alive, so
        // this tab's failure streak no longer describes reality.
        failuresRef.current = 0
        scheduleRefresh()
      }
    }
    window.addEventListener('storage', onStorage)

    // Same-tab refresh fires this CustomEvent.
    function onTokenUpdate() {
      failuresRef.current = 0
      scheduleRefresh()
    }
    window.addEventListener('ai-council-token-updated', onTokenUpdate)

    return () => {
      cancelled = true
      if (timerRef.current) clearTimeout(timerRef.current)
      window.removeEventListener('storage', onStorage)
      window.removeEventListener('ai-council-token-updated', onTokenUpdate)
    }
  }, [])
}
