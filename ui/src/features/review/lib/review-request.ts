import type { ReviewActivity } from '../api/use-review-state'

/**
 * What the page does with a person's review request, by its state (ADR-184).
 *
 * A press of Review that could not start a run yet — the line was not analysed — is kept by
 * review-service as that person's request, and the automatic review asks for it again every few
 * minutes until a run starts: the review no longer depends on this tab staying open (keycloak
 * !53279, 2026-09-29, analysed three minutes after the person left and never reviewed).
 *
 *     waiting    open: the analysis has not landed yet; the review starts by itself
 *     started    closed as dispatched: the run it started, or that run's review, speaks
 *     declined   closed as refused: review-service refused for a reason no wait repairs
 *     lapsed     closed as expired: nothing could serve it within a day
 *
 * The page's words are its own, never the wire's: the panel branches on THESE, so a gate can
 * tell a decision made here from a state name spelled somewhere else.
 *
 * Keyed by `ReviewRequestState`'s lower-cased NAME — a mirror of the proto, not a second
 * definition: `tests/unit/test_contracts/test_every_request_state_reaches_the_screen.py` derives
 * the members and fails until each one is decided here. A state this build has never heard of
 * reads `undefined` and is shown as nothing: a request the page cannot describe is not claimed.
 */
export type RequestShown = 'waiting' | 'started' | 'declined' | 'lapsed'

export const REQUEST_SHOWN: Readonly<Record<string, RequestShown>> = {
  open: 'waiting',
  dispatched: 'started',
  refused: 'declined',
  expired: 'lapsed',
}

/** A request waiting for its line's analysis. */
export function requestWaiting(activity: ReviewActivity | null | undefined): boolean {
  return !!activity?.request && REQUEST_SHOWN[activity.request.state] === 'waiting'
}

/**
 * Something is going on with the line — a run going or a request waiting — so the screens that
 * show it keep asking. Closed requests are history: nothing about them changes by asking again.
 */
export function activityIsLive(activity: ReviewActivity | null | undefined): boolean {
  return !!activity && (activity.run_id !== '' || requestWaiting(activity))
}

/**
 * The part of a line's activity that a later read of the line would show differently: the run
 * going, and a waiting request with how often the automatic review asked since (the panel's "Last
 * answer" moves with it). Two activities with one signature render one panel. `null` reads as
 * nothing going on — what a listing's absent line means.
 *
 * What it leaves out, on purpose. The run's progress counters: they move with every model call and
 * the run's own poll follows them — comparing them would re-read the heavy line state every half
 * minute of every run. Closed requests: the listing never carries them, and nothing about them
 * changes by asking. And, with `requestsReadable` false, every request: a listing that could not
 * read requests says nothing about them, and reading that silence as "none" would re-read every
 * waiting line on every poll.
 */
export function liveSignature(
  activity: ReviewActivity | null | undefined,
  requestsReadable = true,
): string {
  const run = activity?.run_id ?? ''
  const request = requestsReadable && activity?.request && requestWaiting(activity)
    ? `${activity.request.requested_at ?? ''}#${activity.request.attempts}`
    : ''
  return `${run}|${request}`
}
