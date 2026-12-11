/**
 * Workspace chat WebSocket TRANSPORT (P6.5, T6.10.g; rewritten 2026-06-16).
 *
 * This hook is now a THIN transport: it owns the socket (connect / reconnect
 * with backoff / token refresh / resume-on-reconnect / diff-push bridge),
 * decodes each frame via the canonical `normalizeWireEvent`, and feeds the
 * single per-task `chat-store`. ALL timeline state (events, dedup, hydration
 * merge, turn lifecycle, resolutions, optimistic messages) lives in the store —
 * NOT in this hook. Switching tasks selects a store slice; it does not clear and
 * rebuild, so messages no longer vanish on switch and there are no merge/replace
 * races. The hook's public surface (`UseTaskWsResult`) is unchanged so callers
 * (TaskDetailPage / ChatModePane) need no change; `events` / resolutions /
 * `isStreaming` are now derived from the store.
 *
 * Wire shape (server → client envelopes) — unchanged; see
 * `services/api-gateway/src/api_gateway/routes/task_ws.py`.
 */

import { useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { SendResult } from '@/lib/send-result'

import type { MentorMessageEvent } from '../types/chat-events'
import type {
  PermissionResolutions,
  QuestionResolutions,
} from '../components/ChatStream'
import {
  taskMessagesQueryKey,
  useTaskMessages,
} from './use-task-messages'
import { normalizeWireEvent } from '../lib/normalize-event'
import { taskTokenSummaryQueryKey } from './use-task-token-summary'
import {
  useChatStore,
  type QuestionResolution,
  type StoredEvent,
  type TurnPhase,
} from '../stores/chat-store'
import { getValidAccessToken, peekFreshAccessToken } from '@/lib/auth-refresh'
import { toast } from 'sonner'

import { apiClient } from '@/lib/api-client'
import { extractApiError } from '@/lib/api-errors'
import { logoutAndClearState } from '@/lib/logout'
import type { ChatEvent } from '../types/chat-events'


// --------------------------------------------------------------------------- #
// Server message wire types — mirror task_ws.py's emitted envelopes.          #
// --------------------------------------------------------------------------- #

interface ServerAuthOk { type: 'auth_ok' }
interface ServerAuthError { type: 'error_auth'; message: string }
interface ServerPromptRequestId { type: 'prompt_request_id'; prompt_request_id: string }
interface ServerSessionStarted {
  type: 'session_started'; prompt_request_id: string; session_id: string; model: string
}
interface ServerTextDelta { type: 'text_delta'; prompt_request_id: string; text: string }
interface ServerThinkingDelta { type: 'thinking_delta'; prompt_request_id: string; text: string }
interface ServerToolStart {
  type: 'tool_start'; prompt_request_id: string; tool_use_id: string
  tool: string; input: Record<string, unknown>
}
interface ServerToolResult {
  type: 'tool_result'; prompt_request_id: string; tool_use_id: string
  content: string; is_error: boolean
}
interface ServerPermissionRequest {
  type: 'permission_request'; prompt_request_id: string; request_id: string
  prompt: string; destructive: boolean
}
interface ServerQuestionRaised {
  type: 'question_raised'; prompt_request_id: string; question_id: string; question: string
}
interface ServerQuestionOutcome {
  type: 'question_outcome'; prompt_request_id?: string; question_id: string
  status: QuestionResolution['status']; message: string
}
interface ServerMentorMessage {
  type: 'mentor_message'; prompt_request_id: string
  variant: MentorMessageEvent['variant']; content: string
}
/** The gateway refused the turn: a token limit of the task is reached (`api_gateway.task_submit`). */
interface ServerBudgetExceeded {
  type: 'budget_exceeded'; message: string
  reached: { kind: string; cap: number; spent: number }[]
  turns_without_tokens: number
}
interface ServerWarning {
  type: 'warning'; prompt_request_id?: string; message: string; code: string
}
interface ServerRateLimitStatus {
  type: 'rate_limit_status'; status: string; rate_limit_type: string
  resets_at: number; is_using_overage: boolean; overage_disabled_reason: string
}
/** `tokens` is the persisted row's own shape (`ai_council_shared.prompt_events.tokens_payload`),
 *  narrowed by `normalizeWireEvent`. */
interface ServerTurnComplete {
  type: 'turn_complete'; prompt_request_id: string; session_id: string
  duration_ms: number; tokens?: unknown
}
interface ServerError {
  type: 'error'; prompt_request_id?: string; message: string; code: string; tokens?: unknown
}
interface ServerTaskDiffChanged {
  type: 'task_diff_changed'; head_sha: string; working_tree_hash: string
  etag: string; at_unix_nanos: number
}

type ServerMessage =
  | ServerAuthOk | ServerAuthError | ServerPromptRequestId | ServerSessionStarted
  | ServerTextDelta | ServerThinkingDelta | ServerToolStart | ServerToolResult
  | ServerPermissionRequest | ServerQuestionRaised | ServerQuestionOutcome
  | ServerMentorMessage
  | ServerWarning | ServerBudgetExceeded | ServerRateLimitStatus
  | ServerTurnComplete | ServerError | ServerTaskDiffChanged


const RECONNECT_DELAYS = [1000, 2000, 4000, 8000, 16000, 30000]

// How long a submitted prompt may go unconfirmed before the send is declared
// failed and the text handed back to the composer. The ack (`prompt_request_id`)
// is emitted the moment the orchestrator signal returns, so anything past a few
// seconds means the frame is sitting in a half-open socket's buffer — the
// failure mode `readyState` cannot see (a socket whose peer is gone still reads
// OPEN until the browser notices, and `send()` into it never throws).
const ACK_TIMEOUT_MS = 10_000


// --------------------------------------------------------------------------- #
// Hook                                                                         #
// --------------------------------------------------------------------------- #

export interface RateLimitStatus {
  status: string
  rateLimitType: string
  resetsAt: number
  isUsingOverage: boolean
  overageDisabledReason: string
}


export interface UseTaskWsResult {
  events: ChatEvent[]
  isStreaming: boolean
  /** Explicit turn lifecycle — the working indicator keys off `'running'`. */
  turnPhase: TurnPhase
  /** Whether the ACTIVE turn's runner really started. `running` + `false` is a
   *  message that is accepted and queued, not an agent at work — the pair the
   *  indicator needs to stop claiming the second for the first. */
  turnStarted: boolean
  isConnected: boolean
  error: string | null
  fatalError: { message: string; code: string } | null
  warnings: Array<{ message: string; code: string }>
  rateLimit: RateLimitStatus | null
  permissionResolutions: PermissionResolutions
  questionResolutions: QuestionResolutions
  sendMessage: (content: string, attachments?: string[]) => Promise<SendResult>
  cancel: () => void
  answerPermission: (requestId: string, decision: 'allow' | 'deny') => void
  answerQuestion: (questionId: string, answer: string) => void
  retry: () => void
  /** Load one page of OLDER transcript rows into the same cache entry. */
  loadEarlier: () => void
  /** Whether the transcript continues above what is loaded. */
  hasMoreBefore: boolean
  /** Rows the task has in total, however many are loaded. */
  totalCount: number
}


const EMPTY_EVENTS: StoredEvent[] = []
const EMPTY_RES = { permission: {}, question: {} }
const IDLE_TURN = { phase: 'idle' as TurnPhase, activePrid: null }
const EMPTY_STARTED: ReadonlySet<string> = new Set()


export function useTaskWs(taskId: string | undefined): UseTaskWsResult {
  const queryClient = useQueryClient()

  // ---- store-derived timeline state (single source of truth) ----
  const storedEvents = useChatStore((s) =>
    (taskId ? s.byTask[taskId]?.events : undefined) ?? EMPTY_EVENTS,
  )
  const turn = useChatStore((s) =>
    (taskId ? s.byTask[taskId]?.turn : undefined) ?? IDLE_TURN,
  )
  const resolutions = useChatStore((s) =>
    (taskId ? s.byTask[taskId]?.resolutions : undefined) ?? EMPTY_RES,
  )
  const startedTurns = useChatStore((s) =>
    (taskId ? s.byTask[taskId]?.startedTurns : undefined) ?? EMPTY_STARTED,
  )
  const events = useMemo(() => storedEvents.map((se) => se.ev), [storedEvents])
  const isStreaming = turn.phase === 'running' || turn.phase === 'awaiting'
  // Dispatched is not running. A turn with no active id at all is a message
  // queued behind another one; a turn with an id whose runner has not started
  // is waiting to begin. Neither is the agent working, and the indicator must
  // not say it is (2026-08-18: thirty minutes of "WORKING" over nothing).
  const turnStarted = turn.activePrid !== null && startedTurns.has(turn.activePrid)

  // ---- transport-local connection state (reset on task switch) ----
  const [isConnected, setIsConnected] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [fatalError, setFatalError] = useState<{ message: string; code: string } | null>(null)
  const [warnings, setWarnings] = useState<Array<{ message: string; code: string }>>([])
  const [rateLimit, setRateLimit] = useState<RateLimitStatus | null>(null)
  const [retryNonce, setRetryNonce] = useState(0)

  const messagesQuery = useTaskMessages(taskId)

  const wsRef = useRef<WebSocket | null>(null)
  const reconnectAttemptRef = useRef(0)
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const suppressReconnectRef = useRef(false)
  // Identity of the current connect-effect run. TaskDetailPage is NOT keyed by
  // task id, so switching tabs re-runs this effect on the SAME refs — the old
  // socket and the new one share `wsRef`. Every socket callback compares its
  // birth epoch (and its own identity) before touching transport state; without
  // that, a dying socket's `close` nulled the handle its successor had already
  // installed, orphaning a live socket and silently failing every send.
  const epochRef = useRef(0)
  // FIFO of optimistic client keys awaiting their server prompt_request_id ack.
  // WebSocket sends only: the REST fallback learns the prid from its own 202,
  // so it aliases directly and must not take a slot in this queue.
  const unackedRef = useRef<string[]>([])
  // clientKey → the submit awaiting its ack, so `sendMessage` can resolve on
  // the server's word rather than on `send()` returning.
  const pendingAcksRef = useRef<
    Map<string, { settle: (r: SendResult) => void; timer: ReturnType<typeof setTimeout> }>
  >(new Map())
  // resume_stream target + dedup (set after hydration; sent on auth_ok).
  const pendingResumePridRef = useRef<string | null>(null)
  const resumeSentPridRef = useRef<string | null>(null)
  const handleMessageRef = useRef<(msg: ServerMessage) => void>(() => {})

  const sendResumeStream = useCallback(() => {
    const ws = wsRef.current
    const prid = pendingResumePridRef.current
    if (ws === null || ws.readyState !== WebSocket.OPEN) return
    if (!prid || resumeSentPridRef.current === prid) return
    resumeSentPridRef.current = prid
    // The gateway does NOT replay the turn here — resume_stream only re-attaches
    // the live subscriber (the prompt-event queue is pub/sub with no replay).
    // The persisted part of the turn comes from the always-on history poll; the
    // store merges the two per turn (reconcileHistory), so nothing is armed.
    ws.send(JSON.stringify({ type: 'resume_stream', prompt_request_id: prid }))
  }, [])

  /** Resolve (or reject) the submit waiting on `clientKey`, if any. */
  const settleAck = useCallback((clientKey: string, result: SendResult) => {
    const pending = pendingAcksRef.current.get(clientKey)
    if (!pending) return
    clearTimeout(pending.timer)
    pendingAcksRef.current.delete(clientKey)
    pending.settle(result)
  }, [])

  const handleMessage = (msg: ServerMessage) => {
    if (!taskId) return
    const store = useChatStore.getState()

    switch (msg.type) {
      case 'auth_ok':
        setIsConnected(true)
        setError(null)
        reconnectAttemptRef.current = 0
        sendResumeStream()
        return

      case 'error_auth':
        suppressReconnectRef.current = true
        setFatalError({ message: msg.message, code: 'auth_failed' })
        setIsConnected(false)
        return

      case 'prompt_request_id': {
        // Submit ack: alias the oldest un-acked optimistic message → its prid.
        const clientKey = unackedRef.current.shift()
        if (clientKey) {
          store.ack(taskId, clientKey, msg.prompt_request_id)
          // The server has the message — only now is the composer free to
          // forget it.
          settleAck(clientKey, { ok: true })
        }
        // Bootstrap the active turn only when nothing is running yet (the normal
        // immediate turn) so cancel/answer work before the first stream event. A
        // queued turn's ack must NOT clobber the running turn (events drive that).
        if (store.byTask[taskId]?.turn.activePrid == null) {
          store.setActivePrid(taskId, msg.prompt_request_id)
        }
        return
      }

      case 'turn_complete':
        store.turnComplete(taskId)
        // Mentor / steer rows are persisted but not streamed on this socket;
        // re-hydrate so they surface (the store merges per-turn, no flicker).
        void queryClient.invalidateQueries({ queryKey: taskMessagesQueryKey(taskId) })
        // The turn's tokens are in the task's totals now — the readout the limits are judged by.
        void queryClient.invalidateQueries({ queryKey: taskTokenSummaryQueryKey(taskId) })
        return

      case 'error':
        // A control frame that never reached the runner is not the TURN
        // failing. `answer_error` / `cancel_error` mean the answer, decision or
        // cancel bounced — the worker may well still be running. Terminalizing
        // the turn here would blank a live stream and unlock the composer
        // under a worker that is still writing, so these surface as a toast
        // and leave the turn alone.
        if (msg.code === 'answer_error' || msg.code === 'cancel_error') {
          toast.error(msg.message)
          return
        }
        store.errored(taskId)
        setError(msg.message)
        // The failed turn's error is persisted as a chat row (e.g. a worker
        // ``API Error: 401``) but, like mentor/steer rows, is NOT replayed on
        // this socket — without re-hydrating, it only surfaced after a manual
        // page reload. Mirror ``turn_complete`` so the persisted error row
        // appears live instead of needing a refresh.
        void queryClient.invalidateQueries({ queryKey: taskMessagesQueryKey(taskId) })
        // A failed turn spent what it spent; the task's totals carry it.
        void queryClient.invalidateQueries({ queryKey: taskTokenSummaryQueryKey(taskId) })
        return

      case 'warning':
        // Also kept in `warnings` for anything that wants the raw list; the
        // one that MATTERS is the chat row, which falls through to
        // `normalizeWireEvent` below. This used to be the whole handling, and
        // nothing read the array — so every warning the runner ever sent was
        // invisible to the person it was written for.
        setWarnings((prev) => [...prev, { message: msg.message, code: msg.code }])
        break

      case 'question_outcome':
        // The runner's verdict on an answered card. Until this existed the card
        // resolved on the POST landing, which says the answer arrived, not that
        // it worked.
        store.questionOutcome(
          taskId, msg.question_id, msg.status, msg.message,
        )
        return

      case 'budget_exceeded':
        // The gateway's own sentence names each limit reached and the turns it could not count.
        setWarnings((prev) => [...prev, { code: 'budget_exceeded', message: msg.message }])
        void queryClient.invalidateQueries({ queryKey: taskTokenSummaryQueryKey(taskId) })
        return

      case 'rate_limit_status':
        setRateLimit({
          status: msg.status,
          rateLimitType: msg.rate_limit_type,
          resetsAt: msg.resets_at,
          isUsingOverage: msg.is_using_overage,
          overageDisabledReason: msg.overage_disabled_reason,
        })
        return

      case 'session_started':
        // The runner really began. Not a chat row — the fact the indicator
        // reads to stop calling a queued message "working".
        store.turnStarted(taskId, msg.prompt_request_id ?? '')
        return

      case 'task_diff_changed':
        queryClient.invalidateQueries({
          predicate: (query) => {
            const key = query.queryKey
            return (
              Array.isArray(key) && key[0] === 'workspace' && key[1] === 'task'
              && key[2] === taskId && (key[3] === 'diff' || key[3] === 'diff-enrichment')
            )
          },
        })
        return
    }

    // Stream timeline events (text/thinking/tool/permission/question/mentor) →
    // normalize to the canonical ChatEvent + feed the store (dedup + phase).
    const ev = normalizeWireEvent(msg)
    if (ev) store.live(taskId, ev, (msg as { prompt_request_id?: string }).prompt_request_id ?? '')
  }

  // Sync handler closure into a ref so the socket survives state changes.
  useEffect(() => {
    handleMessageRef.current = handleMessage
  })

  // -------------------------------------------------------------------- //
  // Connect WebSocket                                                     //
  // -------------------------------------------------------------------- //
  useEffect(() => {
    if (!taskId) return
    // Claim this run. Everything this run spawns checks the epoch before it
    // touches shared transport state; the cleanup below invalidates it.
    const myEpoch = epochRef.current + 1
    epochRef.current = myEpoch
    const isCurrentRun = () => epochRef.current === myEpoch
    suppressReconnectRef.current = false
    useChatStore.getState().ensure(taskId)
    // Reset TRANSPORT state for the new socket (the store slice is NOT cleared —
    // that's what keeps a switched-away task's messages intact).
    unackedRef.current = []
    pendingResumePridRef.current = null
    resumeSentPridRef.current = null
    // A task that hit failures used to hand the NEXT task its accumulated
    // backoff — up to 30 s of dead air on a socket that had never failed.
    reconnectAttemptRef.current = 0
    /* eslint-disable react-hooks/set-state-in-effect */
    setIsConnected(false)
    setError(null)
    setFatalError(null)
    setWarnings([])
    setRateLimit(null)
    /* eslint-enable react-hooks/set-state-in-effect */

    // Captured for the cleanup: the Map is created once and never replaced, so
    // holding the reference is equivalent to reading the ref later — and it is
    // what the exhaustive-deps rule asks for.
    const pendingAcks = pendingAcksRef.current

    async function connect() {
      if (!isCurrentRun()) return
      // Fresh-path opens synchronously; only a stale/missing token awaits a refresh.
      const token = peekFreshAccessToken() ?? (await getValidAccessToken())
      // The refresh can outlive this run: without this check a socket for the
      // task the user already left would be created AND installed in `wsRef`,
      // so the next send — closed over the NEW task id — would travel down the
      // OLD task's socket and be delivered against the wrong task.
      if (!isCurrentRun()) return
      if (!token) { void logoutAndClearState(); return }
      const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
      const url = `${protocol}//${location.host}/api/v1/ws/tasks/${taskId}?token=${encodeURIComponent(token)}`
      const ws = new WebSocket(url)
      wsRef.current = ws

      ws.onmessage = (event) => {
        if (!isCurrentRun() || wsRef.current !== ws) return
        try {
          const parsed: ServerMessage = JSON.parse(event.data)
          handleMessageRef.current(parsed)
        } catch { /* ignore malformed JSON */ }
      }
      ws.onclose = () => {
        // Only the socket that is still THIS run's current socket may report a
        // disconnect. A socket the cleanup closed on a task switch fires its
        // close a beat later, after the successor is already installed — and
        // the unconditional `wsRef.current = null` that used to live here
        // orphaned that live successor: sends found no socket and died in
        // silence while the status pill still read "connected", and the next
        // cleanup found nothing to close, leaking the socket on the gateway.
        if (!isCurrentRun() || wsRef.current !== ws) return
        setIsConnected(false)
        wsRef.current = null
        if (suppressReconnectRef.current) return
        const idx = Math.min(reconnectAttemptRef.current, RECONNECT_DELAYS.length - 1)
        const delay = RECONNECT_DELAYS[idx]
        reconnectAttemptRef.current += 1
        if (reconnectTimerRef.current !== undefined) clearTimeout(reconnectTimerRef.current)
        reconnectTimerRef.current = setTimeout(() => {
          if (isCurrentRun()) connect()
        }, delay)
      }
      ws.onerror = () => { /* close handler drives reconnect */ }
    }
    connect()

    return () => {
      // Invalidate the run FIRST: from here on every callback it spawned is a
      // no-op, including the close event the `close()` below is about to fire.
      epochRef.current += 1
      if (reconnectTimerRef.current !== undefined) {
        clearTimeout(reconnectTimerRef.current)
        reconnectTimerRef.current = undefined
      }
      const ws = wsRef.current
      if (ws !== null) {
        // Detach before closing — belt to the epoch's braces, and the same
        // thing the AI Chat socket does (use-claude-ws.ts).
        ws.onclose = null
        ws.onmessage = null
        ws.onerror = null
        ws.close()
        wsRef.current = null
      }
      // Nothing will ever confirm a submit that was in flight on this socket.
      // Say so, so the composer hands the text back instead of holding it in a
      // "sending" state that never ends.
      for (const [, pending] of pendingAcks) {
        clearTimeout(pending.timer)
        pending.settle({
          ok: false,
          reason: 'The connection was reset before the message was confirmed.',
        })
      }
      pendingAcks.clear()
    }
  }, [taskId, retryNonce])

  // -------------------------------------------------------------------- //
  // Hydrate from persisted history → store (merge per-turn, idempotent)   //
  // -------------------------------------------------------------------- //
  useEffect(() => {
    if (!taskId) return
    const data = messagesQuery.data
    if (!data) return
    useChatStore.getState().hydrate(taskId, data.messages)
    // The store derived the in-flight/parked turn from history — use it as the
    // resume_stream target so the turn's continuation streams live after a
    // reload (sent now if the socket is already open, else on auth_ok). Re-read
    // getState() AFTER hydrate — the pre-hydrate snapshot's slice is stale.
    const activePrid = useChatStore.getState().byTask[taskId]?.turn.activePrid ?? null
    pendingResumePridRef.current = activePrid
    sendResumeStream()
  }, [taskId, messagesQuery.data, sendResumeStream])

  // -------------------------------------------------------------------- //
  // Public API                                                            //
  // -------------------------------------------------------------------- //
  // The durable road. `POST /tasks/{id}/messages` funnels into the very same
  // `submit_user_prompt` the socket frame does, so the turn, the minted
  // prompt_request_id and the persisted question row are identical — the only
  // thing it lacks is the live event subscriber, which `resume_stream` attaches
  // as soon as a socket is up again. Until then the always-on history poll
  // renders the turn, which is what makes this a real fallback and not a
  // second, weaker copy of the streaming path.
  const submitOverRest = useCallback(async (
    tid: string,
    clientKey: string,
    trimmed: string,
    clean: string[],
    fail: (reason: string) => SendResult,
  ): Promise<SendResult> => {
    try {
      const resp = await apiClient.post<{ prompt_request_id: string }>(
        `/tasks/${tid}/messages`,
        { content: trimmed, attachments: clean },
      )
      const prid = resp.data.prompt_request_id
      const store = useChatStore.getState()
      // The prid is known exactly here, so alias directly instead of taking a
      // slot in the WebSocket ack FIFO (which would then mis-bind the next
      // socket ack to this message).
      store.ack(tid, clientKey, prid)
      if (store.byTask[tid]?.turn.activePrid == null) store.setActivePrid(tid, prid)
      pendingResumePridRef.current = prid
      resumeSentPridRef.current = null
      sendResumeStream()
      setError(null)
      void queryClient.invalidateQueries({ queryKey: taskMessagesQueryKey(tid) })
      return { ok: true }
    } catch (err: unknown) {
      return fail(extractApiError(err, 'Could not send the message. Try again.'))
    }
  }, [queryClient, sendResumeStream])

  // Submit a prompt. Resolves only once the SERVER has taken it — see
  // `SendResult`. Two transports, one choke point on the far side
  // (`submit_user_prompt`), so the fallback is a change of road, not of
  // destination: the WebSocket when it is genuinely open, otherwise
  // `POST /tasks/{id}/messages`, which mints the same prompt_request_id and
  // writes the same history row. The socket is an accelerator for streaming,
  // never the condition for the message existing.
  const sendMessage = useCallback(async (
    content: string, attachments?: string[],
  ): Promise<SendResult> => {
    const trimmed = content.trim()
    const clean = attachments ?? []
    if (!taskId) return { ok: false, reason: 'No task is open.' }
    if (!trimmed) {
      // The gateway and the REST body both require non-empty text, so an
      // attachment-only submit can only be refused — say so instead of
      // dropping it, which is how attachments used to vanish silently.
      return {
        ok: false,
        reason: clean.length
          ? 'Add a message to send with the attachment.'
          : 'Nothing to send.',
      }
    }

    const store = useChatStore.getState()
    const queued = store.byTask[taskId]?.turn.activePrid != null
    const clientKey = `optimistic:${Date.now()}:${Math.random().toString(36).slice(2)}`
    // Echo first — the user sees their message immediately on either road.
    store.optimistic(taskId, clientKey, trimmed, clean, queued)

    const fail = (reason: string): SendResult => {
      useChatStore.getState().dropOptimistic(taskId, clientKey)
      unackedRef.current = unackedRef.current.filter((k) => k !== clientKey)
      setError(reason)
      toast.error(reason)
      // Let the transcript answer the "did it land after all?" question that a
      // lost ack raises — the poll is the single source of truth for that.
      void queryClient.invalidateQueries({ queryKey: taskMessagesQueryKey(taskId) })
      return { ok: false, reason }
    }

    const ws = wsRef.current
    if (ws !== null && ws.readyState === WebSocket.OPEN) {
      let acked: Promise<SendResult>
      try {
        acked = new Promise<SendResult>((resolve) => {
          pendingAcksRef.current.set(clientKey, {
            settle: resolve,
            timer: setTimeout(() => {
              pendingAcksRef.current.delete(clientKey)
              resolve({
                ok: false,
                reason: 'The server never confirmed the message — it is back in '
                  + 'the box. Check the transcript above before resending.',
              })
            }, ACK_TIMEOUT_MS),
          })
        })
        unackedRef.current.push(clientKey)
        ws.send(JSON.stringify({
          type: 'user_message', content: trimmed, attachments: clean,
        }))
      } catch {
        // A socket that turned unusable between the readyState read and the
        // write — fall through to REST rather than losing the message.
        settleAck(clientKey, { ok: false, reason: 'socket write failed' })
        unackedRef.current = unackedRef.current.filter((k) => k !== clientKey)
        return submitOverRest(taskId, clientKey, trimmed, clean, fail)
      }
      const result = await acked
      if (!result.ok) return fail(result.reason)
      setError(null)
      return result
    }

    return submitOverRest(taskId, clientKey, trimmed, clean, fail)
  }, [taskId, queryClient, settleAck, submitOverRest])

  const cancel = useCallback(() => {
    const ws = wsRef.current
    const prid = taskId ? useChatStore.getState().byTask[taskId]?.turn.activePrid : null
    if (ws === null || ws.readyState !== WebSocket.OPEN || !prid) return
    ws.send(JSON.stringify({ type: 'cancel', prompt_request_id: prid }))
  }, [taskId])

  const answerPermission = useCallback((requestId: string, decision: 'allow' | 'deny') => {
    const ws = wsRef.current
    if (ws === null || ws.readyState !== WebSocket.OPEN || !taskId) return
    const store = useChatStore.getState()
    const prid = store.byTask[taskId]?.turn.activePrid
    if (!prid) return
    store.resolve(taskId, 'permission', requestId, decision)
    ws.send(JSON.stringify({
      type: 'answer_permission', prompt_request_id: prid, request_id: requestId, decision,
    }))
  }, [taskId])

  // Answering goes over REST, not this socket.
  //
  // A question card appears exactly when the agent is BLOCKED and needs a human,
  // so the answer must not also depend on the session being intact. The old
  // path required an open socket AND an in-memory `activePrid`, and returned
  // silently when either was missing — which is precisely the state a
  // sign-in card lives in, since it outlives the turn that raised it. The
  // button looked alive and did nothing (2026-07-29).
  //
  // The server resolves the owning turn from the persisted question row, so the
  // caller sends only the question id. Failures surface instead of vanishing.
  const answerQuestion = useCallback((questionId: string, answer: string) => {
    if (!taskId) return
    apiClient
      .post<{ delivered: boolean; resumed?: boolean; prompt_request_id?: string }>(
        `/tasks/${taskId}/answer-question`,
        { question_id: questionId, answer },
      )
      // Mark the card answered only once it actually landed. Resolving
      // optimistically would reintroduce the original sin in a new costume: a
      // card that claims the answer went through when it did not.
      //
      // Landing is still only HALF the truth: it says the answer reached the
      // server, not that it did what the person wanted. The card therefore
      // shows `submitted` and waits for the runner's `question_outcome`
      // verdict. A sign-in card used to jump straight to a green tick here,
      // over a code that had already been refused (2026-08-18, task 0b5ef2ec).
      .then(({ data }) => {
        useChatStore.getState().resolve(taskId, 'question', questionId, answer)
        // `resumed` means nothing was waiting for the answer any more and the
        // server turned it into a fresh turn rather than dropping it. Saying so
        // matters: otherwise a new turn appears out of nowhere, and the person
        // has no way to tell it apart from the answer having simply worked.
        if (data?.resumed) {
          toast.success(
            'That turn had already ended — your answer was sent as a new message.',
          )
          void queryClient.invalidateQueries({
            queryKey: taskMessagesQueryKey(taskId),
          })
        }
      })
      .catch((err: unknown) => {
        // A toast, not the hook's `error` state: that state is not rendered on
        // this screen, and an unseen error is the same silence we are fixing.
        const detail =
          (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
        toast.error(detail || 'Could not deliver the answer. Try again.')
      })
  }, [taskId, queryClient])

  const retry = useCallback(() => {
    setFatalError(null)
    setError(null)
    suppressReconnectRef.current = false
    reconnectAttemptRef.current = 0
    setRetryNonce((n) => n + 1)
  }, [])

  const { loadEarlier, hasMoreBefore, totalCount } = messagesQuery

  return useMemo(() => ({
    events,
    isStreaming,
    turnPhase: turn.phase,
    turnStarted,
    isConnected,
    error,
    fatalError,
    warnings,
    rateLimit,
    permissionResolutions: resolutions.permission as PermissionResolutions,
    questionResolutions: resolutions.question as QuestionResolutions,
    sendMessage,
    cancel,
    answerPermission,
    answerQuestion,
    retry,
    // Transcript paging. The chat opens on the tail; everything older is
    // reached by scrolling up, and these three say whether there IS anything
    // older, how much, and how to get it.
    loadEarlier,
    hasMoreBefore,
    totalCount,
  }), [
    events, isStreaming, turn.phase, turnStarted, isConnected, error, fatalError, warnings,
    rateLimit, resolutions, sendMessage, cancel, answerPermission, answerQuestion, retry,
    loadEarlier, hasMoreBefore, totalCount,
  ])
}
