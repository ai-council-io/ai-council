import { useCallback, useRef } from 'react'
import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

// --------------------------------------------------------------------------- #
// useTaskMessages — the persisted chat rows for a task (single source).       #
//                                                                             #
// The persisted rows are the SINGLE SOURCE OF TRUTH (parity with AI Chat):    #
// `useTaskWs` reconciles the store from this query on EVERY change, so an      #
// always-on poll is what keeps every viewer current regardless of which       #
// socket owns the live stream — it drives fan-out (a turn started in another  #
// tab surfaces here) and post-reload recovery (incl. a parked AskUserQuestion #
// recovered from history). The live WS stream + `resume_stream` are pure      #
// smoothness accelerators layered on top, never the source of correctness.    #
//                                                                             #
// This hook used to re-fetch the last 500 rows every second and show whatever #
// came back. Two things were wrong with that, and 2026-08-21 showed both on   #
// one task: the opening messages — the task's actual statement — were simply  #
// not in the window and nothing said so, and 684 rows crossed the wire every  #
// second per open tab to say almost nothing new.                              #
//                                                                             #
// So the cache ACCUMULATES:                                                   #
//   * first load  → the tail, plus how much history sits behind it;           #
//   * every poll  → a DELTA (`since_change_seq`), merged by row `id`;         #
//   * scroll up   → a page BACK (`before_seq`), prepended.                    #
//                                                                             #
// Merging by `id` and not by `seq` is load-bearing: state-service rewrites a  #
// turn's terminal row in place when a later, better-informed producer         #
// supersedes it, and that rewrite can MOVE the row to a new seq. Keyed by     #
// seq, the same row would render twice.                                       #
// --------------------------------------------------------------------------- #


/**
 * One persisted chat row from `GET /api/v1/tasks/{taskId}/messages`.
 * Mirrors `ChatMessageOut` in `services/api-gateway/.../schemas/tasks.py`.
 */
export interface TaskChatMessage {
  id: number
  task_id: string
  user_id: string
  project_id: string
  session_id: string
  prompt_request_id: string
  role: string
  kind: string
  content: string
  payload: Record<string, unknown> | null
  attachments: unknown[] | null
  seq: number
  /** Per-task revision counter — bumped on insert AND on in-place edits. */
  change_seq: number
  turn_seq: number
  created_at: number
}


/** The raw envelope of one read. */
export interface TaskChatMessagesResponse {
  messages: TaskChatMessage[]
  has_more_before: boolean
  oldest_seq: number
  latest_change_seq: number
  total_count: number
}


/**
 * What the cache holds: the rows loaded so far, and where they sit inside the
 * whole transcript. The counters are what let the chat say "showing N of M"
 * and know whether scrolling up has anywhere to go — the two things whose
 * absence made a 500-row window invisible.
 */
export interface TaskChatTranscript {
  messages: TaskChatMessage[]
  /** Older rows than `messages[0]` exist. */
  hasMoreBefore: boolean
  /** `seq` of the oldest row held — the next page-back cursor. */
  oldestSeq: number
  /** Highest revision seen — the next delta cursor. */
  latestChangeSeq: number
  /** Rows the task has in total, however many are loaded here. */
  totalCount: number
}


/** Rows fetched per page when scrolling up. */
export const EARLIER_PAGE_SIZE = 200


/** Stable key used for cache invalidation when the chat is refreshed. */
export const taskMessagesQueryKey = (taskId: string) =>
  ['workspace', 'task', taskId, 'chat-messages'] as const


/** A first (tail) read, as the cache holds it. */
export function fromResponse(resp: TaskChatMessagesResponse): TaskChatTranscript {
  const messages = [...(resp.messages ?? [])].sort((a, b) => a.seq - b.seq)
  return {
    messages,
    hasMoreBefore: Boolean(resp.has_more_before),
    oldestSeq: resp.oldest_seq || messages[0]?.seq || 0,
    latestChangeSeq: resp.latest_change_seq || 0,
    totalCount: resp.total_count || messages.length,
  }
}


