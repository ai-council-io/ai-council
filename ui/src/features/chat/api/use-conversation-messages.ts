/**
 * Load + transform a conversation's persisted transcript (migration 025).
 *
 * The backend stores one row per discrete event (user_message, assistant_text,
 * tool_start/result, turn_complete, error). The chat UI renders `ChatMessage`
 * objects ({ role, content, toolCalls, attachments }), so this hook folds the
 * rows back into that shape — grouping a turn's assistant rows (by
 * `prompt_request_id`) into a single assistant bubble with paired tool calls.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useMemo, useRef } from 'react'
import { apiClient } from '@/lib/api-client'
import {
  parseStructuredQuestions,
  type StructuredQuestion,
} from '@/components/common/ask-user-question'
import type { ArtifactAttachment, Attachment, ChatMessage, ToolCallInfo } from '../types'
import { toolResultStatus } from '../lib/tool-result-status'

/** One persisted row. Mirrors `ConversationMessageOut` in the api-gateway. */
export interface ConversationMessageRow {
  id: number
  conversation_id: string
  user_id: string
  project_id: string
  prompt_request_id: string
  role: string
  kind: string
  content: string
  payload: Record<string, unknown> | null
  attachments: unknown[] | null
  seq: number
  turn_seq: number
  created_at: number
}

/** One window of the transcript, and what the window hides. */
export interface ConversationMessagesResponse {
  messages: ConversationMessageRow[]
  /** Rows older than `oldest_seq` exist. False on a delta read. */
  has_more_before: boolean
  /** `seq` of the oldest row returned — the cursor to page back with. */
  oldest_seq: number
  /** The conversation's maximum `seq` — the cursor to poll with next. */
  latest_seq: number
  /** Rows the conversation has in total, regardless of this window. */
  total_count: number
}

/**
 * What the client accumulates across reads: the rows it has been given so far,
 * plus where that window sits inside the whole conversation.
 *
 * Rows, not folded messages. A page that starts mid-turn would otherwise fold
 * into an answer with no question above it; folding the accumulated rows keeps
 * every turn whole however the pages were cut.
 */
export interface ConversationTranscript {
  rows: ConversationMessageRow[]
  hasMoreBefore: boolean
  oldestSeq: number
  latestSeq: number
  totalCount: number
}

/** Rows asked for when paging back; the first read takes the server's default. */
export const EARLIER_PAGE_SIZE = 500

function sortedBySeq(rows: ConversationMessageRow[]): ConversationMessageRow[] {
  return [...rows].sort((a, b) => a.seq - b.seq)
}

/** The first read of a conversation — a tail, with its counters. */
export function fromResponse(resp: ConversationMessagesResponse): ConversationTranscript {
  const rows = sortedBySeq(resp.messages)
  return {
    rows,
    hasMoreBefore: resp.has_more_before,
    oldestSeq: resp.oldest_seq || rows[0]?.seq || 0,
    latestSeq: resp.latest_seq || rows[rows.length - 1]?.seq || 0,
    totalCount: resp.total_count || rows.length,
  }
}

/**
 * Fold a poll's delta into what is held.
 *
 * Merged by `id`, never by `seq`. A row that arrives again must collapse onto
 * the one already rendered; matching on position would render it twice.
 * A row from BELOW the loaded window is dropped — splicing it in would show a
 * gap as if it were history — and the cursor still advances, so an idle poll
 * costs nothing and never goes backwards.
 */
export function mergeDelta(
  current: ConversationTranscript,
  resp: ConversationMessagesResponse,
): ConversationTranscript {
  const latestSeq = Math.max(current.latestSeq, resp.latest_seq || 0)
  const totalCount = Math.max(current.totalCount, resp.total_count || 0)
  if (resp.messages.length === 0) {
    return { ...current, latestSeq, totalCount }
  }
  const byId = new Map(current.rows.map((r) => [r.id, r]))
  const floor = current.rows.length > 0 ? current.oldestSeq : 0
  for (const incoming of resp.messages) {
    if (!byId.has(incoming.id) && incoming.seq < floor) continue
    byId.set(incoming.id, incoming)
  }
  const rows = sortedBySeq([...byId.values()])
  return {
    rows,
    hasMoreBefore: current.hasMoreBefore,
    oldestSeq: rows[0]?.seq ?? current.oldestSeq,
    latestSeq,
    totalCount,
  }
}

/**
 * Splice a page of older rows above what is held.
 *
 * `hasMoreBefore` comes from the RESPONSE: it is what closes the door when the
 * page reached the first row. Rows already held win over the incoming copy, so
 * a row a poll delivered while the page was in flight is not rolled back.
 */
