import { QueryClient } from '@tanstack/react-query'
import type { DefaultOptions } from '@tanstack/react-query'

/**
 * The app-wide retry policy: repeat a failed read only when the next ask can answer differently.
 *
 * What it does NOT do: judge a status the request never got — no response at all (offline, a
 * dropped connection, a queryFn that threw) is repeated, because nothing has been answered yet.
 *
 * Repeated, three times at most: no response, any 5xx, 408 (timed out) and 429 (come back later).
 * NOT repeated: every other 4xx. That is the server's considered answer about THIS request, and
 * asking again returns it again — the retries only hold a spinner over it for the whole backoff
 * (~7 s, measured on the role page before 2026-09-21). The old policy spared only 401/403, so
 * queries had begun switching retries off one by one for this reason: the ticket sources ("a 403 is
 * an expected outcome, not a transient fault") and the forge branches (a re-auth refusal, 409) now
 * take this policy instead, and with it get their 5xx repeated. Other `retry` settings stay at
 * their call sites, each for a reason of its own — among them two mutations that never repeat a write,
 * `health-score` asking once more at most, and the open merge requests, where a forge refusal of
 * any status must show at once.
 */
export function retryWhileTheAnswerCanChange(failureCount: number, error: unknown): boolean {
  const status = answeredStatus(error)
  if (status !== undefined && status >= 400 && status < 500 && status !== 408 && status !== 429) {
    return false
  }
  return failureCount < 3
}

function answeredStatus(error: unknown): number | undefined {
  if (!error || typeof error !== 'object') return undefined
  const direct = (error as { status?: unknown }).status
  if (typeof direct === 'number') return direct
  const nested = (error as { response?: { status?: unknown } }).response?.status
  return typeof nested === 'number' ? nested : undefined
}

/**
 * What every query in this app runs under — exported so a TEST can run under it
 * too.
 *
 * `staleTime` is five minutes, and that is not a detail a test may quietly
 * differ on: data that is still fresh does NOT refetch when its component
 * remounts, so a screen that re-reads the same key after an action gets the
 * PREVIOUS answer with no request at all. Measured live 2026-09-09 on the review
 * run control — a second dispatch rendered the first run's verdict instantly,
 * and an interceptor in the page counted zero reads. Every test in that file
 * built its own `new QueryClient()` carrying the library's default `staleTime:
 * 0`, so the defect could not appear in any of them.
 *
 * **What this composes with, and nobody writes at the call sites.**
 * `refetchOnWindowFocus` is NOT set here, so it keeps the library default of
 * `true` — and it fires only on data the client considers STALE. With
 * `staleTime` at five minutes that means a tab the user leaves and comes back
 * to within five minutes issues NO request on return. Twenty-two polling sites
 * reason about "what happens when the tab comes back"; the honest answer for
 * every one of them is "its own `refetchInterval` resuming", never the focus
 * refetch. Measured 2026-09-09 by reading the sites: only four files set
 * `refetchOnWindowFocus` at all, three of them to `false`.
 *
 * Turning the focus refetch off globally would therefore change nothing today
 * and would silently remove the only cover a site gains by SHORTENING its own
 * `staleTime` — which is what `use-vms` does.
 */
export const defaultQueryOptions: DefaultOptions = {
  queries: {
    staleTime: 5 * 60 * 1000,
    retry: retryWhileTheAnswerCanChange,
  },
}

export const queryClient = new QueryClient({ defaultOptions: defaultQueryOptions })
