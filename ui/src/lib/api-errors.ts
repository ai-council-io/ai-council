import axios from 'axios'

/**
 * The message the server actually sent.
 *
 * api-gateway answers a rejected write with `{"detail": {"error": ..., "message": ...}}`
 * (see api_gateway/grpc_errors.py) and some older routes with a plain string
 * detail. Both carry the only text worth showing a user — the generic
 * "Request failed with status code 400" that axios puts in `err.message` does not.
 *
 * Order of preference:
 *  1. the server's `detail` — specific, written for this exact rejection;
 *  2. `fallback` — the caller's description of what failed, for a server
 *     that answered without one. Beats axios's boilerplate `err.message`,
 *     which only ever restates the status code the UI is already reacting to;
 *  3. `err.message` for anything that is NOT an axios error — a genuine
 *     thrown Error carries real information there.
 */
/**
 * The server's own words for this rejection, or `null` when it sent none.
 *
 * Split out of `extractApiError` so the response interceptor in `api-client.ts`
 * can apply the SAME precedence without restating it. Two copies of this order
 * would drift, and the drift would be invisible: both would keep returning a
 * string.
 */
export function serverDetail(err: unknown): string | null {
  if (!axios.isAxiosError(err)) return null
  const detail = err.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (detail && typeof detail === 'object') {
    const message = (detail as { message?: unknown }).message
    if (typeof message === 'string' && message) return message
  }
  return null
}

export function extractApiError(err: unknown, fallback = 'Request failed'): string {
  if (axios.isAxiosError(err)) {
    return serverDetail(err) ?? fallback
  }
  return err instanceof Error && err.message ? err.message : fallback
}

/**
 * The server answered 404: what was asked for is not there, or not for this caller. Read off the
 * response rather than the message, which the interceptor rewrites to the server's sentence.
 */
export function answeredNotFound(err: unknown): boolean {
  return (err as { response?: { status?: number } } | null)?.response?.status === 404
}
