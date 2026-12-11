/**
 * What each frame of the Claude Code bridge does to the chat's live state — one handler per frame,
 * outside the socket hook (`use-claude-ws.ts`), which owns the socket and hands its state over as a
 * `FrameHandle`.
 *
 * A message sent while this conversation's turn runs goes into that turn, as in a workspace task
 * (claude-bridge `chat_inbox`): the bridge acknowledges it as `queued`, and when the model starts
 * reading it (`command_lifecycle`) the answer belongs to it from there — the piece streamed before is
 * held above it until the transcript shows it. One socket carries every conversation of the project,
 * so a turn's frames name their conversation, and only the one this socket last sent in streams live
 * here; the others render from their poll.
 */
import type { MutableRefObject } from 'react'
import { parseStructuredQuestions, type StructuredQuestion } from '@/components/common/ask-user-question'
import type { SendResult } from '@/lib/send-result'
import { useChatStore } from '../store/chat-store'
import { isEmptySegment, type LiveSegment, type SegmentFrame } from '../lib/live-segment'
import type { Attachment, ChatMessage } from '../types'

// Server → Client message types (mirrors protocol.py)
interface SessionInitMsg { type: 'session_init'; project_name: string }
interface SessionStartedMsg { type: 'session_started'; session_id: string; model: string }
interface TextDeltaMsg { type: 'text_delta'; text: string }
/** A note the model said between tool calls, whole (`claude_bridge.protocol.NarrationResponse`). */
interface NarrationMsg { type: 'narration'; text: string }
interface ToolStartMsg { type: 'tool_start'; tool_use_id: string; tool: string; input: Record<string, unknown> }
interface ToolResultMsg { type: 'tool_result'; tool_use_id: string; content: string; is_error: boolean }
/** `usage` is the turn's tokens by model (`claude_bridge.protocol.TokenUsage`); no price rides it. */
interface TurnCompleteMsg {
  type: 'turn_complete'; session_id: string; duration_ms: number
  usage: { models: unknown[]; reported: boolean }
}
interface QuestionRaisedMsg { type: 'question_raised'; question_id: string; question: string }
interface ErrorMsg { type: 'error'; message: string; code: string }
interface WarningMsg { type: 'warning'; message: string; code: string }
/** The bridge took the message — the one frame that makes it SENT. `queued`: the
 *  conversation's turn was running, so the message went into it (or waits for it). */
interface PromptRequestIdMsg { type: 'prompt_request_id'; prompt_request_id: string; queued?: boolean }
/** The CLI's word on a message said into the running turn, by that message's id. */
interface CommandLifecycleMsg { type: 'command_lifecycle'; command_uuid: string; state: string }
interface RateLimitStatusMsg {
  type: 'rate_limit_status'
  status: string               // "allowed" | "warning" | "exceeded"
  rate_limit_type: string      // "five_hour" | "weekly" | ...
  resets_at: number            // unix timestamp, 0 if unknown
  is_using_overage: boolean
  overage_disabled_reason: string
}

/**
 * The verdict on a `cancel` we sent — what the stop ACHIEVED, not that it was
 * asked for.
 *
 * `unconfirmed` is the load-bearing value: the bridge's interrupt is a control
 * frame on the CLI's stdin, and a CLI executing a tool is not reading its stdin,
 * so a stop pressed during a long tool call can go unread while the turn runs
 * on. Rendering that as "stopped" is exactly the lie this frame exists to end.
 */
export interface CancelAckMsg {
  type: 'cancel_ack'
  outcome: 'stopped' | 'unconfirmed' | 'nothing_to_stop'
  message: string
}

export type ServerMessage = (
  | SessionInitMsg | SessionStartedMsg | TextDeltaMsg | NarrationMsg
  | ToolStartMsg | ToolResultMsg | TurnCompleteMsg | QuestionRaisedMsg | ErrorMsg
  | WarningMsg | RateLimitStatusMsg | CancelAckMsg | PromptRequestIdMsg | CommandLifecycleMsg
) & {
  /** The conversation a turn's frame belongs to; absent on a frame about the socket itself. */
  conversation_id?: string
}

/** A control-protocol AskUserQuestion the assistant raised mid-turn, awaiting a
 *  human answer (the conversation it belongs to + the parsed question blocks). */
export interface PendingChatQuestion {
  conversationId: string
  questionId: string
  questions: StructuredQuestion[]
}

export interface RateLimitStatus {
  status: string
  rateLimitType: string
  resetsAt: number
  isUsingOverage: boolean
  overageDisabledReason: string
}

