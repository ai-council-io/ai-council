/**
 * Canonical event normalization for the workspace chat.
 *
 * THE single place that turns a raw frame — whether it arrived LIVE over the
 * WebSocket or was HYDRATED from persisted history — into the UI's `ChatEvent`
 * shape, AND the single source of an event's stable identity (`chatEventKey`).
 *
 * Why this exists: the old design had two separate decoders (one for the live
 * wire, one for history) whose `id` schemes diverged for some event types, so
 * the same logical event got two different keys and rendered twice (the
 * "same question in two places" bug). Here, both decoders are defined together
 * and the key scheme is shared, so a live event and its persisted row collapse
 * to ONE entry by construction.
 *
 * Identity contract (`chatEventKey`):
 *   user_message        → prompt_request_id (server-minted); before the ack a
 *                         client-minted `optimistic:<clientId>` key that the
 *                         store aliases to the prid on ack.
 *   tool_start/result   → tool_use_id
 *   question_raised     → question_id
 *   permission_request  → request_id
 *   mentor_message      → `mentor:<prid>:<contentHash>`
 *   text_delta          → `<prid>:text` (live, accumulating) / `<prid>:text:<seq>`
 *                         (hydrated block). Text/thinking are turn-scoped: the
 *                         store reconciles them by replacing a COMPLETED turn's
 *                         events wholesale from history, so live/hydrated text
 *                         keys need not match across sources.
 *   thinking_delta      → `<prid>:thinking` / `<prid>:thinking:<seq>`
 *   turn_complete/error → null (lifecycle markers, folded into turn-phase, never
 *                         stored as timeline items).
 */

import type {
  ChatEvent,
  ErrorEvent as ChatErrorEvent,
  MentorMessageEvent,
  PermissionRequestEvent,
  QuestionOutcomeEvent,
  QuestionRaisedEvent,
  TextDeltaEvent,
  ThinkingDeltaEvent,
  ToolResultEvent,
  ToolStartEvent,
  TurnCompleteEvent,
  UserMessageEvent,
  WarningEvent as ChatWarningEvent,
} from '../types/chat-events'
import type { TaskChatMessage } from '../api/use-task-messages'
import { parseTurnTokens } from './token-format'
import { isCouncilHookNotice } from '@/lib/council-hook-notice'


/** One decoder for a tool result from either source, so live and hydrated cannot disagree. */
function toolResult(id: string, content: string, isError: boolean): ToolResultEvent {
  return {
    type: 'tool_result',
    id,
    content,
    isError,
    councilNotice: isCouncilHookNotice(isError, content),
  }
}


// --------------------------------------------------------------------------- #
// Wire frame shapes (server → client). Structural subset — the transport owns  #
// the full discriminated union; here we only read the fields each decoder uses.#
// --------------------------------------------------------------------------- #

export interface WireEvent {
  type: string
  prompt_request_id?: string
  text?: string
  tool_use_id?: string
  tool?: string
  input?: Record<string, unknown>
  content?: string
  is_error?: boolean
  request_id?: string
  prompt?: string
  destructive?: boolean
  question_id?: string
  question?: string
  variant?: MentorMessageEvent['variant']
  // turn_complete / error: what the turn spent (narrowed by `parseTurnTokens`)
  duration_ms?: number
  tokens?: unknown
  // error / warning
  message?: string
  code?: string
  // question_outcome
  status?: string
}


// Stream events — those that arrive ONLY while a turn is actually running (each
// carries its prompt_request_id). Their arrival is the WS-driven signal that a
// (possibly queued) turn has started. The submit ack, turn_complete/error,
// budget_exceeded, and connection frames are excluded.
export const STREAM_EVENT_TYPES: ReadonlySet<string> = new Set([
  'session_started', 'text_delta', 'thinking_delta', 'tool_start',
  'tool_result', 'permission_request', 'question_raised', 'warning',
  'rate_limit_status',
])


/** A small, stable, non-cryptographic hash for keying mentor rows by content. */
function shortHash(s: string): string {
  let h = 5381
  for (let i = 0; i < s.length; i += 1) {
    h = ((h << 5) + h + s.charCodeAt(i)) | 0
  }
  return (h >>> 0).toString(36)
}


/**
 * The canonical dedup/identity key for a timeline event, or `null` for
 * lifecycle markers (turn_complete / error) that are never stored as items.
 * Two events with the same key are the SAME logical event regardless of source.
 */
export function chatEventKey(ev: ChatEvent): string | null {
  switch (ev.type) {
    case 'turn_complete':
    case 'error':
      return null
    case 'tool_result':
      // A tool_result SHARES its tool_start's id (the tool_use_id). They MUST get
      // distinct store keys, or the store's upsert lets the live tool_result
      // overwrite its tool_start — losing the tool header and leaving an orphan
      // "N lines" result row. The renderer still folds the pair by ev.id (which
      // stays the tool_use_id), so a `:result` suffix here is store-only.
      return `${(ev as { id?: string }).id ?? ''}:result`
    default:
      return (ev as { id?: string }).id ?? null
  }
}


