import { type QueryClient, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import { changeKey } from '../lib/review-changes'
import { liveSignature } from '../lib/review-request'
import type { ReviewActivity, ReviewState } from './use-review-state'

/**
 * Which lines of a project have a review going or requested (ADR-184) — what the list marks, and
 * what keeps every line's cached state honest.
 *
 * One read for the whole list, `GET /projects/{id}/review-activity`, transcribed from
 * `api_gateway/routes/review_activity.py::ReviewActivityResponse`. Asking each card's line
 * separately would be a hundred requests to find two lines.
 *
 * **What it does not say:** anything about a line with nothing going on — such a line is simply
 * absent, and a card without a mark means "nothing is going on" only when `unavailable_reason`
 * is empty. When the requests could not be read, the runs going are still listed.
 */
export interface LineActivity {
  repo_id: string
  branch: string
  activity: ReviewActivity | null
}

export interface ReviewActivityList {
  lines: LineActivity[]
  /** Non-empty when the requests could not be read: marks then show runs only. */
  unavailable_reason: string
}

/**
 * Asked again every half minute: a mark is a hint on a list, and the open panel follows its own
 * line more closely (`useReviewState`).
 */
const LIST_POLL_MS = 30_000

export function useReviewActivity(projectId: string) {
  const client = useQueryClient()
  return useQuery({
    queryKey: ['review-activity', projectId],
    enabled: !!projectId,
    // `refetchIntervalInBackground` stays false: a mark on a list nobody is looking at can
    // wait, and on return the interval asks again within one step.
    refetchInterval: LIST_POLL_MS,
    queryFn: async () => {
      const { data } = await apiClient.get<ReviewActivityList>(
        `/projects/${projectId}/review-activity`,
      )
      markContradictedLines(
        client,
        projectId,
        client.getQueryData<ReviewActivityList>(['review-activity', projectId]),
        data,
      )
      return data
    },
  })
}

/**
 * Mark stale what a fresh listing contradicts, so no screen shows a line as it was before.
 *
 * **What it does not do.** It compares only what `liveSignature` compares — the run going and a
 * waiting request — so a change that leaves both alone (findings marked "Not an issue", comments
 * published) is refreshed by the action that made it, not here. It touches only lines the page has
 * already read: one nobody opened is read fresh when opened. And it learns of a change no sooner
 * than the listing does — at the next half-minute poll, or at once after this page's own press,
 * which invalidates the listing.
 *
 * **Why.** A line's state carries its stored review with every finding, so it is cached for the
 * app's five minutes; the listing is light and asked every half minute. Nothing tied the two: on
 * keycloak 2026-09-29 a press on !53284 was kept as the person's request, they opened !53282 and
 * came back two seconds later, and the panel drew the state read four seconds BEFORE the press —
 * a plain Review button — until a reload. A run the automatic review started stayed invisible to
 * an open panel the same way, having nothing to poll for.
 *
 * So the listing decides for every cached line: a contradicted one is invalidated — read again at
 * once if on screen, on the next open if not. And a run the previous listing had going that this
 * one does not has ended with nobody following it (the run's own poll invalidates the queue when
 * it does follow): its card's verdict is the queue's to say again.
 */
export function markContradictedLines(
  client: QueryClient,
  projectId: string,
  previous: ReviewActivityList | undefined,
  next: ReviewActivityList,
): void {
  const readable = !next.unavailable_reason
  const now = activityByLine(next)
  for (const [key, state] of client.getQueriesData<ReviewState>({
    queryKey: ['review-state', projectId],
  })) {
    const activity = state?.activity
    // Absent or null: the service did not say what is going on, so nothing can contradict it.
    if (activity === undefined || activity === null) continue
    const [, , repoId, branch] = key as readonly [string, string, string, string]
    if (liveSignature(activity, readable) !== liveSignature(now.get(changeKey(repoId, branch)), readable)) {
      void client.invalidateQueries({ queryKey: key, exact: true })
    }
  }
  if (!previous) return
  const ended = [...activityByLine(previous)].some(
    ([line, before]) => before.run_id !== '' && now.get(line)?.run_id !== before.run_id,
  )
  if (ended) void client.invalidateQueries({ queryKey: ['review-queue', projectId], exact: true })
}

/** The listing keyed the way the list keys its changes — one spelling for both (`changeKey`). */
export function activityByLine(
  list: ReviewActivityList | undefined,
): ReadonlyMap<string, ReviewActivity> {
  const byLine = new Map<string, ReviewActivity>()
  for (const line of list?.lines ?? []) {
    if (line.activity) byLine.set(changeKey(line.repo_id, line.branch), line.activity)
  }
  return byLine
}
