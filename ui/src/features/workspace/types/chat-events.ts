// --------------------------------------------------------------------------- #
// chat-events — typed event union for the workspace ChatStream (T6.2).       #
//                                                                             #
// The eight event types mirror the bridge protocol contract that T6.7 will   #
// finalise (ADR-025 §UI: `text_delta`, `tool_start`, `tool_result`,          #
// `permission_request`, `question_raised`, `turn_complete`, `error`,         #
// `thinking_delta`). T6.2 ships only the rendering shape — the bridge will  #
// emit real events in T6.7.                                                   #
//                                                                             #
// Kept separate from `features/chat/api/use-claude-ws.ts`'s ServerMessage    #
// union because the workspace bridge (T6.x) is its own protocol surface —   #
// they'll converge or diverge over time, and a shared union would hide that  #
// signal.                                                                     #
// --------------------------------------------------------------------------- #


/** A single running tool invocation — one `tool_start` followed by zero or
 *  more stream events followed by a terminal `tool_result`. */
export interface ToolStartEvent {
  type: 'tool_start'
  /** Unique correlation id matching the terminal `tool_result`. */
  id: string
  /** Tool name, e.g. "Read", "Bash", "ExploreEntity". */
  tool: string
  /** Opaque tool input — rendered as JSON preview. Shape varies per tool. */
  input: Record<string, unknown>
}


export interface ToolResultEvent {
  type: 'tool_result'
  /** Matches a prior `tool_start.id`. */
  id: string
  /** Tool output — text content. Rendered collapsed by default with a toggle. */
  content: string
  /** What the client reported. True also for a Council notice — `councilNotice` tells them apart. */
  isError: boolean
  /**
   * An AI Council hook held the call back to hand the agent project guidance: the tool did not
   * run, and the agent sends the call again. Not a failure (`@/lib/council-hook-notice`).
   */
  councilNotice: boolean
}


export interface TextDeltaEvent {
  type: 'text_delta'
  /** Unique id so repeated deltas can concatenate into one paragraph block
   *  rather than splitting into dozens of single-chunk bubbles. Usually
   *  mapped to the current turn's response text segment. */
  id: string
  /** New text appended since the last delta with the same `id`. */
  text: string
}


export interface ThinkingDeltaEvent {
  type: 'thinking_delta'
  /** Same accumulation semantics as `text_delta` but renders inside a
   *  thinking accordion (T6.3 expands this). */
  id: string
  text: string
}


export interface PermissionRequestEvent {
  type: 'permission_request'
  /** Unique correlation id for the round-trip — `answer_permission` will
   *  carry the same id. */
  id: string
  /** Human-readable one-liner describing what needs approval. */
  prompt: string
  /** Whether this is a destructive action (drives modal vs inline UX per
   *  T6.8). Currently rendered as an amber vs destructive tint. */
  destructive: boolean
}


export interface QuestionRaisedEvent {
  type: 'question_raised'
  id: string
  /** The question asked of the user. */
  question: string
}


/**
 * One model's tokens in a turn, as the vendor reported them (owner decision 2026-10-28: no prices).
 * `input_tokens` is the NON-cached prompt, `cache_read_tokens` the cached one, `cache_creation_tokens`
 * every cache write (split into five-minute and one-hour where the vendor says so), `output_tokens` the
 * completion with the thinking inside it and `thinking_tokens` that part apart.
 */
export interface ModelTokens {
  model: string
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_creation_tokens: number
  cache_creation_five_minute_tokens: number
  cache_creation_one_hour_tokens: number
  thinking_tokens: number
}


/**
 * What a turn spent, by model. `reported: false` is a spend nobody measured — a client too old to
 * report a turn's own tokens — and never reads as zero.
 */
export interface TurnTokens {
  reported: boolean
  models: ModelTokens[]
}


export interface TurnCompleteEvent {
  type: 'turn_complete'
  /** Turn duration in milliseconds. */
  duration_ms: number
  /** What the turn spent. Absent on rows written before 2026-10-28. */
  tokens?: TurnTokens
}


export interface ErrorEvent {
  type: 'error'
  /** Error message body. */
  message: string
  /** Stable error code for programmatic handling. */
  code: string
  /** What the failed leg spent — a turn that failed still spent it. */
  tokens?: TurnTokens
}