// --------------------------------------------------------------------------- #
// LIVE wire → ChatEvent                                                        #
// --------------------------------------------------------------------------- #


export function normalizeWireEvent(msg: WireEvent): ChatEvent | null {
  const prid = msg.prompt_request_id ?? ''
  switch (msg.type) {
    case 'text_delta': {
      const ev: TextDeltaEvent = { type: 'text_delta', id: `${prid}:text`, text: msg.text ?? '' }
      return ev
    }
    case 'thinking_delta': {
      const ev: ThinkingDeltaEvent = {
        type: 'thinking_delta', id: `${prid}:thinking`, text: msg.text ?? '',
      }
      return ev
    }
    case 'tool_start': {
      const ev: ToolStartEvent = {
        type: 'tool_start',
        id: msg.tool_use_id ?? '',
        tool: msg.tool ?? '',
        input: msg.input ?? {},
      }
      return ev
    }
    case 'tool_result':
      return toolResult(msg.tool_use_id ?? '', msg.content ?? '', Boolean(msg.is_error))
    case 'permission_request': {
      const ev: PermissionRequestEvent = {
        type: 'permission_request',
        id: msg.request_id ?? '',
        prompt: msg.prompt ?? '',
        destructive: Boolean(msg.destructive),
      }
      return ev
    }
    case 'question_raised': {
      const ev: QuestionRaisedEvent = {
        type: 'question_raised',
        id: msg.question_id ?? '',
        question: msg.question ?? '',
      }
      return ev
    }
    case 'mentor_message':
      return mentorFromWire(msg, prid)
    case 'turn_complete': {
      const ev: TurnCompleteEvent = {
        type: 'turn_complete',
        duration_ms: msg.duration_ms ?? 0,
        tokens: parseTurnTokens(msg.tokens),
      }
      return ev
    }
    case 'error': {
      const ev: ChatErrorEvent = {
        type: 'error', message: msg.message ?? '', code: msg.code ?? '',
        tokens: parseTurnTokens(msg.tokens),
      }
      return ev
    }
    case 'warning': {
      const ev: ChatWarningEvent = {
        type: 'warning', message: msg.message ?? '', code: msg.code ?? '',
      }
      return ev
    }
    default:
      // session_started / rate_limit / auth / ack — top-level state, and
      // question_outcome, which resolves a card rather than adding a row.
      return null
  }
}


// --------------------------------------------------------------------------- #
// HYDRATED history row → ChatEvent                                             #
// --------------------------------------------------------------------------- #


const _KNOWN_MENTOR_VARIANTS: ReadonlySet<string> = new Set([
  'improved', 'note', 'review_ok', 'checked', 'retry', 'error',
  'preparing', 'triaging', 'reviewing',
])


/** A live mentor row. Its `at` is when it arrived: a phase counts from there. */
function mentorFromWire(msg: WireEvent, prid: string): MentorMessageEvent {
  const content = msg.content ?? ''
  return {
    type: 'mentor_message',
    id: `mentor:${prid}:${shortHash(content)}`,
    variant: msg.variant ?? 'note',
    content,
    at: Date.now(),
  }
}


/**
 * A persisted mentor row. Variant is the source of truth (payload.variant):
 * only the original three map to distinct kinds, so newer variants ride under
 * `mentor_note` — read payload.variant first, fall back to the kind.
 */
function mentorFromRow(row: TaskChatMessage): MentorMessageEvent {
  const payloadVariant =
    typeof row.payload?.variant === 'string' ? row.payload.variant : ''
  const variant: MentorMessageEvent['variant'] =
    _KNOWN_MENTOR_VARIANTS.has(payloadVariant)
      ? (payloadVariant as MentorMessageEvent['variant'])
      : row.kind === 'mentor_message'
        ? 'improved'
        : row.kind === 'mentor_review_ok'
          ? 'review_ok'
          : 'note'
  return {
    type: 'mentor_message',
    // Match the live key (mentor:<prid>:<contentHash>) so a live row and its
    // persisted row collapse to one on reconcile.
    id: `mentor:${row.prompt_request_id}:${shortHash(row.content)}`,
    variant,
    content: row.content,
    at: row.created_at * 1000,
  }
}


