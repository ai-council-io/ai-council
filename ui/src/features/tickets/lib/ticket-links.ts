import type { TicketProviderSpec } from '../api/ticket-providers'

/**
 * The kind of link a person would paste, on THEIR tracker — built from their credential's address
 * so the example is one they recognise: their own Redmine server, their GitHub Enterprise host,
 * their Jira site. Falls back to the provider's generic example when no address is known.
 */
export function exampleProjectLink(spec: TicketProviderSpec, baseUrl: string | undefined): string {
  const root = (baseUrl ?? '').trim().replace(/\/+$/, '')
  return root ? spec.exampleLink(root) : spec.linkPlaceholder
}