/** Queued user prompt that arrived before the WS was OPEN. One slot only —
 *  replaced if the user clicks Send again while reconnecting (latest wins). */
export interface PendingUserMessage {
  wireContent: string
  attachments?: Attachment[]
  conversationId: string
}

/** A message handed to `sendMessage` that the bridge has not yet answered for. */
export interface PendingSend {
  conversationId: string
  /** The optimistic bubble — taken back if the bridge never takes the message. */
  echo: ChatMessage
  settle: (result: SendResult) => void
  timer: ReturnType<typeof setTimeout>
  /** A frame left on a live socket. Until then the message waits in the queue,
   *  and a closing socket says nothing about it. */
  onWire: boolean
  /** Sent into a turn this socket was already streaming: its live state is that turn's. */
  joined: boolean
}

/** The socket hook's state and setters, as the frame handlers see them. */
export interface FrameHandle {
  ws: MutableRefObject<WebSocket | null>
  reconnectAttempt: MutableRefObject<number>
  suppressReconnect: MutableRefObject<boolean>
  /** The conversation whose turn streams live on this socket. */
  activeConversation: MutableRefObject<string | null>
  /** The message the live answer belongs to now, and the one a stop was asked for. */
  activePrid: MutableRefObject<string | null>
  /** The live answer belongs to message `prid` from now on (the only writer of `activePrid`). */
  bindTurn: (prid: string | null) => void
  cancelledPrid: MutableRefObject<string | null>
  cancelPending: MutableRefObject<boolean>
  pendingMessage: MutableRefObject<PendingUserMessage | null>
  pendingSend: MutableRefObject<PendingSend | null>
  setConnected: (connected: boolean) => void
  setError: (error: string | null) => void
  setFatalError: (fatal: { message: string; code: string }) => void
  setTurnStarted: (started: boolean) => void
  setPendingQuestion: (question: PendingChatQuestion | null) => void
  setCompletedLocally: (completed: boolean) => void
  setRateLimit: (status: RateLimitStatus) => void
  addWarning: (warning: { message: string; code: string }) => void
  /** Answer the waiting send; returns it, or null when none was waiting. */
  settleSend: (result: SendResult) => PendingSend | null
  resetStreaming: () => void
  beginLocalStream: (conversationId: string) => void
  foldSegment: (frame: SegmentFrame) => void
  takeSegment: () => LiveSegment
  /** Poll the conversation's transcript now. */
  refresh: (conversationId: string) => void
}

/** Frames only a STARTED runner can produce.
 *
 * `warning` and `question_raised` are excluded DELIBERATELY: they are exactly
 * what a turn emits when it is NOT doing the work it was sent for (a sign-in
 * card, "someone else is signing in"). Counting them as a start would put the
 * same lie back in a new place — the workspace learned that as ADR-069 I3 and
 * the chat never got the lesson.
 */
const STARTED_FRAMES: ReadonlySet<string> = new Set([
  'session_started', 'text_delta', 'thinking_delta', 'narration', 'tool_start', 'tool_result',
])

/** Warnings that refuse the message itself, before any turn starts. */
const REFUSING_WARNING_CODES: ReadonlySet<string> = new Set([
  'empty_message', 'message_too_long', 'too_many_turns',
])

/** Errors that refuse a message sent into a running turn; any other error there is the turn's own. */
const JOINED_REFUSAL_CODES: ReadonlySet<string> = new Set(['not_kept', 'forbidden', 'permissions_unavailable'])

/** Frames that still arrive while a stop is outstanding — each ends or answers something. */
const PAST_A_STOP: ReadonlySet<string> = new Set([
  // `cancel_ack` is the verdict the stop waits for; dropping it would hang the screen mid-cancel.
  'cancel_ack', 'turn_complete', 'error', 'session_init',
  // The ack answers the SEND, not the turn: a stop pressed before it must not lose the message.
  'prompt_request_id',
])

/**
 * Error codes that are unrecoverable at the connection level: reconnecting
 * immediately would just reproduce the same error. We show a banner with a
 * manual retry button instead, and we do NOT pollute the chat transcript.
 */
const FATAL_ERROR_CODES = new Set([
  'ip_limit',
  'user_limit',
  'at_capacity',
  'auth_required',
  'auth_failed',
  'auth_timeout',
  'invalid_project',
  // Forge project with no checkout yet — terminal until the project is
  // analyzed (retry won't help). ChatPage renders an actionable
  // "run analysis" empty-state for this code rather than the error banner.
  'needs_analysis',
  'geo_restricted',
])