export function prependPage(
  current: ConversationTranscript,
  resp: ConversationMessagesResponse,
): ConversationTranscript {
  const byId = new Map(resp.messages.map((r) => [r.id, r]))
  for (const held of current.rows) byId.set(held.id, held)
  const rows = sortedBySeq([...byId.values()])
  return {
    rows,
    hasMoreBefore: resp.has_more_before,
    oldestSeq: rows[0]?.seq ?? 0,
    latestSeq: Math.max(current.latestSeq, resp.latest_seq || 0),
    totalCount: Math.max(current.totalCount, resp.total_count || 0),
  }
}

/** A parked AskUserQuestion recovered from the persisted transcript, so a tab
 *  that reloaded mid-question can still surface + answer it (single source of
 *  truth — the bridge keeps the turn parked until answered). ``conversationId``
 *  is added by the caller; this carries the wire-identical id + parsed spec. */
export interface RecoveredQuestion {
  questionId: string
  questions: StructuredQuestion[]
}

/** Folded transcript plus the server-authoritative in-flight signal. */
export interface ConversationHistory {
  /** Settled turns + the in-flight turn's USER message (its assistant answer is
   *  delivered separately via {@link inFlightAssistant} so it can be shown live
   *  OR from the poll without double-rendering). */
  messages: ChatMessage[]
  /** True while the latest turn has no terminal row yet (see below). */
  inFlight: boolean
  /** The in-flight turn's answer-so-far (assistant rows only), or null if the
   *  turn hasn't produced any assistant content yet. Rendered from the live WS
   *  stream when it's adopted, else from this polled partial — so a mid-turn
   *  reload always shows the answer regardless of whether the resume re-attached. */
  inFlightAssistant: ChatMessage | null
  /** A parked AskUserQuestion the in-flight turn is blocked on, recovered from
   *  the persisted ``question`` row (no later ``question_answered`` for its id).
   *  Lets a reloaded tab re-show + answer the card; null when none is pending. */
  pendingQuestion: RecoveredQuestion | null
  /** Messages sent while a turn ran that the model has not started reading yet, oldest first. */
  queued: ChatMessage[]
}

export const conversationMessagesQueryKey = (conversationId: string) =>
  ['chat', 'conversation-messages', conversationId] as const

/** Rows whose presence as the newest row means a turn has finished. */
const TERMINAL_KINDS = new Set(['turn_complete', 'error'])

/** The folded transcript, plus which turns it has closed. */
export interface TranscriptView extends ConversationHistory {
  /** `prompt_request_id`s with a terminal row: what a live answer checks its own turn against (ADR-043 I3). */
  endedTurns: ReadonlySet<string>
}

export function viewTranscript(rows: ConversationMessageRow[]): TranscriptView {
  const endedTurns = new Set(rows.filter((r) => TERMINAL_KINDS.has(r.kind)).map((r) => r.prompt_request_id))
  return { ...foldConversationHistory(rows), endedTurns }
}

/**
 * A message the person sent while a turn was running, written down when the bridge took it
 * (claude-bridge `chat_inbox`). It stands for the message only until the model reads it: then a
 * `user_message` row under the same `prompt_request_id` takes its place where it was read.
 */
export const QUEUED_KIND = 'queued_message'

/**
 * Take the waiting messages out of the turns' rows.
 *
 * A `queued_message` whose turn has a `user_message` was read — that row speaks for it. One
 * answered only by an `error` was never read (the bridge stopped first): it becomes the user
 * message right above that error, so the person's words stay beside the reason. The rest wait.
 */
export function splitQueued(rows: ConversationMessageRow[]): {
  turnRows: ConversationMessageRow[]
  queued: ChatMessage[]
} {
  const read = new Set(rows.filter((r) => r.kind === 'user_message').map((r) => r.prompt_request_id))
  const waiting = new Map(
    rows.filter((r) => r.kind === QUEUED_KIND && !read.has(r.prompt_request_id))
      .map((r) => [r.prompt_request_id, r] as const),
  )
  const turnRows: ConversationMessageRow[] = []
  for (const r of rows) {
    if (r.kind === QUEUED_KIND) continue
    const unread = r.kind === 'error' ? waiting.get(r.prompt_request_id) : undefined
    if (unread) {
      turnRows.push({ ...unread, kind: 'user_message' })
      waiting.delete(r.prompt_request_id)
    }
    turnRows.push(r)
  }
  const asMessages = rowsToMessages([...waiting.values()].map((r) => ({ ...r, kind: 'user_message' })))
  return { turnRows, queued: asMessages.map((m) => ({ ...m, queued: true })) }
}