/**
 * A non-fatal notice from the runner — the turn continues.
 *
 * These were collected into a React state array nothing ever read, so every
 * one of them was invisible: `reauth_failed`, `reauth_timeout`, `hook_failed`,
 * budget notices. A user completed a sign-in card that had actually failed and
 * the explanation ("Sign-in did not complete. Please try again.") sat
 * unrendered in the database while the chat showed a green tick (2026-08-18,
 * task 0b5ef2ec). A warning nobody renders is a warning nobody gets.
 */
export interface WarningEvent {
  type: 'warning'
  /** Human-readable notice. */
  message: string
  /** Stable code, e.g. "reauth_failed", "hook_failed". */
  code: string
}


/**
 * What became of the human's answer to a `question_raised` card.
 *
 * The card used to resolve on the POST landing, which reports delivery and not
 * success — so a refused sign-in code still collapsed the card to "signed in".
 * The runner owns the verdict and now says it, and the card shows what it says.
 */
export interface QuestionOutcomeEvent {
  type: 'question_outcome'
  /** The `question_raised` id this verdict belongs to. */
  id: string
  status: 'checking' | 'accepted' | 'rejected' | 'expired'
  /** Why — the text the person reads to know what to do differently. */
  message: string
}


/**
 * A user-typed prompt rendered in the chat stream.
 *
 * Surfaced from two sources:
 *   1. Hydration — the gateway returns `user_message` rows when we
 *      load chat history.
 *   2. Optimistic echo — `useTaskWs.sendMessage` prepends one before
 *      the live WS event stream begins so the user sees their text
 *      immediately.
 *
 * `id` is the `prompt_request_id` so we can dedupe an optimistic echo
 * against the hydrated row that comes back on a future refresh.
 */
export interface UserMessageEvent {
  type: 'user_message'
  id: string
  content: string
  attachments: string[]
  /** Type-ahead queue (sent while a turn was already streaming): true from the
   *  submit ack until this message's own turn actually dispatches (its first
   *  event arrives over the WS). Drives the "queued" badge; cleared the moment
   *  the turn starts running. Absent/false for a normal immediately-running turn. */
  queued?: boolean
}


/**
 * A message from the MENTOR session (mentor/worker dual-session, ADR-025).
 * Display-only — the mentor's text ALSO reaches the worker as a plain user
 * prompt (no marker), so this is the chat-visible annotation of the mentor's
 * supervision. `variant`:
 *   - `improved`  — the augmented prompt the mentor forwarded to the worker
 *     (rendered right after the user's message).
 *   - `note`      — a review/steering note when the worker needed correcting.
 *   - `review_ok` — the mentor reviewed the turn and approved it with no
 *     changes (a clean REVIEW_OK). Rendered as a terse approval marker so the
 *     review is visible instead of silent.
 *   - `checked`   — the mentor ran cleanly but had no extra conventions to add
 *     (e.g. a read-only / Q&A task). A compact "mentor reviewed" marker so the
 *     mentor is observably present instead of silently absent.
 *   - `retry`     — the mentor failed and is being restarted + retried. Surfaced
 *     so a transient mentor failure is never silently swallowed.
 *   - `error`     — the mentor failed after all retries; the turn is paused.
 */
/**
 * The mentor announcing work the worker waits on. Never drawn as a card: the
 * stream's activity line names who is working from the latest of these.
 */
export type MentorPhaseVariant = 'preparing' | 'triaging' | 'reviewing'

export interface MentorMessageEvent {
  type: 'mentor_message'
  id: string
  variant:
    | 'improved' | 'note' | 'review_ok' | 'checked' | 'retry' | 'error'
    | MentorPhaseVariant
  content: string
  /** When the row was said, ms since epoch; a phase's elapsed time counts from it. */
  at?: number
}


/** Discriminated union over the chat event types. Pattern-match on `.type`. */
export type ChatEvent =
  | TextDeltaEvent
  | ToolStartEvent
  | ToolResultEvent
  | PermissionRequestEvent
  | QuestionRaisedEvent
  | TurnCompleteEvent
  | ErrorEvent
  | WarningEvent
  | QuestionOutcomeEvent
  | ThinkingDeltaEvent
  | UserMessageEvent
  | MentorMessageEvent


/** Stable list of known event kinds — useful for tests / forward-compat checks. */
export const KNOWN_CHAT_EVENT_TYPES: ReadonlySet<ChatEvent['type']> = new Set([
  'text_delta',
  'tool_start',
  'tool_result',
  'permission_request',
  'question_raised',
  'question_outcome',
  'turn_complete',
  'error',
  'warning',
  'thinking_delta',
  'user_message',
  'mentor_message',
])
