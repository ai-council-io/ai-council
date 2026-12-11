/**
 * WebSocket hook for the Claude Code bridge (migration 025).
 *
 * The connection is per-project (auth carries `project_id`); each turn carries
 * a `conversation_id`. Conversation context is owned by the backend (the bridge
 * replays the stored transcript), so this hook no longer tracks any Claude
 * `--resume` session id — it just streams a turn and appends the finalized
 * assistant message to the conversation-keyed chat store. History itself is
 * hydrated separately via `useConversationMessages`.
 *
 * Ref-based callback pattern avoids stale closures and needless reconnects
 * during streaming.
 *
 * What each frame does — a message sent into a running turn among them — is
 * `turn-frames.ts`'s; this hook owns the socket, the send and the stop.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import type { SendResult } from '@/lib/send-result'
// Token refresh + expiry check shared with every other auth-touching surface
// via lib/auth-refresh — see ADR-028 for the single-flight design.
import { getValidAccessToken, peekFreshAccessToken } from '@/lib/auth-refresh'
import { logoutAndClearState } from '@/lib/logout'
import { useChatStore } from '../store/chat-store'
import { useLiveSegment } from '../lib/live-segment'
import { conversationMessagesQueryKey } from './use-conversation-messages'
import {
  handleFrame,
  userMessageFrame,
  type FrameHandle,
  type PendingChatQuestion,
  type PendingSend,
  type PendingUserMessage,
  type RateLimitStatus,
  type ServerMessage,
} from './turn-frames'
import type { Attachment, ChatMessage } from '../types'

export type { CancelAckMsg, PendingChatQuestion, RateLimitStatus } from './turn-frames'

const RECONNECT_DELAYS = [1000, 2000, 4000, 8000, 16000, 30000]

/**
 * How long a message waits for the bridge's word before the composer gets it
 * back. Covers a reconnect with backoff and the bridge's per-turn permission
 * check; past it the message is reported NOT sent — and a queued one is dropped
 * from the queue, so it cannot also go out later behind the person's retry.
 */
export const SEND_ACK_TIMEOUT_MS = 30_000