/**
 * The parked question the in-flight turn is blocked on, or null. A ``question``
 * row whose ``question_id`` has no later ``question_answered`` row is still
 * pending; we surface the LATEST such structured question (only one turn parks
 * at a time). A non-structured (plan/legacy) question is not surfaced here —
 * the analyst chat only answers structured questions, matching the live path.
 */
function findPendingQuestion(rows: ConversationMessageRow[]): RecoveredQuestion | null {
  const answered = new Set<string>()
  for (const r of rows) {
    if (r.kind === 'question_answered') {
      answered.add(String((r.payload ?? {}).question_id ?? ''))
    }
  }
  for (let i = rows.length - 1; i >= 0; i--) {
    const r = rows[i]
    if (r.kind !== 'question') continue
    const p = r.payload ?? {}
    const qid = String(p.question_id ?? '')
    if (!qid || answered.has(qid)) continue
    const questions = parseStructuredQuestions(String(p.question ?? ''))
    return questions ? { questionId: qid, questions } : null
  }
  return null
}

/**
 * The latest persisted turn is in-flight iff the conversation's NEWEST row is
 * not a terminal (`turn_complete`/`error`) row. This is the single, server-
 * authoritative completion oracle (contract I3) — the SAME signal the backend
 * uses to refuse a mid-turn share (`fork_conversation`). With incremental
 * persistence the newest row is `assistant_text`/`tool_*`/`user_message` while
 * a turn streams, and flips to `turn_complete` when it finishes. Empty history
 * is not in-flight.
 */
export function isLatestTurnInFlight(rows: ConversationMessageRow[]): boolean {
  // A waiting message is not a turn: the turn is decided by the newest row of a turn.
  for (let i = rows.length - 1; i >= 0; i--) {
    if (rows[i].kind !== QUEUED_KIND) return !TERMINAL_KINDS.has(rows[i].kind)
  }
  return false
}

/**
 * Fold rows into the settled transcript + the in-flight signal + the in-flight
 * turn's partial answer.
 *
 * ``messages`` is everything EXCEPT the in-flight turn's assistant rows — its
 * USER message stays, so the question is always visible. The in-flight answer
 * (assistant rows only) is returned in ``inFlightAssistant`` so ChatPage can
 * render it from the live WS stream when adopted, OR from this polled partial
 * otherwise — either way the answer-so-far is visible on a mid-turn reload, and
 * there is never a double-render (the assistant is rendered from exactly one of
 * the two sources). All persisted rows are derived from server state, so what
 * is completed vs in-flight is always known.
 */
export function foldConversationHistory(
  allRows: ConversationMessageRow[],
): ConversationHistory {
  const { turnRows: rows, queued } = splitQueued(allRows)
  if (!isLatestTurnInFlight(rows)) {
    return {
      messages: rowsToMessages(rows),
      inFlight: false,
      inFlightAssistant: null,
      pendingQuestion: null,
      queued,
    }
  }
  const prid = rows[rows.length - 1].prompt_request_id
  const settled = rows.filter(
    (r) => r.prompt_request_id !== prid || r.kind === 'user_message',
  )
  const answerRows = rows.filter(
    (r) => r.prompt_request_id === prid && r.kind !== 'user_message',
  )
  const folded = rowsToMessages(answerRows)
  return {
    messages: rowsToMessages(settled),
    inFlight: true,
    inFlightAssistant: folded[folded.length - 1] ?? null,
    pendingQuestion: findPendingQuestion(answerRows),
    queued,
  }
}

/**
 * Persisted attachments are lightweight descriptors (no base64 payload —
 * the bytes aren't stored), so history renders them as file chips.
 */
function rowAttachmentsToChips(att: unknown[] | null): Attachment[] | undefined {
  if (!att || !Array.isArray(att) || att.length === 0) return undefined
  // User-upload descriptors only — agent artifacts ({kind:"artifact"}) are
  // pulled out separately by ``rowArtifacts`` and rendered as download chips.
  const chips = att
    .map((a) => (a ?? {}) as Record<string, unknown>)
    .filter((o) => o.kind !== 'artifact')
    .map((o) => ({
      type: 'file' as const,
      data: '',
      mimeType: String(o.mime_type ?? ''),
      name: String(o.name ?? 'attachment'),
      size: Number(o.size ?? 0),
    }))
  return chips.length ? chips : undefined
}