/** The `user_message` frame. No token: the bridge persists with one it mints for the session. */
export function userMessageFrame(content: string, conversationId: string, attachments?: Attachment[]): string {
  return JSON.stringify({
    type: 'user_message',
    content,
    conversation_id: conversationId,
    ...(attachments?.length && {
      attachments: attachments.map((a) => ({
        data: a.data, mime_type: a.mimeType, name: a.name, type: a.type, size: a.size,
      })),
    }),
  })
}

function toRateLimit(msg: RateLimitStatusMsg): RateLimitStatus {
  return {
    status: msg.status,
    rateLimitType: msg.rate_limit_type,
    resetsAt: msg.resets_at,
    isUsingOverage: msg.is_using_overage,
    overageDisabledReason: msg.overage_disabled_reason,
  }
}

/** The piece streamed before the turn moved on to message `successor`, held until the transcript has it. */
function heldPiece(segment: LiveSegment, turn: string | null, successor: string): ChatMessage | null {
  if (isEmptySegment(segment)) return null
  return {
    role: 'assistant',
    content: segment.text,
    activity: segment.activity.length > 0 ? segment.activity : undefined,
    toolCalls: segment.toolCalls.length > 0 ? segment.toolCalls : undefined,
    promptRequestId: turn ?? undefined,
    heldUntil: successor,
  }
}

/** The answer streaming here belongs to message `prid` from now on — the model started reading it
 *  inside the turn, or it waited and its own turn began. What streamed before stays above it. */
function continueUnder(prid: string, h: FrameHandle): void {
  const cid = h.activeConversation.current
  if (!cid) return
  const held = heldPiece(h.takeSegment(), h.activePrid.current, prid)
  useChatStore.getState().takeQueued(cid, prid, held)
  h.bindTurn(prid)
  h.cancelPending.current = false
  h.beginLocalStream(cid)
  h.refresh(cid)
}

/** Answer the waiting send with a refusal; a send that joined a running turn leaves that turn be. */
function refuseSend(reason: string, h: FrameHandle): boolean {
  const refused = h.settleSend({ ok: false, reason })
  if (refused && !refused.joined) h.resetStreaming()
  return refused !== null
}

function onSessionInit(_msg: SessionInitMsg, h: FrameHandle): void {
  h.setConnected(true)
  h.setError(null)
  h.reconnectAttempt.current = 0
  h.cancelPending.current = false
  // Flush a queued user_message: the user clicked Send while we were
  // reconnecting and we already added the optimistic bubble. Send it now.
  const ws = h.ws.current
  const queued = h.pendingMessage.current
  if (!ws || ws.readyState !== WebSocket.OPEN || !queued) return
  h.pendingMessage.current = null
  h.activeConversation.current = queued.conversationId
  h.beginLocalStream(queued.conversationId)
  try {
    ws.send(userMessageFrame(queued.wireContent, queued.conversationId, queued.attachments))
    if (h.pendingSend.current) h.pendingSend.current.onWire = true
  } catch {
    h.pendingMessage.current = queued
    h.resetStreaming()
    h.setError('Failed to send queued message — will retry on next reconnect')
  }
}

function onAck(msg: PromptRequestIdMsg & { conversation_id?: string }, h: FrameHandle): void {
  // The bridge took the message: only now may the composer let go of it. The turn id goes onto the
  // optimistic echo, which is what lets the poll retire it once the persisted row for that turn lands.
  const taken = h.pendingSend.current
  if (!taken) {
    // Answers no send: a message that waited for this conversation's turn now runs as its own.
    if (!msg.queued && msg.conversation_id) continueUnder(msg.prompt_request_id, h)
    return
  }
  useChatStore.getState().ackPendingSend(taken.conversationId, taken.echo, msg.prompt_request_id, msg.queued)
  if (!msg.queued) h.bindTurn(msg.prompt_request_id)
  else if (!taken.joined) h.resetStreaming() // it waits on a turn this socket does not stream
  h.settleSend({ ok: true })
}

function onQuestion(msg: QuestionRaisedMsg, h: FrameHandle): void {
  h.foldSegment(msg)
  // A non-structured (legacy free-text) question is ignored: the analyst chat only emits structured
  // ones. The turn is parked server-side until the user answers via `answerQuestion`.
  const questions = parseStructuredQuestions(msg.question)
  const cid = h.activeConversation.current
  if (questions && cid) h.setPendingQuestion({ conversationId: cid, questionId: msg.question_id, questions })
}