export function useClaudeWebSocket(
  projectId: string | undefined,
  conversationId: string | undefined,
) {
  const queryClient = useQueryClient()
  const [isConnected, setIsConnected] = useState(false)
  const [isStreaming, setIsStreaming] = useState(false)
  // Which conversation the in-flight stream belongs to, so the UI only shows
  // the "waiting" spinner in that conversation — not in whatever conversation
  // the user switches to mid-stream.
  const [streamingConversationId, setStreamingConversationId] = useState<string | null>(null)
  // The piece of answer streaming now: text, activity said before tool calls (the
  // bridge persists it `interim`), and the tool calls.
  const { segment, fold: foldSegment, clear: clearSegment, take: takeSegment } = useLiveSegment()
  // The AskUserQuestion the assistant is currently waiting on (null = none). The
  // chat surfaces it inline in the streaming bubble; answering it sends an
  // `answer_question` frame that unblocks the parked turn server-side.
  const [pendingQuestion, setPendingQuestion] = useState<PendingChatQuestion | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [fatalError, setFatalError] = useState<{ message: string; code: string } | null>(null)
  const [warnings, setWarnings] = useState<Array<{ message: string; code: string }>>([])
  const [rateLimit, setRateLimit] = useState<RateLimitStatus | null>(null)
  // True from the moment this socket receives the turn's terminal frame
  // (turn_complete) until the poll confirms the persisted terminal row. The
  // answer is NOT written to the store on completion (single source of truth =
  // the persisted transcript); keeping ``isStreaming`` set through this window
  // holds the live bubble on screen so the sender sees a seamless settle instead
  // of a flash of the slightly-behind polled partial. ChatPage finalizes (drops
  // the local stream) once the terminal row lands — see finalizeLocalStream.
  const [streamCompletedLocally, setStreamCompletedLocally] = useState(false)
  // Has the runner for the in-flight turn actually STARTED, or has the message
  // merely been accepted? The indicator must not call the second one "working".
  const [turnStarted, setTurnStarted] = useState(false)
  // How many background tasks this session has in flight, as a LEVEL — the
  // bridge forwards the CLI's `background_tasks` frame, which is re-sent whole
  // on every membership change. Never derived by counting start/finish edges.

  const wsRef = useRef<WebSocket | null>(null)
  const reconnectAttemptRef = useRef(0)
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const suppressReconnectRef = useRef(false)
  const mountedRef = useRef(true)
  // The conversation the in-flight turn belongs to — set at send time so the
  // finalized assistant message lands in the right place even if the user
  // switches conversations mid-stream.
  const activeTurnConvIdRef = useRef<string | null>(null)
  // The message the live answer currently belongs to, and the one a stop was asked for. The frame
  // handlers read the ref; the page reads the state, to end the answer when the transcript closes it.
  const activeTurnPridRef = useRef<string | null>(null)
  const [liveTurnPrid, setLiveTurnPrid] = useState<string | null>(null)
  const bindTurn = useCallback((prid: string | null) => {
    activeTurnPridRef.current = prid
    setLiveTurnPrid(prid)
  }, [])
  const cancelledPridRef = useRef<string | null>(null)

  const pendingMessageRef = useRef<PendingUserMessage | null>(null)
  const pendingSendRef = useRef<PendingSend | null>(null)
  const cancelPendingRef = useRef(false)

  /** Answer the pending `sendMessage` with the bridge's word — or with why there is
   *  none. A message that did not go takes its optimistic bubble back with it.
   *  Returns the message that was waiting for this answer, if one was. */
  const settleSend = useCallback((result: SendResult): PendingSend | null => {
    const pending = pendingSendRef.current
    if (!pending) return null
    pendingSendRef.current = null
    clearTimeout(pending.timer)
    if (!result.ok) useChatStore.getState().removeMessage(pending.conversationId, pending.echo)
    pending.settle(result)
    return pending
  }, [])

  const appendMessage = useCallback((conversationId: string, msg: ChatMessage) => {
    useChatStore.getState().addMessage(conversationId, msg)
  }, [])

  const resetStreaming = useCallback(() => {
    setTurnStarted(false)
    clearSegment()
    setIsStreaming(false)
    setStreamingConversationId(null)
    setStreamCompletedLocally(false)
    // A pending question never outlives its turn — clear it so a new turn /
    // conversation switch / cancel doesn't leave a stale question card.
    setPendingQuestion(null)
  }, [clearSegment])

  /** Stream a turn of `cid` live on this socket, from an empty piece. */
  const beginLocalStream = useCallback((cid: string) => {
    clearSegment()
    setIsStreaming(true)
    setStreamingConversationId(cid)
    setStreamCompletedLocally(false)
  }, [clearSegment])

  // Hand off from the live local bubble to the polled transcript: the turn is
  // done and persisted, so drop the local stream and let the single-source
  // (poll-hydrated) settled bubble render. Called by ChatPage when the in-flight
  // oracle flips off for the conversation this socket just finished streaming.
  const finalizeLocalStream = useCallback(() => {
    resetStreaming()
  }, [resetStreaming])

  // Handle incoming server message — called from WS onmessage via ref so the
  // long-lived socket always sees the latest state. The ref is synced in an
  // effect below (never assigned during render); what a frame does is
  // turn-frames.ts's.
  const handleMessageRef = useRef<(msg: ServerMessage) => void>(() => {})
  const frames: FrameHandle = {
    ws: wsRef,
    reconnectAttempt: reconnectAttemptRef,
    suppressReconnect: suppressReconnectRef,
    activeConversation: activeTurnConvIdRef,
    activePrid: activeTurnPridRef,
    bindTurn,
    cancelledPrid: cancelledPridRef,
    cancelPending: cancelPendingRef,
    pendingMessage: pendingMessageRef,
    pendingSend: pendingSendRef,
    setConnected: setIsConnected,
    setError,
    setFatalError,
    setTurnStarted,
    setPendingQuestion,
    setCompletedLocally: setStreamCompletedLocally,
    setRateLimit,
    addWarning: (warning) => setWarnings((prev) => [...prev, warning]),
    settleSend,
    resetStreaming,
    beginLocalStream,
    foldSegment,
    takeSegment,
    refresh: (cid) => { void queryClient.invalidateQueries({ queryKey: conversationMessagesQueryKey(cid) }) },
  }

  // Sync the latest handler into the ref each render (no deps — runs every
  // render). The connect effect's onmessage reads handleMessageRef.current.
  useEffect(() => {
    handleMessageRef.current = (msg) => handleFrame(msg, frames)
  })

  // retryNonce forces the connect effect to re-run after a fatal error.
  const [retryNonce, setRetryNonce] = useState(0)

  useEffect(() => {
    if (!projectId) return
    mountedRef.current = true
    suppressReconnectRef.current = false

    async function connect() {
      if (!mountedRef.current) return

      // Fresh-path opens synchronously; only a stale/missing token awaits a refresh.
      const token = peekFreshAccessToken() ?? (await getValidAccessToken())
      if (!token) {
        void logoutAndClearState()
        return
      }

      const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
      const wsUrl = `${protocol}//${location.host}/ws/claude`
      const ws = new WebSocket(wsUrl)
      wsRef.current = ws

      ws.onopen = () => {
        ws.send(JSON.stringify({ type: 'auth', token, project_id: projectId }))
      }

      ws.onmessage = (event) => {
        try {
          const msg: ServerMessage = JSON.parse(event.data)
          handleMessageRef.current(msg)
        } catch { /* ignore parse errors */ }
      }

      ws.onclose = () => {
        if (!mountedRef.current) return
        setIsConnected(false)
        wsRef.current = null

        // A frame that left this socket and was never answered: whether the bridge
        // read it is unknown, so it is reported as not confirmed and the text stays
        // with the person. A QUEUED message waits for the next socket instead.
        if (pendingSendRef.current?.onWire) {
          settleSend({
            ok: false,
            reason: 'The connection dropped before the chat server confirmed your message.',
          })
        }

        // The turn keeps running server-side (incrementally persisted). Drop the
        // local live stream; the always-on poll keeps showing the in-flight
        // answer from the persisted rows (single source) and surfaces the full
        // answer when the terminal row lands — no resume, no local-partial append
        // (which would duplicate the polled bubble).
        const cid = activeTurnConvIdRef.current
        if (cid) {
          void queryClient.invalidateQueries({
            queryKey: conversationMessagesQueryKey(cid),
          })
        }
        resetStreaming()

        if (suppressReconnectRef.current) return

        const delay = RECONNECT_DELAYS[
          Math.min(reconnectAttemptRef.current, RECONNECT_DELAYS.length - 1)
        ]
        reconnectAttemptRef.current += 1
        reconnectTimerRef.current = setTimeout(() => void connect(), delay)
      }

      ws.onerror = () => { /* onclose fires after onerror */ }
    }

    void connect()

    return () => {
      mountedRef.current = false
      settleSend({
        ok: false,
        reason: 'The chat closed before the server confirmed your message.',
      })
      pendingMessageRef.current = null
      if (reconnectTimerRef.current) {
        clearTimeout(reconnectTimerRef.current)
        reconnectTimerRef.current = undefined
      }
      if (wsRef.current) {
        wsRef.current.onclose = null
        wsRef.current.close()
        wsRef.current = null
      }
    }
  }, [projectId, retryNonce, resetStreaming, appendMessage, queryClient, settleSend])

  /**
   * Send a user turn, answered with the BRIDGE's word: `{ok: true}` on its
   * `prompt_request_id` ack, `{ok: false, reason}` on a refusal (an `error` or a
   * refusing `warning` before the ack), a socket that closed with the frame
   * unanswered, or `SEND_ACK_TIMEOUT_MS` of silence. The composer clears only on
   * `ok` (convention: text a person typed is not discarded until the server has
   * taken it) — before this, every refusal erased the text, `forbidden` for a
   * reader without `chat:edit` (ADR-120) among them.
   *
   * `conversationId` is explicit so the auto-create flow (create conversation →
   * then send) doesn't race a ref update.
   *
   * Sent while this socket streams the conversation's turn, the message JOINS it:
   * the live answer is left as it is, and the bridge says it into the turn.
   */
  const sendMessage = useCallback(
    (
      content: string,
      langSuffix: string = '',
      attachments?: Attachment[],
      conversationIdArg?: string,
    ): Promise<SendResult> => {
      const cid = conversationIdArg ?? conversationId
      if (!cid) return Promise.resolve({ ok: false, reason: 'There is no conversation to send to.' })

      // One message waits for its answer at a time; one that never left is replaced.
      settleSend({ ok: false, reason: 'Replaced by the message sent after it.' })

      const wireContent = langSuffix ? content + langSuffix : content
      const joined = isStreaming && streamingConversationId === cid && !streamCompletedLocally
      if (!joined) {
        activeTurnConvIdRef.current = cid
        bindTurn(null)
        setStreamingConversationId(cid)
      }

      // Optimistic echo into the conversation's message list. It is marked as
      // not-yet-taken so the poll keeps it on screen until the persisted row
      // for its turn arrives (mergeHistoryWithPendingSends).
      const echo: ChatMessage = {
        role: 'user',
        content,
        pendingSend: true,
        attachments: attachments?.length ? attachments : undefined,
      }
      appendMessage(cid, echo)

      const answered = new Promise<SendResult>((settle) => {
        const timer = setTimeout(() => {
          if (pendingMessageRef.current?.conversationId === cid) pendingMessageRef.current = null
          const lost = settleSend({
            ok: false,
            reason: 'The chat server did not confirm your message, so it was not sent. Send it again.',
          })
          if (lost && !lost.joined) resetStreaming()
        }, SEND_ACK_TIMEOUT_MS)
        pendingSendRef.current = { conversationId: cid, echo, settle, timer, onWire: false, joined }
      })

      if (!joined) {
        cancelPendingRef.current = false
        beginLocalStream(cid)
      }

      const ws = wsRef.current
      if (!ws || ws.readyState !== WebSocket.OPEN) {
        pendingMessageRef.current = { wireContent, attachments, conversationId: cid }
        setError(
          'Connection paused — your message is queued and will send '
          + 'automatically when the bridge reconnects.',
        )
        return answered
      }
      setError(null)

      try {
        ws.send(userMessageFrame(wireContent, cid, attachments))
        if (pendingSendRef.current) pendingSendRef.current.onWire = true
      } catch {
        // The frame never left: it waits in the queue for the next socket, and
        // the answer still comes from the bridge (or the timeout).
        pendingMessageRef.current = { wireContent, attachments, conversationId: cid }
        setError('Connection issue — message queued, retrying on reconnect')
      }
      return answered
    },
    [
      appendMessage, conversationId, settleSend, resetStreaming, beginLocalStream, bindTurn,
      isStreaming, streamingConversationId, streamCompletedLocally,
    ],
  )

  const cancel = useCallback(() => {
    // Ask, then WAIT for the verdict — do not clear the streaming state here.
    //
    // The old shape reset immediately, so the screen said "stopped" the instant
    // the button was pressed, whatever happened afterwards. The bridge now
    // answers with `cancel_ack`, and that handler decides: a proven stop clears
    // the state, an unconfirmed one leaves it up and says so. The only case that
    // still clears locally is a socket we cannot even send on — there the turn
    // is unreachable from here regardless. The stop names the conversation on
    // screen, so a turn another tab started is stopped too; only this socket's
    // own stream waits here for the verdict.
    const ours = isStreaming && streamingConversationId === conversationId
    if (ours) {
      cancelPendingRef.current = true
      cancelledPridRef.current = activeTurnPridRef.current
    }
    pendingMessageRef.current = null
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      try {
        wsRef.current.send(JSON.stringify({ type: 'cancel', conversation_id: conversationId }))
        return
      } catch { /* socket racing — fall through to the local reset */ }
    }
    cancelPendingRef.current = false
    if (ours) resetStreaming()
  }, [conversationId, isStreaming, streamingConversationId, resetStreaming])

  /** Answer the pending AskUserQuestion. `answer` is the wire JSON the card
   *  builds (`{answers: {...}}`); sending it unblocks the parked turn so it
   *  streams on. The card is cleared optimistically (the answer is one-shot).
   *
   *  No token is sent: the bridge persists the post-answer turn with a token it
   *  mints itself, so a question sitting unanswered past the browser token's
   *  expiry no longer 401s the saved turn. */
  const answerQuestion = useCallback((questionId: string, answer: string) => {
    setPendingQuestion((cur) => (cur?.questionId === questionId ? null : cur))
    const ws = wsRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      setError('Connection lost — could not send your answer. Please retry.')
      return
    }
    try {
      ws.send(JSON.stringify({
        type: 'answer_question',
        question_id: questionId,
        answer,
      }))
    } catch {
      setError('Could not send your answer — connection issue.')
    }
  }, [])

  const dismissWarning = useCallback((code: string) => {
    setWarnings((prev) => prev.filter((w) => w.code !== code))
  }, [])

  const dismissRateLimit = useCallback(() => setRateLimit(null), [])

  const retry = useCallback(() => {
    setFatalError(null)
    setError(null)
    reconnectAttemptRef.current = 0
    setRetryNonce((n) => n + 1)
  }, [])

  return {
    sendMessage,
    isConnected,
    isStreaming,
    streamingConversationId,
    streamingText: segment.text,
    streamingActivity: segment.activity,
    streamingToolCalls: segment.toolCalls,
    streamCompletedLocally,
    liveTurnPrid,
    finalizeLocalStream,
    turnStarted,
    pendingQuestion,
    answerQuestion,
    error,
    fatalError,
    warnings,
    rateLimit,
    dismissWarning,
    dismissRateLimit,
    cancel,
    retry,
  }
}
