// HTTP status → user-facing message for every forge settings mutation
// surface (per-user credentials AND deployment config), so the whole page
// speaks one vocabulary. Knowledge:
// "t1-11-c-i-system-config-admin-rest-surface-ui-contract-for-t1-11-c-ii".
//
// This used to exist twice — once here, once in the deleted
// ForgeProvidersPage — with a comment on the copy begging whoever exported
// the original to come back and dedupe it. Folding the admin page into
// Settings → Git Forges is that moment.
export function readableError(err: unknown, fallback: string): string {
  const status = (err as { response?: { status?: number } })?.response?.status
  const detail =
    (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
  if (status === 400) return `${detail ?? 'Invalid value.'}`
  // Two different denials reach this branch — a non-admin touching
  // deployment config, and a user without settings:forge_providers touching
  // their own app — so the server's own detail wins when it says which.
  if (status === 403) {
    return detail ?? "You don't have permission to change forge settings."
  }
  if (status === 412) {
    return (
      detail ??
      'AI Council encryption keys not configured. Operator must set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS and restart state-service.'
    )
  }
  if (status === 422) return 'Value cannot be empty or exceed 16 KB.'
  if (status === 503) return 'State service unavailable. Try again.'
  return detail ?? fallback
}