export function normalizeHistoryRow(row: TaskChatMessage): ChatEvent | null {
  const prid = row.prompt_request_id
  const payload = row.payload ?? {}
  switch (row.kind) {
    case 'user_message': {
      const ev: UserMessageEvent = {
        type: 'user_message',
        id: prid || `user:${row.id}`,
        content: row.content,
        attachments: Array.isArray(row.attachments)
          ? row.attachments.filter((a): a is string => typeof a === 'string')
          : [],
      }
      return ev
    }
    case 'mentor_message':
    case 'mentor_note':
    case 'mentor_review_ok':
      return mentorFromRow(row)
    case 'assistant_text': {
      const ev: TextDeltaEvent = {
        type: 'text_delta',
        id: prid ? `${prid}:text:${row.turn_seq}` : `text:${row.id}`,
        text: row.content,
      }
      return ev
    }
    case 'tool_start': {
      let toolInput: Record<string, unknown> = {}
      const inputJson = payload.input_json
      if (typeof inputJson === 'string' && inputJson.length > 0) {
        try {
          const parsed: unknown = JSON.parse(inputJson)
          if (parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)) {
            toolInput = parsed as Record<string, unknown>
          }
        } catch { /* empty toolInput */ }
      }
      const ev: ToolStartEvent = {
        type: 'tool_start',
        id: typeof payload.tool_use_id === 'string' ? payload.tool_use_id : `tool:${row.id}`,
        tool: typeof payload.tool === 'string' ? payload.tool : '',
        input: toolInput,
      }
      return ev
    }
    case 'tool_result':
      return toolResult(
        typeof payload.tool_use_id === 'string' ? payload.tool_use_id : `tool-result:${row.id}`,
        row.content,
        Boolean(payload.is_error),
      )
    case 'permission_request': {
      const ev: PermissionRequestEvent = {
        type: 'permission_request',
        id: typeof payload.request_id === 'string' ? payload.request_id : `perm:${row.id}`,
        prompt: row.content,
        destructive: Boolean(payload.destructive),
      }
      return ev
    }
    case 'question_raised': {
      const ev: QuestionRaisedEvent = {
        type: 'question_raised',
        id: typeof payload.question_id === 'string' ? payload.question_id : `q:${row.id}`,
        question: row.content,
      }
      return ev
    }
    case 'turn_complete': {
      const ev: TurnCompleteEvent = {
        type: 'turn_complete',
        duration_ms: typeof payload.duration_ms === 'number' ? payload.duration_ms : 0,
        tokens: parseTurnTokens(payload.tokens),
      }
      return ev
    }
    case 'error': {
      const ev: ChatErrorEvent = {
        type: 'error',
        message: row.content,
        code: typeof payload.code === 'string' ? payload.code : '',
        tokens: parseTurnTokens(payload.tokens),
      }
      return ev
    }
    case 'warning': {
      // Persisted all along, rendered by nobody until 2026-08-18 — which is how
      // "Sign-in did not complete" reached the database and never the reader.
      const ev: ChatWarningEvent = {
        type: 'warning',
        message: row.content,
        code: typeof payload.code === 'string' ? payload.code : '',
      }
      return ev
    }
    default:
      // permission_resolved / question_answered / question_outcome → the
      // resolution maps, not rows.
      return null
  }
}


/** A persisted resolution (answered question / decided permission). */
export interface ExtractedResolution {
  kind: 'permission' | 'question'
  id: string
  value: string
  /** The answer outlived its turn and was sent as a new message instead of
   *  reaching a runner. A plain boolean rather than a status string so this
   *  module stays free of the store's vocabulary (the store imports from
   *  here, not the other way round). */
  resumedAsNewTurn?: boolean
}


/** The runner's verdict on an answered card, extracted from a history row. */
export interface ExtractedQuestionOutcome {
  id: string
  status: QuestionOutcomeEvent['status']
  message: string
}


const _OUTCOME_STATUSES = new Set([
  'checking', 'accepted', 'rejected', 'expired',
])


/** Extract a question verdict from a history row, or `null` if it isn't one. */
export function extractQuestionOutcome(
  row: TaskChatMessage,
): ExtractedQuestionOutcome | null {
  if (row.kind !== 'question_outcome') return null
  const payload = row.payload ?? {}
  const questionId = typeof payload.question_id === 'string' ? payload.question_id : ''
  const status = typeof payload.status === 'string' ? payload.status : ''
  if (!questionId || !_OUTCOME_STATUSES.has(status)) return null
  return {
    id: questionId,
    status: status as QuestionOutcomeEvent['status'],
    message: row.content,
  }
}


/** Extract a resolution from a history row, or `null` if it isn't one. */
export function extractResolution(row: TaskChatMessage): ExtractedResolution | null {
  const payload = row.payload ?? {}
  if (row.kind === 'permission_resolved') {
    const requestId = typeof payload.request_id === 'string' ? payload.request_id : ''
    const decision = typeof payload.decision === 'string' ? payload.decision : ''
    if (requestId && (decision === 'allow' || decision === 'deny')) {
      return { kind: 'permission', id: requestId, value: decision }
    }
    return null
  }
  if (row.kind === 'question_answered') {
    const questionId = typeof payload.question_id === 'string' ? payload.question_id : ''
    if (questionId) {
      return {
        kind: 'question',
        id: questionId,
        value: row.content,
        resumedAsNewTurn: payload.resumed_as_new_turn === true,
      }
    }
    return null
  }
  return null
}