/** Extract agent-produced artifact descriptors from a row's attachments. */
function rowArtifacts(att: unknown[] | null): ArtifactAttachment[] | undefined {
  if (!att || !Array.isArray(att) || att.length === 0) return undefined
  const arts = att
    .map((a) => (a ?? {}) as Record<string, unknown>)
    .filter((o) => o.kind === 'artifact' && typeof o.artifact_id === 'string')
    .map((o) => ({
      artifactId: String(o.artifact_id),
      filename: String(o.filename ?? 'download'),
      mimeType: String(o.mime_type ?? ''),
      size: Number(o.size ?? 0),
    }))
  return arts.length ? arts : undefined
}

/**
 * Join two persisted assistant-text segments without gluing them together.
 *
 * The bridge writes one row per text block (it flushes the buffer before each
 * tool call), so two rows are two thoughts — a preamble and the answer, or two
 * paragraphs of one answer. Concatenating them raw produced "…tools.The
 * answer:"; a blank line is what the model meant. A segment that already ends
 * or begins with whitespace is joined as written — there the writer has
 * provided the separation itself.
 */
function joinTextSegments(current: string, next: string): string {
  if (!current) return next
  if (!next) return current
  return /[\s]$/.test(current) || /^\s/.test(next)
    ? current + next
    : `${current}\n\n${next}`
}

/** Fold persisted rows (chronological) into renderable chat messages. */
/** A call with its result, from a persisted `tool_result` row and the `tool_start` before it, if any. */
function settledCall(id: string, started: ToolCallInfo | undefined, p: Record<string, unknown>): ToolCallInfo {
  const isError = Boolean(p.is_error)
  const result = String(p.content ?? '')
  return {
    id,
    tool: started?.tool ?? '',
    input: started?.input ?? {},
    result,
    isError,
    status: toolResultStatus(isError, result),
  }
}

export function rowsToMessages(rows: ConversationMessageRow[]): ChatMessage[] {
  const out: ChatMessage[] = []
  let current: { prid: string; msg: ChatMessage; tools: Map<string, ToolCallInfo> } | null = null

  const flush = () => {
    if (!current) return
    const tools = [...current.tools.values()]
    if (tools.length > 0) current.msg.toolCalls = tools
    const hasArtifacts = (current.msg.artifacts?.length ?? 0) > 0
    const hasActivity = (current.msg.activity?.length ?? 0) > 0
    if (current.msg.content || tools.length > 0 || hasArtifacts || hasActivity) {
      out.push(current.msg)
    }
    current = null
  }

  for (const r of rows) {
    if (r.kind === 'user_message') {
      flush()
      out.push({
        role: 'user',
        content: r.content,
        rowId: r.id,
        // The turn this message opened. It is how the live store knows its
        // optimistic echo has been persisted — see mergeHistoryWithPendingSends.
        promptRequestId: r.prompt_request_id,
        attachments: rowAttachmentsToChips(r.attachments),
      })
      continue
    }
    if (r.kind === 'error') {
      flush()
      out.push({
        role: 'assistant',
        content: r.content || 'Error',
        promptRequestId: r.prompt_request_id,
        rowId: r.id,
      })
      continue
    }
    // assistant-side rows accumulate into one bubble per prompt_request_id
    if (!current || current.prid !== r.prompt_request_id) {
      flush()
      current = {
        prid: r.prompt_request_id,
        msg: {
          role: 'assistant', content: '',
          promptRequestId: r.prompt_request_id, rowId: r.id,
        },
        tools: new Map(),
      }
    }
    const p = r.payload ?? {}
    if (r.kind === 'assistant_text') {
      if (p.interim === true) {
        // Text the model said before carrying on with its work. It is not part
        // of the answer: keep it beside the tool calls, never in the body.
        if (r.content) {
          current.msg.activity = [...(current.msg.activity ?? []), r.content]
        }
      } else {
        current.msg.content = joinTextSegments(current.msg.content, r.content)
      }
      // The harvester persists produced downloads as an assistant_text row
      // carrying {kind:"artifact"} attachments (empty content) before
      // turn_complete — fold them onto this turn's bubble.
      const arts = rowArtifacts(r.attachments)
      if (arts) current.msg.artifacts = [...(current.msg.artifacts ?? []), ...arts]
    } else if (r.kind === 'tool_start') {
      const id = String(p.tool_use_id ?? '')
      current.tools.set(id, {
        id,
        tool: String(p.tool ?? ''),
        input: (p.input as Record<string, unknown>) ?? {},
        status: 'running',
      })
    } else if (r.kind === 'tool_result') {
      const id = String(p.tool_use_id ?? '')
      current.tools.set(id, settledCall(id, current.tools.get(id), p))
    } else if (r.kind === 'turn_complete') {
      const model = p.model
      if (typeof model === 'string' && model) current.msg.model = model
    }
  }
  flush()
  return out
}