function onTurnComplete(_msg: TurnCompleteMsg, h: FrameHandle): void {
  h.cancelPending.current = false
  // Single source of truth: the answer is NOT written to the store. The bridge has persisted the turn;
  // poll now, and ``completedLocally`` keeps the live bubble up until the terminal row lands
  // (ChatPage then hands off to the polled bubble — finalizeLocalStream).
  const cid = h.activeConversation.current
  if (cid) h.refresh(cid)
  // A pending AskUserQuestion never outlives its turn.
  h.setPendingQuestion(null)
  h.setCompletedLocally(true)
}

function onCancelAck(msg: CancelAckMsg, h: FrameHandle): void {
  // The stop is only over when the doer says so. On `unconfirmed` the streaming state stays up and
  // frames are no longer dropped: the turn may still be producing them.
  h.cancelPending.current = false
  if (msg.outcome === 'unconfirmed') {
    h.setError(msg.message)
    return
  }
  // A message that waited for the stopped turn may already stream as its own: that one goes on.
  if (h.activePrid.current === h.cancelledPrid.current) h.resetStreaming()
}

function onWarning(msg: WarningMsg, h: FrameHandle): void {
  // A warning that refuses the message answers the send; the composer that still holds the text says
  // why, so it is not a banner as well.
  if (REFUSING_WARNING_CODES.has(msg.code) && h.pendingSend.current && refuseSend(msg.message, h)) return
  h.addWarning({ message: msg.message, code: msg.code })
}

function onError(msg: ErrorMsg, h: FrameHandle): void {
  h.cancelPending.current = false
  // Before the ack an error refuses the MESSAGE (no chat:edit, no runner, geo): the bridge took nothing.
  // Into a running turn only a refusal code answers the message; the rest are the turn's.
  const waiting = h.pendingSend.current
  const refused = waiting !== null && (!waiting.joined || JOINED_REFUSAL_CODES.has(msg.code))
    && refuseSend(msg.message, h)
  // `forbidden` answers a message when one is waiting (no `chat:edit`), and the SESSION when none is
  // (no `chat:view`, ADR-120): the bridge then closes the socket, and reconnecting would only be refused.
  if (FATAL_ERROR_CODES.has(msg.code) || (msg.code === 'forbidden' && !refused)) {
    h.suppressReconnect.current = true
    h.setFatalError({ message: msg.message, code: msg.code })
    h.resetStreaming()
    return
  }
  if (refused) return
  // Single source of truth: no error bubble in the store. The bridge persists a terminal ``error`` row
  // (or self-heals and keeps streaming); poll now, and the polled partial bridges until it lands.
  h.setError(msg.message)
  const cid = h.activeConversation.current
  if (cid) h.refresh(cid)
  h.resetStreaming()
}

type Handlers = { [K in ServerMessage['type']]?: (msg: Extract<ServerMessage, { type: K }>, h: FrameHandle) => void }

const HANDLERS: Handlers = {
  session_init: onSessionInit,
  prompt_request_id: onAck,
  // The model started reading a message said into this turn: the answer is that message's now.
  command_lifecycle: (msg, h) => { if (msg.state === 'started') continueUnder(msg.command_uuid, h) },
  text_delta: (msg, h) => h.foldSegment(msg),
  narration: (msg, h) => h.foldSegment(msg),
  tool_start: (msg, h) => h.foldSegment(msg),
  tool_result: (msg, h) => h.foldSegment(msg),
  question_raised: onQuestion,
  turn_complete: onTurnComplete,
  cancel_ack: onCancelAck,
  rate_limit_status: (msg, h) => h.setRateLimit(toRateLimit(msg)),
  warning: onWarning,
  error: onError,
}

/** Apply one frame. No resume-stream adoption: the in-flight answer on a reconnect or in another tab
 *  renders from the polled persisted rows; the live stream only smooths the sender's bubble. */
export function handleFrame(msg: ServerMessage, h: FrameHandle): void {
  // A frame of another conversation's turn: that conversation renders from its own poll.
  if (msg.conversation_id && msg.conversation_id !== h.activeConversation.current) return
  // Drop in-flight frames after a user cancel until the server confirms it.
  if (h.cancelPending.current && !PAST_A_STOP.has(msg.type)) return
  if (STARTED_FRAMES.has(msg.type)) h.setTurnStarted(true)
  const handler = HANDLERS[msg.type] as ((m: ServerMessage, h: FrameHandle) => void) | undefined
  handler?.(msg, h)
}