/**
 * Fold a delta read into what the cache already holds.
 *
 * Three cases, and the third is the one worth explaining:
 *
 *  * a row we already hold → replaced, wherever it now sits. This is how a
 *    superseded verdict reaches the screen at all; keyed by seq it would be
 *    invisible (the edit happens below any poll cursor) or doubled (the row
 *    moves to the tail and looks new).
 *  * a row newer than our window → appended.
 *  * a row OLDER than our window that we have never loaded → DROPPED. An
 *    ancient turn can have its terminal rewritten at any time, and splicing
 *    that single row in would leave the transcript rendering seq 100 directly
 *    above seq 501 — a hole presented as history. It is not lost: paging back
 *    to that region reads the row as it now stands.
 */
export function mergeDelta(
  current: TaskChatTranscript,
  resp: TaskChatMessagesResponse,
): TaskChatTranscript {
  const incoming = resp.messages ?? []
  const latestChangeSeq = Math.max(
    current.latestChangeSeq,
    resp.latest_change_seq || 0,
  )
  const totalCount = resp.total_count || current.totalCount
  if (incoming.length === 0) {
    return { ...current, latestChangeSeq, totalCount }
  }

  const byId = new Map(current.messages.map((m) => [m.id, m]))
  const floor = current.messages.length > 0 ? current.oldestSeq : 0
  for (const row of incoming) {
    if (!byId.has(row.id) && row.seq < floor) continue
    byId.set(row.id, row)
  }
  const messages = [...byId.values()].sort((a, b) => a.seq - b.seq)
  return {
    ...current,
    messages,
    oldestSeq: messages[0]?.seq ?? current.oldestSeq,
    latestChangeSeq,
    totalCount,
  }
}


/** Splice a page of OLDER rows in front of what is already loaded. */
export function prependPage(
  current: TaskChatTranscript,
  resp: TaskChatMessagesResponse,
): TaskChatTranscript {
  const byId = new Map((resp.messages ?? []).map((m) => [m.id, m]))
  for (const m of current.messages) byId.set(m.id, m)
  const messages = [...byId.values()].sort((a, b) => a.seq - b.seq)
  return {
    messages,
    hasMoreBefore: Boolean(resp.has_more_before),
    oldestSeq: messages[0]?.seq ?? current.oldestSeq,
    latestChangeSeq: Math.max(
      current.latestChangeSeq,
      resp.latest_change_seq || 0,
    ),
    totalCount: resp.total_count || current.totalCount,
  }
}


/**
 * Whether the LATEST turn has no terminal (`turn_complete`/`error`) row — i.e.
 * a turn is in flight (streaming, or parked on a question/permission). Mirrors
 * `deriveTurnFromHistory`'s "latest turn still open?" rule and AI Chat's
 * `isLatestTurnInFlight`: an earlier non-terminal turn followed by a newer one
 * was abandoned, so only the LAST turn's terminal state decides. Drives the
 * poll cadence (fast while in flight so the streamed answer + a parked question
 * surface promptly; slow when idle so another tab's new turn is still picked up).
 */
export function latestTaskTurnInFlight(rows: readonly TaskChatMessage[]): boolean {
  const order: string[] = []
  const terminal = new Set<string>()
  for (const r of rows) {
    const prid = r.prompt_request_id
    if (!prid) continue
    if (!order.includes(prid)) order.push(prid)
    if (r.kind === 'turn_complete' || r.kind === 'error') terminal.add(prid)
  }
  if (order.length === 0) return false
  return !terminal.has(order[order.length - 1])
}


async function fetchWindow(
  taskId: string,
  params: Record<string, number>,
): Promise<TaskChatMessagesResponse> {
  const resp = await apiClient.get<TaskChatMessagesResponse>(
    `/tasks/${encodeURIComponent(taskId)}/messages`,
    { params },
  )
  return resp.data
}


