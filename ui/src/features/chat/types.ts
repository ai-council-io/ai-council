/**
 * Chat message types for Claude Code bridge integration.
 */

export interface ToolCallInfo {
  id: string
  tool: string
  input: Record<string, unknown>
  result?: string
  /** What the client reported. True also for a Council notice — read `status` to tell them apart. */
  isError?: boolean
  /**
   * `council-notice` — an AI Council hook held the call back to hand the agent project guidance;
   * the tool did not run and the agent sends it again (`lib/tool-result-status.ts`).
   */
  status: 'running' | 'completed' | 'error' | 'council-notice'
}

export const IMAGE_MIME_TYPES = new Set([
  'image/png',
  'image/jpeg',
  'image/gif',
  'image/webp',
  'image/svg+xml',
])

export const MAX_ATTACHMENTS = 20
export const MAX_SINGLE_FILE_BYTES = 20 * 1024 * 1024   // 20 MB
export const MAX_TOTAL_BYTES = 50 * 1024 * 1024          // 50 MB

export interface Attachment {
  type: 'image' | 'file'
  data: string       // base64 without data: prefix
  mimeType: string
  name: string
  size: number       // bytes
}

export function isImageAttachment(a: Attachment): boolean {
  return a.type === 'image'
}

/**
 * A file the read-only AI Chat agent produced (article / analysis / report)
 * and stored as a downloadable conversation artifact. Unlike {@link Attachment}
 * (user uploads, carrying inline base64), the bytes are NOT inlined — they are
 * fetched on demand from the owner-authenticated download endpoint by id.
 */
export interface ArtifactAttachment {
  artifactId: string
  filename: string
  mimeType: string
  size: number
}

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  /**
   * The turn this message belongs to. Persisted rows carry it (one id per
   * turn); an optimistic echo gets it from the bridge's ack. It is what lets
   * the poll tell a message the server already has from one it has not taken
   * yet — lengths cannot, because the server serves a WINDOW of the
   * transcript and the window shortens as the conversation grows.
   */
  promptRequestId?: string
  /** An optimistic echo the server has not been seen to persist yet. The only
   *  thing the live store may hold that the transcript does not. */
  pendingSend?: boolean
  /** Sent while a turn ran, taken by the bridge, and not yet read by the model:
   *  it renders below the running answer, not above it. */
  queued?: boolean
  /**
   * A piece of a live answer kept on screen until the transcript holds the
   * user message `heldUntil` — the message the turn moved on to, which the
   * bridge writes only after this piece (see `live-segment.ts`).
   */
  heldUntil?: string
  /**
   * The persisted row this bubble was folded from — its identity in the list.
   * Keying the list by array index instead moves a bubble's own state (an
   * expanded tool block, a "Copied!") onto a different message the moment a
   * page of older rows is prepended and every index shifts.
   */
  rowId?: number
  model?: string | null
  toolCalls?: ToolCallInfo[]
  /**
   * Interim assistant text emitted BEFORE a tool call — the model thinking
   * aloud ("I'll start with the knowledge base", "now checking the config").
   * It is activity, not the answer: the bubble shows it beside the tool calls
   * and never inside the reply body (see `rowsToMessages`).
   */
  activity?: string[]
  attachments?: Attachment[]
  /** Agent-produced downloadable files (assistant messages only). */
  artifacts?: ArtifactAttachment[]
}