/** Load a conversation's transcript (folded) + its in-flight signal. */
export interface ConversationMessagesView {
  /** The folded transcript — what the chat renders. */
  data: TranscriptView | undefined
  /** Rows older than the window exist; the reader has not reached the start. */
  hasMoreBefore: boolean
  /** Rows the conversation has in total, and how many are loaded here. */
  totalCount: number
  loadedCount: number
  /** Pull one more page of older rows into the window. */
  loadEarlier: () => Promise<void>
}

async function fetchWindow(
  conversationId: string, params: Record<string, number>,
): Promise<ConversationMessagesResponse> {
  const resp = await apiClient.get<ConversationMessagesResponse>(
    `/conversations/${encodeURIComponent(conversationId)}/messages`,
    { params },
  )
  return resp.data
}

export function useConversationMessages(
  conversationId: string | undefined,
): ConversationMessagesView {
  const queryClient = useQueryClient()
  const loadingEarlier = useRef(false)
  // Memoised: `loadEarlier` closes over it, and a key rebuilt every render
  // would hand the component a new callback on every render too.
  const key = useMemo(
    () => (conversationId
      ? conversationMessagesQueryKey(conversationId)
      : (['chat', 'conversation-messages', ''] as const)),
    [conversationId],
  )

  const query = useQuery<ConversationTranscript>({
    queryKey: key,
    queryFn: async () => {
      if (!conversationId) throw new Error('conversationId is required')
      const cached = queryClient.getQueryData<ConversationTranscript>(key)
      // First read of this conversation is a tail; every read after it asks
      // only for what arrived since — the transcript is append-only, so the
      // poll costs what the turn produced instead of the whole history.
      if (!cached || cached.rows.length === 0) {
        return fromResponse(await fetchWindow(conversationId, {}))
      }
      return mergeDelta(
        cached, await fetchWindow(conversationId, { since_seq: cached.latestSeq }),
      )
    },
    enabled: Boolean(conversationId),
    staleTime: 5_000,
    refetchOnMount: 'always',
    refetchOnWindowFocus: false,
    // ALWAYS poll while the conversation is open — fast (1s) while a turn is
    // in flight so the streaming answer + completion surface, slow (4s) when
    // idle so a turn started in ANOTHER tab/socket is picked up (fan-out).
    // The persisted transcript is the single source of truth; this is how every
    // viewer stays current regardless of which socket owns the live stream.
    refetchInterval: (q) => (
      isLatestTurnInFlight(q.state.data?.rows ?? []) ? 1000 : 4000
    ),
    // Keep polling even when the tab is hidden/backgrounded. The terminal
    // turn_complete row can land AFTER the WS turn_complete frame (e.g. the
    // bridge harvests agent-produced download artifacts before persisting the
    // terminal row), so the one-shot poll the WS handler forces may still see
    // an in-flight turn; only the interval poll catches the settle. Without
    // this, a hidden tab freezes on the streaming spinner until reload — and
    // the fan-out promise above (a backgrounded tab picking up another tab's
    // turn) silently doesn't hold.
    refetchIntervalInBackground: true,
  })

  const transcript = query.data
  const history = useMemo(
    () => (transcript ? viewTranscript(transcript.rows) : undefined),
    [transcript],
  )

  const loadEarlier = useCallback(async () => {
    if (!conversationId || loadingEarlier.current) return
    const cached = queryClient.getQueryData<ConversationTranscript>(key)
    if (!cached?.hasMoreBefore) return
    loadingEarlier.current = true
    try {
      const resp = await fetchWindow(conversationId, {
        before_seq: cached.oldestSeq, limit: EARLIER_PAGE_SIZE,
      })
      // Re-read the cache: a poll may have landed while the page was in
      // flight, and prepending onto the stale copy would roll its rows back.
      const latest = queryClient.getQueryData<ConversationTranscript>(key) ?? cached
      queryClient.setQueryData(key, prependPage(latest, resp))
    } finally {
      loadingEarlier.current = false
    }
  }, [conversationId, queryClient, key])

  return {
    data: history,
    hasMoreBefore: transcript?.hasMoreBefore ?? false,
    totalCount: transcript?.totalCount ?? 0,
    loadedCount: transcript?.rows.length ?? 0,
    loadEarlier,
  }
}
