/**
 * The address of one ticket: `/projects/<id>/tickets/<external-id>` (ADR-203).
 *
 * A ticket's identity is the tracker's own number or key — short and URL-safe — so the address is
 * a path and nothing is encoded. It used to travel as `?ticket=<id>`, which reads like a filter.
 * `TICKET_PARAM` remains only to READ that old form and redirect it; nothing new produces it.
 */
export const TICKET_PARAM = 'ticket'

export function ticketHref(projectId: string | undefined, externalId: string): string {
  return `/projects/${projectId}/tickets/${encodeURIComponent(externalId)}`
}

/** A ticket as people write it: `#123` for a number (Redmine, GitHub), the key as it stands for
 *  a key that carries its project (Jira's `KC-12`). */
export function ticketRef(externalId: string): string {
  return /^\d+$/.test(externalId) ? `#${externalId}` : externalId
}