/**
 * Load and keep a task's chat transcript.
 *
 * Returns the standard query plus `loadEarlier`, which pages one screen of
 * older rows into the same cache entry. `hasMoreBefore` says whether there is
 * anywhere to go; `totalCount` says how much exists, so the chat can show the
 * size of what it is a window onto instead of ending abruptly.
 */
export function useTaskMessages(taskId: string | undefined) {
  const queryClient = useQueryClient()
  const loadingEarlier = useRef(false)

  const query = useQuery<TaskChatTranscript>({
    queryKey: taskId ? taskMessagesQueryKey(taskId) : ['workspace', 'task', '', 'chat-messages'],
    queryFn: async () => {
      if (!taskId) throw new Error('taskId is required')
      const key = taskMessagesQueryKey(taskId)
      const cached = queryClient.getQueryData<TaskChatTranscript>(key)
      // Nothing held yet (first mount, or a cache the client evicted): read the
      // tail. Everything after that is a delta — the transcript only ever grows
      // in this cache, so re-reading it whole would be paying for what we have.
      if (!cached || cached.messages.length === 0) {
        return fromResponse(await fetchWindow(taskId, {}))
      }
      return mergeDelta(
        cached,
        await fetchWindow(taskId, { since_change_seq: cached.latestChangeSeq }),
      )
    },
    enabled: Boolean(taskId),
    staleTime: 5_000,
    refetchOnMount: 'always',
    // A tab you are LOOKING at must show current state. This was false, and a
    // background tab's interval is throttled by the browser to roughly once a
    // minute — so two windows on the same task drifted apart and stayed apart
    // until something else happened (2026-08-18, task 836b87d2: one showed the
    // sign-in resolved, the other did not).
    refetchOnWindowFocus: true,
    // ALWAYS poll while the task is open — the persisted rows are the single
    // source of truth. Fast (1s) while a turn is in flight so the streamed
    // answer + a parked question surface; slow (4s) when idle so a turn started
    // in ANOTHER tab is still picked up (fan-out). `useTaskWs` reconciles the
    // store from each result, so this — not `resume_stream` — is what guarantees
    // every viewer stays current.
    refetchInterval: (q) =>
      latestTaskTurnInFlight(q.state.data?.messages ?? []) ? 1_000 : 4_000,
    // The person is watching an agent answer, so a hidden tab must keep
    // reading — this is what covers the time spent away, where a parked
    // question would otherwise sit unseen. Note what the `refetchOnWindowFocus`
    // above does NOT do: it is the library default, and it fires only on STALE
    // data, which `defaultQueryOptions`' five-minute `staleTime` prevents. So
    // the return is covered by this flag, not by that line.
    refetchIntervalInBackground: true,
  })

  const loadEarlier = useCallback(async () => {
    if (!taskId || loadingEarlier.current) return
    const key = taskMessagesQueryKey(taskId)
    const cached = queryClient.getQueryData<TaskChatTranscript>(key)
    if (!cached?.hasMoreBefore) return
    loadingEarlier.current = true
    try {
      const resp = await fetchWindow(taskId, {
        before_seq: cached.oldestSeq,
        limit: EARLIER_PAGE_SIZE,
      })
      // Re-read: a poll may have landed while this request was in flight, and
      // writing the pre-request snapshot back would drop whatever it added.
      const latest =
        queryClient.getQueryData<TaskChatTranscript>(key) ?? cached
      queryClient.setQueryData(key, prependPage(latest, resp))
    } finally {
      loadingEarlier.current = false
    }
  }, [queryClient, taskId])

  return {
    ...query,
    loadEarlier,
    hasMoreBefore: query.data?.hasMoreBefore ?? false,
    totalCount: query.data?.totalCount ?? 0,
  }
}


/** Reset a task's transcript cache so the next read starts from the tail. */
export function resetTaskMessages(client: QueryClient, taskId: string): void {
  client.removeQueries({ queryKey: taskMessagesQueryKey(taskId) })
}
