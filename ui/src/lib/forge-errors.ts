import axios from 'axios'

/**
 * Forge "re-auth required" detection.
 *
 * The api-gateway maps a dead/absent forge token (forge-service
 * `ForgeReauthRequiredError`) to HTTP 409 with a structured body:
 *   { detail: { error_code: "forge_reauth_required", provider, message } }
 *
 * Any forge-backed call (branch list, MR, push) can surface this. The UI
 * keys on it to show a "reconnect your forge" CTA instead of a generic error
 * or a silent fallback.
 */

const REAUTH_CODE = 'forge_reauth_required'

interface ReauthDetail {
  error_code: string
  provider: string
  message: string
}

function reauthDetail(err: unknown): ReauthDetail | null {
  if (!axios.isAxiosError(err) || err.response?.status !== 409) return null
  const detail = (err.response.data as { detail?: unknown } | undefined)?.detail
  if (
    detail &&
    typeof detail === 'object' &&
    (detail as ReauthDetail).error_code === REAUTH_CODE
  ) {
    return detail as ReauthDetail
  }
  return null
}

/** True when the error is a forge re-auth-required (409 forge_reauth_required). */
export function isReauthRequiredError(err: unknown): boolean {
  return reauthDetail(err) !== null
}

/** The provider that needs reconnecting (e.g. "gitlab"), or null. */
export function reauthProvider(err: unknown): string | null {
  return reauthDetail(err)?.provider ?? null
}

/** Operator-readable reason, or a sensible default. */
export function reauthMessage(err: unknown): string {
  return (
    reauthDetail(err)?.message ??
    'Your forge connection expired — reconnect in Settings → Git Forges.'
  )
}
