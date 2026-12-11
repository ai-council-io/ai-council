import type { RateLimitStatus } from '../api/use-claude-ws'

/**
 * Decide whether the rate-limit banner should be rendered.
 *
 * Show the banner ONLY when there's an actionable signal about the
 * current limit — i.e. the model is approaching it (``warning``) or
 * has hit it (``exceeded``).  Do NOT show it for ``allowed`` status
 * even if ``overageDisabledReason`` is set: org-level overage policy
 * is informational metadata that the bridge reports on every rate
 * envelope, and surfacing it as a yellow "5-hour limit allowed"
 * warning trains users to ignore the banner — by the time a real
 * exceedance fires, it looks like the same noise.
 *
 * The ``overageDisabledReason`` is still surfaced INSIDE the banner
 * when it does show (see ``overageNote`` below), so the user still
 * sees the policy context the moment it actually matters.
 *
 * Audit follow-up T0: report that a healthy session was displaying
 * "5-hour limit allowed · overage disabled (org_level_disabled)".
 *
 * WHO sees it is decided, not overlooked: every person in the chat, not only an
 * administrator, although the allowance is the bridge owner's subscription. Raised
 * by a tutorial recording on 2026-10-12; the owner chose to keep it shown to all
 * (ADR-203, item 4) — a limit about to stop every answer concerns everyone asking.
 */
export function shouldShowRateLimitBanner(
  status: RateLimitStatus | null,
): boolean {
  if (status === null) return false
  return status.status !== 'allowed'
}


/**
 * When the allowance comes back, at a precision a person can act on.
 *
 * Past two days the minutes are noise: "in 115h 10m" is a number to decode,
 * "in 5 days" is an answer.
 */
export function formatReset(resetsAt: number): string {
  if (!resetsAt) return 'at an unknown time'
  const diffMs = resetsAt * 1000 - Date.now()
  if (diffMs <= 0) return 'soon'
  const mins = Math.floor(diffMs / 60_000)
  if (mins < 60) return `in ${mins}m`
  const hrs = Math.floor(mins / 60)
  if (hrs >= 48) {
    const days = Math.round(hrs / 24)
    return `in ${days} days`
  }
  const remMins = mins % 60
  return remMins ? `in ${hrs}h ${remMins}m` : `in ${hrs}h`
}

/**
 * The allowance window, DERIVED from the vendor's name rather than enumerated.
 *
 * A two-entry map (`five_hour`, `weekly`) used to sit here, falling through to
 * the raw token for anything else. The CLI then began sending `seven_day`, and
 * the banner read "seven_day limit" at a person. That is the
 * hand-maintained-registry failure in miniature — it degrades silently, and the
 * repair is not a third row.
 *
 * `five_hour` -> "five-hour", `seven_day` -> "seven-day", `weekly` -> "weekly".
 * Whatever window the vendor adds next reads as English with no edit here.
 */
export function limitWindowLabel(rateLimitType: string): string {
  const words = rateLimitType.trim().split('_').filter(Boolean)
  return words.length > 0 ? words.join('-') : 'usage'
}

/**
 * What the banner SAYS — never the wire value.
 *
 * `${status.status}` used to be interpolated straight in, so a status the
 * vendor spells `allowed_warning` produced "limit allowed_warning": a banner
 * saying "allowed" while wearing warning colours. Two states matter to the
 * person — the allowance is gone, or it is close — and the banner only renders
 * when the status is not `allowed`, so "close" is true of everything else.
 */
export function limitHeadline(status: RateLimitStatus): string {
  const window = limitWindowLabel(status.rateLimitType)
  return status.status === 'exceeded'
    ? `Your ${window} usage limit is used up`
    : `You are close to your ${window} usage limit`
}
