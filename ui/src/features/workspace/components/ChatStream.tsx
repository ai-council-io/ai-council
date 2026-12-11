import { useCallback, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import type { QuestionResolution, TurnPhase } from '../stores/chat-store'
import { AlertTriangle, ArrowDown, Check, CornerUpLeft, ExternalLink, GraduationCap, HelpCircle, KeyRound, LogIn, MessageCircle, MessageSquare, Send, Shield, X } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import type {
  ChatEvent,
  ErrorEvent,
  MentorMessageEvent,
  PermissionRequestEvent,
  QuestionRaisedEvent,
  TextDeltaEvent,
  TurnCompleteEvent,
  UserMessageEvent,
  WarningEvent as ChatWarningEvent,
} from '../types/chat-events'
import { REAUTH_CODE_HINT, checkReauthCode } from '../lib/reauth-code'
import { visibleEvents } from '../lib/visible-events'
import { deriveTurnActivity } from '../lib/turn-activity'
import { TurnActivityRow } from './TurnActivityRow'
import { MentorCardBody, PlanDisclosure } from './MentorCardParts'
import { groupChatEvents, type RenderItem } from '../lib/group-chat-events'
import { splitIntoTurns, type ChatTurn } from '../lib/split-into-turns'
import { ThinkingAccordion } from './ThinkingAccordion'
import { ToolCallRow } from './ToolCallRow'
import { TokenBreakdownModal } from './TokenBreakdownModal'
import { Markdown } from '@/components/common/Markdown'
import { AskUserQuestionCard } from '@/components/common/AskUserQuestionCard'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import type { TaskTokenSummary } from '@/types/api'
import { CAP_KINDS, KIND_LABELS, formatTokenCount, kindTotals } from '../lib/token-format'
import { computeBudgetStatus, type BudgetStatus } from '../lib/budget-status'


// --------------------------------------------------------------------------- #
// ChatStream — typed event renderer for the workspace TaskDetailPage left    #
// pane (T6.2, P6, ADR-025). Pure presentation; state lives in a future       #
// bridge-events store (T6.7+).                                                #
//                                                                             #
// Scope: eight event kinds, each with a distinct visual treatment.           #
// NOT shipped here: thinking-accordion (T6.3), rich tool pill details        #
// (T6.4), permission-flow wiring (T6.8), real bridge stream (T6.7).         #
// --------------------------------------------------------------------------- #


/** Per-id resolution map for permission_request events (T6.8). Caller
 *  flips an entry to 'allow' or 'deny' after a successful round-trip
 *  with the bridge — UI then renders the resolved badge instead of
 *  the action buttons. */
export type PermissionResolutions = Record<string, 'allow' | 'deny'>


/** Per-id resolution map for question_raised events (T6.8). Value carries the
 *  user's answer AND what the runner made of it — a card that only knows the
 *  answer was delivered cannot tell a person it was refused. */
export type QuestionResolutions = Record<string, QuestionResolution>


export interface ChatStreamProps {
  events: ChatEvent[]
  /** Drives the pulse dot in the header strip. Caller responsible for
   *  flipping on during turns and off on turn_complete. */
  isStreaming?: boolean
  /** Explicit turn lifecycle. The "agent working" dots show ONLY for
   *  `'running'` — never `'awaiting'` (worker is waiting on the user) — which
   *  removes the spurious spinner on a parked question. Defaults from
   *  `isStreaming` for back-compat when not provided. */
  turnPhase?: TurnPhase
  /** Whether the active turn's runner ACTUALLY started (a `session_started`,
   *  or output only a started runner produces). `false` with a `running` phase
   *  means the message is accepted and queued, not being worked on — and the
   *  indicator must say so rather than bounce dots at it. Undefined keeps the
   *  old behaviour for callers that do not know. */
  turnStarted?: boolean
  /** Optional callback when user clicks a diff-summary card (T6.4 Edit-
   *  class tool result). T6.5 will wire this to focus the diff pane on
   *  the affected files; T6.4 callers can ignore. */
  onJumpToDiff?: (toolCallId: string) => void
  /** T6.8 — fired when user resolves a permission_request via Approve
   *  or Deny. Caller is responsible for forwarding to the bridge as an
   *  `answer_permission` message and updating `permissionResolutions`. */
  onAnswerPermission?: (requestId: string, decision: 'allow' | 'deny') => void
  /** T6.8 — fired when user submits a reply to a question_raised. */
  onAnswerQuestion?: (questionId: string, answer: string) => void
  /** T6.8 — resolved permission_request decisions keyed by event id. */
  permissionResolutions?: PermissionResolutions
  /** T6.8 — submitted answers keyed by question_id. */
  questionResolutions?: QuestionResolutions
  /** What every turn of the task spent, and its token limits — the figures the gateway's budget
   *  gate judges by (`use-task-token-summary`). Drives the header readout and the limit banner. */
  tokenSummary?: TaskTokenSummary
  /** Whether the transcript continues above what is loaded. Drives both the
   *  boundary marker and the automatic page-back on scroll-up. */
  hasMoreBefore?: boolean
  /** Rows the task has in total. Shown against the loaded count so the size of
   *  the history is visible without scrolling to find out. */
  totalCount?: number
  /** Load one page of OLDER rows. Fired automatically when the reader reaches
   *  the top; the button is the fallback when that never triggers. */
  onLoadEarlier?: () => void
}


//: Turns kept expanded at the bottom of a long transcript. Two is what a
//: reader needs to see without asking: what is happening now, and what it
//: followed from.
const EXPANDED_TAIL_TURNS = 2
//: Below this many turns, collapsing hides more than it helps — the whole
//: conversation already fits the eye.
const COLLAPSE_FROM_TURNS = 4


/**
 * One earlier turn, as a single line.
 *
 * A long task read as a flat stream is unreadable: hundreds of tool rows with
 * the four sentences a person actually wrote scattered among them. Collapsed,
 * the transcript becomes what it always was — a list of asks and how each one
 * ended — and the machinery is one click away rather than in the way.
 *
 * The ask is always shown. A collapsed row that hid WHAT was asked would be
 * the same silence as a window that hid the opening messages.
 */
function CollapsedTurn({ turn, onExpand }: { turn: ChatTurn; onExpand: () => void }) {
  const ask = turn.ask.trim().split('\n')[0] || 'earlier activity'
  const outcomeLabel =
    turn.outcome === 'error' ? 'failed'
    : turn.outcome === 'turn_complete' ? 'done'
    : 'unfinished'
  return (
    <button
      type="button"
      onClick={onExpand}
      data-testid="chat-turn-collapsed"
      className="w-full px-3 py-2 flex items-center gap-3 text-left hover:bg-muted/40 transition-colors"
    >
      <CornerUpLeft className="h-3 w-3 shrink-0 text-muted-foreground/40" />
      <span className="flex-1 truncate text-xs text-foreground/70">{ask}</span>
      <span className="shrink-0 text-xs text-muted-foreground">
        {turn.items.length} steps · {outcomeLabel}
      </span>
    </button>
  )
}


/**
 * The top of the loaded transcript: what is above, and how to get there.
 *
 * Truncation used to be invisible. A task with 684 rows rendered 500 and began
 * mid-sentence at a raw tool result — no marker, no control, nothing saying the
 * opening messages existed. Someone reading that chat could not tell it was a
 * window, which is why nobody noticed the task had been given the wrong plan.
 *
 * Once the whole transcript is loaded this says so and stops offering to load
 * more, so "the beginning" is a fact the reader can see rather than infer from
 * the scrollbar refusing to move.
 */
function HistoryBoundary({
  hasMoreBefore,
  loadedCount,
  totalCount,
  onLoadEarlier,
}: {
  hasMoreBefore: boolean
  loadedCount: number
  totalCount: number
  onLoadEarlier: () => void
}) {
  if (!hasMoreBefore) {
    if (loadedCount === 0) return null
    return (
      <div
        data-testid="chat-history-start"
        className="px-3 py-2 text-center text-xs text-muted-foreground"
      >
        Start of task
      </div>
    )
  }
  const hidden = Math.max(0, totalCount - loadedCount)
  return (
    <div
      data-testid="chat-history-more"
      className="px-3 py-2 flex items-center justify-center gap-3"
    >
      <button
        type="button"
        onClick={onLoadEarlier}
        className="text-xs font-medium text-muted-foreground underline-offset-4 transition-colors hover:text-foreground hover:underline"
      >
        Load earlier messages
      </button>
      {totalCount > 0 ? (
        <span
          data-testid="chat-history-count"
          className="text-xs tabular-nums text-muted-foreground/70"
        >
          {loadedCount} of {totalCount}
          {hidden > 0 ? ` · ${hidden} earlier` : ''}
        </span>
      ) : null}
    </div>
  )
}


export function ChatStream({
  events,
  isStreaming = false,
  turnPhase,
  turnStarted,
  onJumpToDiff,
  onAnswerPermission,
  onAnswerQuestion,
  permissionResolutions,
  questionResolutions,
  hasMoreBefore = false,
  totalCount = 0,
  onLoadEarlier,
  tokenSummary,
}: ChatStreamProps) {
  // Memoized on the events reference (stable from the store) so grouping and
  // the list keys don't churn on unrelated re-renders (typing in the composer).
  const knownEvents = useMemo(() => visibleEvents(events), [events])
  const items = useMemo(() => groupChatEvents(knownEvents), [knownEvents])
  const turns = useMemo(() => splitIntoTurns(items), [items])

  // Which earlier turns the reader has opened. Keyed by turn key rather than
  // index so an arriving turn (or a page of older ones spliced in front) does
  // not silently re-collapse something they opened.
  const [expandedTurns, setExpandedTurns] = useState<ReadonlySet<string>>(
    () => new Set(),
  )
  const expandTurn = useCallback((key: string) => {
    setExpandedTurns((prev) => new Set(prev).add(key))
  }, [])
  const collapsedTurnKeys = useMemo(() => {
    if (turns.length < COLLAPSE_FROM_TURNS) return new Set<string>()
    const keys = new Set<string>()
    for (const turn of turns.slice(0, -EXPANDED_TAIL_TURNS)) {
      // An unfinished turn is never collapsed: it is either still running or
      // parked on a question, and both need to stay in front of the reader.
      if (turn.outcome && !expandedTurns.has(turn.key)) keys.add(turn.key)
    }
    return keys
  }, [turns, expandedTurns])
  const lastIndex = items.length - 1

  // Who is working on the running turn, at the bottom of the stream where the
  // reader is looking. Only while the turn RUNS — never on a parked question —
  // and not under an in-flight tool, whose own pill already pulses.
  const lastItem = lastIndex >= 0 ? items[lastIndex] : undefined
  const lastIsInflightTool =
    lastItem?.kind === 'tool-call' && lastItem.result === undefined
  const isRunning = turnPhase !== undefined ? turnPhase === 'running' : isStreaming
  const activity = useMemo(
    () => deriveTurnActivity(events, isRunning && !lastIsInflightTool, turnStarted !== false),
    [events, isRunning, lastIsInflightTool, turnStarted],
  )

  // Sticky-bottom behaviour: auto-scroll to the latest content unless the
  // user has scrolled up to read history. The content <ul> is conditional
  // (only renders when items exist), so a callback ref attaches the
  // ResizeObserver the instant it mounts — a useEffect with empty deps
  // would run before any events arrived and observe nothing.
  const scrollRef = useRef<HTMLDivElement>(null)
  const stickToBottomRef = useRef(true)
  const observerRef = useRef<ResizeObserver | null>(null)
  const [showJumpButton, setShowJumpButton] = useState(false)

  // Page-back anchoring. Prepending rows grows the scroll content ABOVE the
  // reader, so without compensation the line they were reading jumps down by
  // the height of whatever just arrived — and an auto-triggered load makes the
  // list lurch under their hands with nothing they did to explain it. Capture
  // the height before the rows land, restore the offset after.
  const anchorRef = useRef<number | null>(null)

  const requestEarlier = useCallback(() => {
    const el = scrollRef.current
    if (!el || anchorRef.current !== null) return
    anchorRef.current = el.scrollHeight - el.scrollTop
    onLoadEarlier?.()
  }, [onLoadEarlier])

  useLayoutEffect(() => {
    const el = scrollRef.current
    const anchor = anchorRef.current
    if (!el || anchor === null) return
    // Only settle once the content actually grew; a re-render that added
    // nothing must not release the anchor, or the next growth lands unanchored.
    if (el.scrollHeight <= anchor) return
    el.scrollTop = el.scrollHeight - anchor
    anchorRef.current = null
  }, [events.length])

  const updateStickiness = () => {
    const el = scrollRef.current
    if (!el) return
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight
    const atBottom = distance < 80
    stickToBottomRef.current = atBottom
    setShowJumpButton(!atBottom)
    // Reaching the top asks for more, with no click. Reading backwards through
    // a long task should feel like scrolling, not like operating a paginator.
    if (hasMoreBefore && el.scrollTop < 120) requestEarlier()
  }

  const contentRefCallback = useCallback((node: HTMLUListElement | null) => {
    observerRef.current?.disconnect()
    observerRef.current = null
    if (!node || typeof ResizeObserver === 'undefined') return
    observerRef.current = new ResizeObserver(() => {
      const el = scrollRef.current
      if (el && stickToBottomRef.current) {
        el.scrollTop = el.scrollHeight
      }
    })
    observerRef.current.observe(node)
  }, [])

  const jumpToBottom = () => {
    const el = scrollRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
    stickToBottomRef.current = true
    setShowJumpButton(false)
  }

  // The turn whose token breakdown is open (null = closed).
  const [tokenTurn, setTokenTurn] = useState<TurnCompleteEvent | null>(null)
  const budget = computeBudgetStatus(tokenSummary)

  return (
    <div className="h-full flex flex-col overflow-hidden">
      <ChatStreamHeader isStreaming={isStreaming} summary={tokenSummary} budget={budget} />
      {budget.level === 'exceeded' ? <TokenLimitBanner budget={budget} /> : null}

      {/* Body — scrollable event list. */}
      <div className="relative flex-1 min-h-0">
        <div
          ref={scrollRef}
          onScroll={updateStickiness}
          data-testid="chat-stream-scroll"
          className="h-full overflow-y-auto"
        >
          {items.length === 0 && !isStreaming ? (
            <EmptyState />
          ) : (
            <ul ref={contentRefCallback} className="divide-y divide-border/40">
              <li>
                <HistoryBoundary
                  hasMoreBefore={hasMoreBefore}
                  loadedCount={items.length}
                  totalCount={totalCount}
                  onLoadEarlier={requestEarlier}
                />
              </li>
              {turns.map((turn, turnIdx) =>
                collapsedTurnKeys.has(turn.key) ? (
                  <li key={turn.key}>
                    <CollapsedTurn
                      turn={turn}
                      onExpand={() => expandTurn(turn.key)}
                    />
                  </li>
                ) : (
                  turn.items.map((item, idx) => (
                    <li key={item.key}>
                      <RenderItemRow
                        item={item}
                        isLatest={
                          turnIdx === turns.length - 1
                          && idx === turn.items.length - 1
                        }
                        isStreaming={isStreaming}
                        onJumpToDiff={onJumpToDiff}
                        onAnswerPermission={onAnswerPermission}
                        onAnswerQuestion={onAnswerQuestion}
                        permissionResolutions={permissionResolutions}
                        questionResolutions={questionResolutions}
                        onShowTokens={setTokenTurn}
                      />
                    </li>
                  ))
                ),
              )}
              {activity ? (
                <li key="__turn_activity__">
                  <TurnActivityRow activity={activity} />
                </li>
              ) : null}
            </ul>
          )}
        </div>
        {showJumpButton ? (
          <button
            type="button"
            onClick={jumpToBottom}
            data-testid="chat-stream-jump-bottom"
            className={cn(
              'absolute bottom-3 right-3 z-10',
              'inline-flex items-center gap-1 rounded-full px-3 py-1',
              'border bg-background/95 shadow-sm backdrop-blur',
              'text-xs font-medium text-muted-foreground',
              'transition-colors hover:text-foreground',
            )}
          >
            <ArrowDown aria-hidden="true" className="h-3.5 w-3.5" />
            Latest
          </button>
        ) : null}
      </div>

      {/* A turn's tokens by model and kind, opened from its footer. */}
      <TokenBreakdownModal event={tokenTurn} onClose={() => setTokenTurn(null)} />
    </div>
  )
}


// --------------------------------------------------------------------------- #
// RenderItem dispatcher — chooses ThinkingAccordion for thinking-group items #
// or the existing per-event row for everything else.                          #
// --------------------------------------------------------------------------- #


function RenderItemRow({
  item,
  isLatest,
  isStreaming,
  onJumpToDiff,
  onAnswerPermission,
  onAnswerQuestion,
  permissionResolutions,
  questionResolutions,
  onShowTokens,
}: {
  item: RenderItem
  isLatest: boolean
  isStreaming: boolean
  onJumpToDiff?: (toolCallId: string) => void
  onAnswerPermission?: (requestId: string, decision: 'allow' | 'deny') => void
  onAnswerQuestion?: (questionId: string, answer: string) => void
  permissionResolutions?: PermissionResolutions
  questionResolutions?: QuestionResolutions
  onShowTokens?: (event: TurnCompleteEvent) => void
}) {
  if (item.kind === 'text-group') {
    return <TextGroupRow events={item.events} />
  }
  if (item.kind === 'thinking-group') {
    return (
      <ThinkingAccordion
        events={item.events}
        isLatest={isLatest}
        isStreaming={isStreaming}
      />
    )
  }
  if (item.kind === 'tool-call') {
    return (
      <ToolCallRow
        start={item.start}
        result={item.result}
        onJumpToDiff={onJumpToDiff}
      />
    )
  }
  // Forward T6.8 callbacks + resolution maps for the two interactive
  // event kinds. Other event kinds just need `event`.
  if (item.event.type === 'permission_request') {
    return (
      <PermissionRequestRow
        event={item.event}
        resolution={permissionResolutions?.[item.event.id]}
        onAnswer={onAnswerPermission}
      />
    )
  }
  if (item.event.type === 'question_raised') {
    return (
      <QuestionRaisedRow
        event={item.event}
        resolution={questionResolutions?.[item.event.id]}
        onAnswer={onAnswerQuestion}
      />
    )
  }
  return <EventRow event={item.event} onShowTokens={onShowTokens} />
}


// --------------------------------------------------------------------------- #
// Event dispatcher — one switch on .type, one renderer per kind. The         #
// `thinking_delta` case is rendered inside ThinkingAccordion at the          #
// RenderItemRow level (T6.3); the case here is theoretically unreachable    #
// but the union exhaustiveness check still requires it — fall through to    #
// a plain inline render so a stray ungrouped delta doesn't blank the row.   #
// --------------------------------------------------------------------------- #


function EventRow({
  event,
  onShowTokens,
}: {
  event: ChatEvent
  onShowTokens?: (event: TurnCompleteEvent) => void
}) {
  switch (event.type) {
    case 'user_message':
      return <UserMessageRow event={event} />
    case 'mentor_message':
      return <MentorMessageRow event={event} />
    case 'text_delta':
      return <TextDeltaRow event={event} />
    case 'permission_request':
      // Routed through RenderItemRow above when callbacks are needed.
      // Defensive fallback: render with no actions.
      return <PermissionRequestRow event={event} />
    case 'question_raised':
      return <QuestionRaisedRow event={event} />
    case 'turn_complete':
      return <TurnCompleteRow event={event} onShowTokens={onShowTokens} />
    case 'error':
      return <ErrorRow event={event} />
    case 'warning':
      return <WarningRow event={event} />
    case 'question_outcome':
      // A verdict on a card, not a row of its own — the card renders it.
      return null
    // tool_start / tool_result / thinking_delta are routed to their
    // dedicated render items by `groupChatEvents`. Hitting these
    // branches means the helper missed — fall back to a defensive
    // single-line render so a stray ungrouped event doesn't blank out.
    case 'tool_start':
      return (
        <div
          data-event-type="tool_start"
          data-event-id={event.id}
          data-testid={`event-${event.id}`}
          className="px-4 py-2 font-mono text-xs text-amber-700 dark:text-amber-400"
        >
          {event.tool}
        </div>
      )
    case 'tool_result':
      return (
        <div
          data-event-type="tool_result"
          data-event-id={event.id}
          data-testid={`event-${event.id}`}
          className={cn(
            'px-4 py-2 font-mono text-xs',
            event.isError && !event.councilNotice ? 'text-destructive' : 'text-muted-foreground',
          )}
        >
          {event.content.split('\n').length} lines
        </div>
      )
    case 'thinking_delta':
      return (
        <div
          data-event-type="thinking_delta"
          data-event-id={event.id}
          data-testid={`event-${event.id}`}
          className="px-4 py-3 italic text-sm text-muted-foreground"
        >
          {event.text}
        </div>
      )
  }
}


// --------------------------------------------------------------------------- #
// text_delta — body prose, no chrome.  Consecutive deltas render as a       #
// single block (joined by groupChatEvents) so the underlying stream-json    #
// fragment boundaries don't introduce visible mid-paragraph line breaks.    #
// --------------------------------------------------------------------------- #


function UserMessageRow({ event }: { event: UserMessageEvent }) {
  // Right-aligned bubble so the user side reads visually distinct from
  // the agent's left-aligned stream of text/tool/permission rows.
  // Type-ahead: a `queued` message was typed while a turn was still running —
  // it's enqueued server-side and runs at the next turn boundary. Mark it amber
  // + dashed ("queued · runs next") until its own turn dispatches, at which point
  // use-task-ws clears the flag and it renders as a normal sent message.
  const queued = event.queued === true
  return (
    <div
      data-event-type="user_message"
      data-event-id={event.id}
      data-testid={`event-${event.id}`}
      data-queued={queued ? 'true' : undefined}
      className="px-4 py-3 flex flex-col items-end gap-1"
    >
      {queued ? (
        <span
          data-testid="user-message-queued-badge"
          className="text-xs font-medium text-amber-700 dark:text-amber-400"
        >
          Queued — runs next
        </span>
      ) : null}
      <div
        className={cn(
          'min-w-0 max-w-[85%] rounded-lg px-3 py-2 text-sm text-foreground whitespace-pre-wrap wrap-anywhere',
          queued
            ? 'border border-dashed border-amber-500/50 bg-amber-500/[0.06]'
            : 'bg-primary/10',
        )}
      >
        {event.content}
        {event.attachments.length > 0 ? (
          <div className="mt-2 flex flex-wrap gap-1 text-xs text-muted-foreground">
            {event.attachments.map((path) => (
              <span
                key={path}
                className="max-w-full truncate rounded-md border px-1.5 py-0.5 font-mono"
              >
                {path.split('/').pop() ?? path}
              </span>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  )
}


function MentorMessageRow({ event }: { event: MentorMessageEvent }) {
  // The mentor is a distinct THIRD speaker (mentor/worker dual-session):
  // not the user (right, blue) and not the worker (left, plain). A violet
  // inset card with a mentor icon. `improved` = the augmented prompt sent to
  // the worker; `note` = a review/steering note.

  // `review_ok` — the mentor reviewed the turn and approved it. Rendered as a
  // terse emerald marker (NOT the full violet instruction card) so the review
  // is visibly closed without dominating the conversation.
  if (event.variant === 'review_ok') {
    return (
      <div
        data-event-type="mentor_message"
        data-event-id={event.id}
        data-testid={`event-${event.id}`}
        className="px-4 py-1.5"
      >
        <div className="flex items-center gap-1.5 text-xs font-medium text-emerald-700 dark:text-emerald-400">
          <GraduationCap className="h-3.5 w-3.5 shrink-0" />
          <span>{event.content || 'Mentor reviewed — no changes needed'}</span>
        </div>
      </div>
    )
  }

  // `checked` — the mentor ran cleanly but had nothing to add (read-only / Q&A
  // task). A compact muted marker so the mentor is observably present rather
  // than silently absent (the reported "the mentor was not called"). Mirrors review_ok
  // but in a neutral tone — it's a "nothing to flag", not an approval.
  if (event.variant === 'checked') {
    return (
      <div
        data-event-type="mentor_message"
        data-event-id={event.id}
        data-testid={`event-${event.id}`}
        className="px-4 py-1.5"
      >
        <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
          <GraduationCap className="h-3.5 w-3.5 shrink-0" />
          <span>{event.content || 'Mentor reviewed — no extra conventions'}</span>
        </div>
      </div>
    )
  }

  // `retry` — the mentor failed and is being restarted + retried. A compact
  // amber marker so a transient mentor failure is VISIBLE (never silently
  // swallowed) without the weight of the terminal error card.
  if (event.variant === 'retry') {
    return (
      <div
        data-event-type="mentor_message"
        data-event-id={event.id}
        data-testid={`event-${event.id}`}
        className="px-4 py-1.5"
      >
        <div className="flex items-start gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-400">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>{event.content}</span>
        </div>
      </div>
    )
  }

  // `error` — the mentor failed after all retries; the turn is paused. A red
  // card (matching the violet instruction card's weight) so it's unmissable —
  // the user must act (re-send to retry).
  if (event.variant === 'error') {
    return (
      <div
        data-event-type="mentor_message"
        data-event-id={event.id}
        data-testid={`event-${event.id}`}
        className="px-4 py-2"
      >
        <div className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2">
          <div className="mb-1 flex items-center gap-1.5 text-xs font-medium text-destructive">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span>Mentor unavailable — turn paused</span>
          </div>
          <Markdown
            content={event.content}
            relaxed
            disableMermaid
            className="text-sm text-foreground/90 leading-relaxed"
          />
        </div>
      </div>
    )
  }

  const label = event.variant === 'improved' ? "Mentor's guidance for this task" : 'Mentor'
  return (
    <div
      data-event-type="mentor_message"
      data-event-id={event.id}
      data-testid={`event-${event.id}`}
      className="px-4 py-2"
    >
      <div className="rounded-lg border border-violet-500/40 bg-violet-500/5 px-3 py-2">
        <div className="mb-1 flex items-center gap-1.5 text-xs font-medium text-violet-700 dark:text-violet-400">
          <GraduationCap className="h-3.5 w-3.5 shrink-0" />
          <span>{label}</span>
        </div>
        <MentorCardBody event={event} />
      </div>
    </div>
  )
}


function TextDeltaRow({ event }: { event: TextDeltaEvent }) {
  // Defensive fallback for a stray ungrouped text_delta — shouldn't happen
  // because groupChatEvents folds every text_delta into a text-group.
  return (
    <div
      data-event-type="text_delta"
      data-event-id={event.id}
      data-testid={`event-${event.id}`}
      className="px-4 py-3"
    >
      <Markdown
        content={event.text}
        relaxed
        disableMermaid
        className="text-sm text-foreground/90 leading-relaxed"
      />
    </div>
  )
}


function TextGroupRow({ events }: { events: TextDeltaEvent[] }) {
  const first = events[0]!
  const text = events.map((e) => e.text).join('')
  return (
    <div
      data-event-type="text_delta"
      data-event-id={first.id}
      data-testid={`event-${first.id}`}
      className="px-4 py-3"
    >
      <Markdown
        content={text}
        relaxed
        disableMermaid
        className="text-sm text-foreground/90 leading-relaxed"
      />
    </div>
  )
}


// --------------------------------------------------------------------------- #
// permission_request — amber card with Approve / Deny (Review when it is    #
// destructive, which opens a confirm dialog).                                 #
// --------------------------------------------------------------------------- #


function PermissionRequestRow({
  event,
  resolution,
  onAnswer,
}: {
  event: PermissionRequestEvent
  resolution?: 'allow' | 'deny'
  onAnswer?: (requestId: string, decision: 'allow' | 'deny') => void
}) {
  const [modalOpen, setModalOpen] = useState(false)
  const tintCls = event.destructive
    ? 'border-destructive/50 bg-destructive/5'
    : 'border-amber-500/50 bg-amber-500/5'

  function answer(decision: 'allow' | 'deny') {
    onAnswer?.(event.id, decision)
    setModalOpen(false)
  }

  return (
    <div
      data-event-type="permission_request"
      data-event-id={event.id}
      data-testid={`event-${event.id}`}
      className="px-4 py-3"
    >
      <div className={cn('rounded-lg border p-3 space-y-2', tintCls)}>
        <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
          <Shield className="h-3.5 w-3.5 shrink-0" />
          <span>Permission request</span>
        </div>
        <p className="text-sm text-foreground/90">{event.prompt}</p>
        <div className="flex items-center gap-2 pt-1">
          {resolution ? (
            <ResolvedPermissionBadge resolution={resolution} />
          ) : event.destructive ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              data-testid={`permission-review-${event.id}`}
              onClick={() => setModalOpen(true)}
              className="border-destructive/60 text-destructive hover:bg-destructive/10 hover:text-destructive"
            >
              Review
            </Button>
          ) : (
            <>
              <Button
                type="button"
                size="sm"
                data-testid={`permission-approve-${event.id}`}
                onClick={() => answer('allow')}
              >
                Approve
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                data-testid={`permission-deny-${event.id}`}
                onClick={() => answer('deny')}
              >
                Deny
              </Button>
            </>
          )}
        </div>
      </div>

      {event.destructive && !resolution ? (
        <PermissionDestructiveModal
          event={event}
          open={modalOpen}
          onOpenChange={setModalOpen}
          onAnswer={answer}
        />
      ) : null}
    </div>
  )
}


function ResolvedPermissionBadge({
  resolution,
}: {
  resolution: 'allow' | 'deny'
}) {
  const isAllow = resolution === 'allow'
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-xs font-medium',
        isAllow
          ? 'border-emerald-500/40 bg-emerald-500/5 text-emerald-700 dark:text-emerald-400'
          : 'border-border/60 text-muted-foreground',
      )}
    >
      {isAllow ? (
        <Check className="h-3 w-3" />
      ) : (
        <X className="h-3 w-3" />
      )}
      {isAllow ? 'Approved' : 'Denied'}
    </span>
  )
}


function PermissionDestructiveModal({
  event,
  open,
  onOpenChange,
  onAnswer,
}: {
  event: PermissionRequestEvent
  open: boolean
  onOpenChange: (next: boolean) => void
  onAnswer: (decision: 'allow' | 'deny') => void
}) {
  const [confirming, setConfirming] = useState(false)

  function handleClose(next: boolean) {
    onOpenChange(next)
    if (!next) setConfirming(false)
  }

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent
        data-testid={`permission-modal-${event.id}`}
        className="max-h-[90dvh] overflow-y-auto sm:max-w-lg"
      >
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-destructive">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            Destructive operation
          </DialogTitle>
          <DialogDescription>
            The agent asks to run this. Read it before you approve — it may
            delete or overwrite work.
          </DialogDescription>
        </DialogHeader>

        <pre
          className={cn(
            'max-h-[40vh] overflow-auto rounded-md border border-destructive/30 bg-destructive/5 p-3',
            'font-mono text-xs leading-relaxed text-foreground/90 whitespace-pre-wrap wrap-anywhere',
          )}
        >
          {event.prompt}
        </pre>

        {!confirming ? (
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              data-testid={`permission-modal-deny-${event.id}`}
              onClick={() => onAnswer('deny')}
            >
              Deny
            </Button>
            <Button
              type="button"
              variant="outline"
              data-testid={`permission-modal-approve-${event.id}`}
              onClick={() => setConfirming(true)}
              className="border-destructive/60 text-destructive hover:bg-destructive/10 hover:text-destructive"
            >
              Approve
            </Button>
          </DialogFooter>
        ) : (
          <div className="flex flex-wrap items-center gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2">
            <span className="text-sm font-medium text-amber-800 dark:text-amber-300">
              Approve this operation?
            </span>
            <div className="ml-auto flex items-center gap-2">
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => setConfirming(false)}
              >
                Cancel
              </Button>
              <Button
                type="button"
                size="sm"
                variant="destructive"
                data-testid={`permission-modal-confirm-${event.id}`}
                onClick={() => onAnswer('allow')}
              >
                Yes, approve
              </Button>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}


// --------------------------------------------------------------------------- #
// question_raised — teal-tinted callout, separate palette from permission.   #
// --------------------------------------------------------------------------- #


// --------------------------------------------------------------------------- #
// question_raised — Mode 5 structured payloads (kind:question / kind:plan)     #
// carried as JSON in event.question; plain strings fall back to a free-text    #
// reply box. See can_use_tool_dispatch.py for the wire contract.               #
// --------------------------------------------------------------------------- #

type QuestionOption = { label: string; description?: string }
type StructuredQuestion = {
  question: string
  header?: string
  options?: QuestionOption[]
  multiSelect?: boolean
}
type QuestionPayload = { kind: 'question'; questions: StructuredQuestion[] }
type PlanPayload = { kind: 'plan'; plan: string; mentor_note?: string; deadlock?: boolean }
type PlanNoticePayload = {
  kind: 'plan_auto_approved' | 'plan_auto_rejected'
  plan: string
  reason?: string
}
type ReauthPayload = {
  kind: 'reauth'
  authorize_url: string
  reason?: string
  /** What to copy, spelled out — the mistake is made on the OTHER page. */
  hint?: string
  /** Why the previous attempt in this sign-in window was refused. */
  error?: string
}
type ParsedPayload = QuestionPayload | PlanPayload | PlanNoticePayload | ReauthPayload

function parseQuestionPayload(raw: string): ParsedPayload | null {
  try {
    const parsed: unknown = JSON.parse(raw)
    if (parsed && typeof parsed === 'object') {
      const p = parsed as Record<string, unknown>
      if (p.kind === 'question' && Array.isArray(p.questions)) {
        return { kind: 'question', questions: p.questions as StructuredQuestion[] }
      }
      if (p.kind === 'plan' && typeof p.plan === 'string') {
        return {
          kind: 'plan',
          plan: p.plan,
          mentor_note: p.mentor_note as string | undefined,
          deadlock: p.deadlock === true,
        }
      }
      if (
        (p.kind === 'plan_auto_approved' || p.kind === 'plan_auto_rejected') &&
        typeof p.plan === 'string'
      ) {
        return { kind: p.kind, plan: p.plan, reason: p.reason as string | undefined }
      }
      if (p.kind === 'reauth' && typeof p.authorize_url === 'string') {
        return {
          kind: 'reauth',
          authorize_url: p.authorize_url,
          reason: p.reason as string | undefined,
          hint: typeof p.hint === 'string' ? p.hint : undefined,
          error: typeof p.error === 'string' && p.error ? p.error : undefined,
        }
      }
    }
  } catch {
    // not JSON — a legacy free-text question
  }
  return null
}


function QuestionRaisedRow({
  event,
  resolution,
  onAnswer,
}: {
  event: QuestionRaisedEvent
  resolution?: QuestionResolution
  onAnswer?: (questionId: string, answer: string) => void
}) {
  const payload = parseQuestionPayload(event.question)
  // Everything except the sign-in card only needs to know THAT it was answered.
  const answer = resolution?.answer
  const card = renderQuestionCard({ event, payload, resolution, answer, onAnswer })
  // Said once, below whichever card kind this is: the answer landed, but not
  // where the card implies. Without it the transcript shows a resolved card
  // followed by a new turn appearing from nowhere.
  if (resolution?.status !== 'resumed') return card
  return (
    <>
      {card}
      <ResumedAsNewTurnNote />
    </>
  )
}

function ResumedAsNewTurnNote() {
  return (
    <div data-event-type="question_resumed" className="px-4 pb-3 -mt-1">
      <p className="text-xs text-muted-foreground">
        That turn had already ended, so this answer was sent as a new
        message — the reply to it is below.
      </p>
    </div>
  )
}

function renderQuestionCard({
  event,
  payload,
  resolution,
  answer,
  onAnswer,
}: {
  event: QuestionRaisedEvent
  payload: ReturnType<typeof parseQuestionPayload>
  resolution?: QuestionResolution
  answer?: string
  onAnswer?: (questionId: string, answer: string) => void
}) {
  if (payload?.kind === 'question') {
    return (
      <StructuredQuestionRow
        event={event} questions={payload.questions}
        resolution={answer} onAnswer={onAnswer}
      />
    )
  }
  if (payload?.kind === 'plan') {
    return (
      <PlanApprovalRow
        event={event} plan={payload.plan} mentorNote={payload.mentor_note}
        deadlock={payload.deadlock} resolution={answer} onAnswer={onAnswer}
      />
    )
  }
  // Display-only mentor verdicts (no human input needed).
  if (payload?.kind === 'plan_auto_approved') {
    return <PlanAutoApprovedRow reason={payload.reason} plan={payload.plan} />
  }
  if (payload?.kind === 'plan_auto_rejected') {
    return <PlanAutoRejectedRow reason={payload.reason} plan={payload.plan} />
  }
  if (payload?.kind === 'reauth') {
    return (
      <ReauthRequiredRow
        event={event} authorizeUrl={payload.authorize_url} reason={payload.reason}
        hint={payload.hint} priorError={payload.error}
        resolution={resolution} onAnswer={onAnswer}
      />
    )
  }
  return <FreeTextQuestionRow event={event} resolution={answer} onAnswer={onAnswer} />
}

function QuestionShell({
  event,
  children,
  label = 'Question',
}: {
  event: QuestionRaisedEvent
  children: ReactNode
  label?: string
}) {
  return (
    <div
      data-event-type="question_raised"
      data-event-id={event.id}
      data-testid={`event-${event.id}`}
      className="px-4 py-3"
    >
      <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/5 p-3 space-y-2">
        <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
          <HelpCircle className="h-3.5 w-3.5 shrink-0 text-emerald-700 dark:text-emerald-400" />
          <span>{label}</span>
        </div>
        {children}
      </div>
    </div>
  )
}

function FreeTextQuestionRow({
  event,
  resolution,
  onAnswer,
}: {
  event: QuestionRaisedEvent
  resolution?: string
  onAnswer?: (questionId: string, answer: string) => void
}) {
  const [draft, setDraft] = useState('')
  const isResolved = resolution !== undefined
  return (
    <QuestionShell event={event}>
      <p className="text-sm text-foreground/90">{event.question}</p>
      {isResolved ? (
        <div className="border-l-2 border-emerald-500/40 py-1 pl-3 text-sm italic text-muted-foreground wrap-anywhere">
          {resolution}
        </div>
      ) : (
        <div className="space-y-2 pt-1">
          <Textarea
            data-testid={`question-input-${event.id}`}
            rows={3}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="Your reply…"
            aria-label="Your reply"
            className="min-h-0 resize-y bg-background"
          />
          <div className="flex items-center justify-end">
            <Button
              type="button"
              size="sm"
              data-testid={`question-send-${event.id}`}
              onClick={() => onAnswer?.(event.id, draft)}
            >
              <Send />
              Send
            </Button>
          </div>
        </div>
      )}
    </QuestionShell>
  )
}

// --------------------------------------------------------------------------- #
// reauth — interactive re-login surfaced in chat (kind:reauth). Amber palette  #
// + key glyph mark it as an auth moment, distinct from the emerald question /  #
// indigo plan cards. "Sign in" opens the OAuth URL in a new tab; the user      #
// pastes the code from the success page; answer wire form: {"code": "..."}.    #
// --------------------------------------------------------------------------- #
/**
 * The Claude sign-in card.
 *
 * Three things it must never do again, each of which happened on 2026-08-18
 * (task 0b5ef2ec) and together cost a user half an hour of a task that was
 * never going to run:
 *
 *  - claim "signed in" because the answer reached the server. Delivery is not
 *    success; the verdict comes from the runner and only the runner.
 *  - swallow a pasted LINK. The card hands you a link, so the link is what you
 *    have in your clipboard — it is refused here, instantly, with what to copy
 *    instead, rather than a minute later by a token exchange that never had a
 *    chance.
 *  - end the flow on one mistake. A refused code leaves the sign-in window
 *    open; the runner raises a fresh card and this one says why it failed.
 */
function ReauthRequiredRow({
  event,
  authorizeUrl,
  reason,
  hint,
  priorError,
  resolution,
  onAnswer,
}: {
  event: QuestionRaisedEvent
  authorizeUrl: string
  reason?: string
  hint?: string
  priorError?: string
  resolution?: QuestionResolution
  onAnswer?: (questionId: string, answer: string) => void
}) {
  const [code, setCode] = useState('')
  const checked = checkReauthCode(code)
  const status = resolution?.status
  // Four states, and exactly one of them takes input.
  //
  // A card that got a verdict is SPENT — its question id no longer exists on
  // the agent, so an input here would be a control that does nothing, which is
  // the same class of lie as the green tick this card used to show. The retry
  // lives on the FRESH card the runner raises, which carries the reason
  // forward as `error`. When the runner raised no fresh card, the window is
  // over and the way back in is to send a message.
  const isSettled = status === 'accepted'
  const isWaiting = status === 'submitted' || status === 'checking'
  const failure = status === 'rejected' || status === 'expired'
    ? (resolution?.message ?? 'That sign-in did not go through.')
    : ''
  const canSubmit = checked.code.length > 0 && !checked.error

  return (
    <div
      data-event-type="question_raised"
      data-event-id={event.id}
      data-testid={`event-${event.id}`}
      className="px-4 py-3"
    >
      <div className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 space-y-2">
        <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
          <KeyRound className="h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-400" />
          {/* A spent card must not keep demanding an action it can no longer
              take — the header names the state, not the original request. */}
          <span>{failure ? 'Sign-in failed' : isSettled ? 'Claude sign-in' : 'Sign-in required'}</span>
        </div>

        {isSettled ? (
          <div className="flex items-center gap-1.5 text-xs font-medium text-emerald-700 dark:text-emerald-400">
            <Check className="h-3.5 w-3.5 shrink-0" />
            <span>Signed in</span>
          </div>
        ) : isWaiting ? (
          <div
            data-testid={`reauth-checking-${event.id}`}
            className="flex items-center gap-1.5 text-xs text-muted-foreground"
          >
            <span>Checking the sign-in code…</span>
          </div>
        ) : failure ? (
          <p
            data-testid={`reauth-failure-${event.id}`}
            className="text-sm text-amber-800 dark:text-amber-300"
          >
            {failure}
          </p>
        ) : (
          <>
            <p className="text-sm text-foreground/90">
              {reason || 'Claude sign-in expired. Sign in to continue.'}
            </p>
            {priorError ? (
              <p
                data-testid={`reauth-prior-error-${event.id}`}
                className="text-xs text-amber-800 dark:text-amber-300"
              >
                {priorError}
              </p>
            ) : null}
            <a
              href={authorizeUrl}
              target="_blank"
              rel="noopener noreferrer"
              data-testid={`reauth-signin-${event.id}`}
              className={cn(
                'inline-flex h-8 items-center gap-1.5 rounded-md px-3',
                'border border-amber-500/60 bg-amber-500/10 text-amber-800 dark:text-amber-300',
                'text-xs font-medium transition-colors hover:bg-amber-500/20',
              )}
            >
              <LogIn className="h-3.5 w-3.5" />
              Sign in
              <ExternalLink className="h-3 w-3 opacity-60" />
            </a>
            <div className="space-y-1.5 pt-1">
              <label
                htmlFor={`reauth-code-${event.id}`}
                className="block text-xs font-medium text-muted-foreground"
              >
                Then paste the code
              </label>
              <p className="text-xs leading-snug text-muted-foreground">
                {hint || REAUTH_CODE_HINT}
              </p>
              <div className="flex items-center gap-2">
                <Input
                  id={`reauth-code-${event.id}`}
                  data-testid={`reauth-code-${event.id}`}
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  placeholder="Sign-in code…"
                  autoComplete="off"
                  spellCheck={false}
                  className="h-8 min-w-0 flex-1 bg-background font-mono text-xs"
                />
                <Button
                  type="button"
                  size="sm"
                  data-testid={`reauth-submit-${event.id}`}
                  disabled={!canSubmit}
                  onClick={() =>
                    onAnswer?.(event.id, JSON.stringify({ code: checked.code }))
                  }
                  className="shrink-0"
                >
                  <Send />
                  Continue
                </Button>
              </div>
              {checked.error ? (
                <p
                  data-testid={`reauth-input-error-${event.id}`}
                  className="text-xs leading-snug text-amber-800 dark:text-amber-300"
                >
                  {checked.error}
                </p>
              ) : null}
            </div>
          </>
        )}
      </div>
    </div>
  )
}

function StructuredQuestionRow({
  event,
  questions,
  resolution,
  onAnswer,
}: {
  event: QuestionRaisedEvent
  questions: StructuredQuestion[]
  resolution?: string
  onAnswer?: (questionId: string, answer: string) => void
}) {
  // Delegates to the shared AskUserQuestionCard so the workspace + AI Chat
  // render an identical AskUserQuestion surface (same testids + answers JSON).
  return (
    <QuestionShell event={event}>
      <AskUserQuestionCard
        questionId={event.id}
        questions={questions}
        resolution={resolution}
        onAnswer={onAnswer}
      />
    </QuestionShell>
  )
}

function PlanApprovalRow({
  event,
  plan,
  mentorNote,
  deadlock,
  resolution,
  onAnswer,
}: {
  event: QuestionRaisedEvent
  plan: string
  mentorNote?: string
  deadlock?: boolean
  resolution?: string
  onAnswer?: (questionId: string, answer: string) => void
}) {
  const [rejecting, setRejecting] = useState(false)
  const [feedback, setFeedback] = useState('')
  const isResolved = resolution !== undefined

  function approve() {
    onAnswer?.(event.id, JSON.stringify({ decision: 'approve', feedback: '' }))
  }
  function reject() {
    if (!rejecting) {
      setRejecting(true)
      return
    }
    onAnswer?.(event.id, JSON.stringify({ decision: 'reject', feedback: feedback.trim() }))
  }

  return (
    <div
      data-event-type="question_raised"
      data-event-id={event.id}
      data-testid={`event-${event.id}`}
      className="px-4 py-3"
    >
      <div className="rounded-lg border border-indigo-500/40 bg-indigo-500/5 p-3 space-y-2">
        <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
          <Shield className="h-3.5 w-3.5 shrink-0 text-indigo-700 dark:text-indigo-400" />
          <span>{deadlock ? 'Plan needs you' : 'Plan approval'}</span>
        </div>
        {deadlock ? (
          <div className="flex items-start gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5">
            <MessageCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-400" />
            <p className="text-xs text-foreground/80">
              Mentor and worker couldn&apos;t converge after 3 revisions. Discuss the
              plan to unblock, or approve it as-is.
            </p>
          </div>
        ) : null}
        {mentorNote ? (
          <div className="flex items-start gap-2 rounded-md border border-amber-500/30 bg-amber-500/5 px-2.5 py-1.5">
            <GraduationCap className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-400" />
            <p className="text-xs text-foreground/80">{mentorNote}</p>
          </div>
        ) : null}
        <div className="max-h-[60vh] overflow-auto rounded-md border bg-background/60 px-3 py-2">
          <Markdown content={plan} relaxed />
        </div>
        {isResolved ? (
          <div className="space-y-2">
            <ResolvedBadge />
            <p className="text-xs text-muted-foreground wrap-anywhere">{resolution}</p>
          </div>
        ) : (
          <div className="space-y-2 pt-1">
            {rejecting ? (
              <Textarea
                data-testid={`plan-feedback-${event.id}`}
                rows={3}
                value={feedback}
                onChange={(e) => setFeedback(e.target.value)}
                aria-label={deadlock ? 'What should the worker do?' : 'What should change?'}
                placeholder={
                  deadlock
                    ? 'Discuss the plan to unblock — what should the worker do?'
                    : 'What should change before approving?'
                }
                className="min-h-0 resize-y bg-background"
              />
            ) : null}
            <div className="flex items-center justify-end gap-2">
              <Button
                type="button"
                size="sm"
                variant="outline"
                data-testid={`plan-reject-${event.id}`}
                onClick={reject}
              >
                {deadlock ? <MessageCircle /> : <X />}
                {rejecting
                  ? 'Send'
                  : deadlock
                    ? 'Chat about this'
                    : 'Request changes'}
              </Button>
              {!rejecting ? (
                <Button
                  type="button"
                  size="sm"
                  data-testid={`plan-approve-${event.id}`}
                  onClick={approve}
                  className="bg-emerald-600 text-white hover:bg-emerald-600/90"
                >
                  <Check />
                  {deadlock ? 'Approve anyway' : 'Approve'}
                </Button>
              ) : null}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

function ResolvedBadge() {
  return (
    <div className="flex items-center gap-1.5 text-xs font-medium text-emerald-700 dark:text-emerald-400">
      <Check className="h-3.5 w-3.5 shrink-0" />
      <span>Answered</span>
    </div>
  )
}

// Display-only: the mentor auto-approved the plan (worker is executing). No input.
function PlanAutoApprovedRow({ reason, plan }: { reason?: string; plan?: string }) {
  return (
    <div data-event-type="plan_auto_approved" className="px-4 py-3">
      <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/5 p-3 space-y-1.5">
        <div className="flex items-center gap-2 text-xs font-medium text-emerald-700 dark:text-emerald-400">
          <GraduationCap className="h-3.5 w-3.5 shrink-0" />
          <span>Plan auto-approved by mentor</span>
        </div>
        {reason ? <p className="text-xs text-foreground/80">{reason}</p> : null}
        <PlanDisclosure plan={plan} />
      </div>
    </div>
  )
}

// Display-only: the mentor returned the plan for revision (worker re-plans). Shows
// the correction the worker received — no input from the human.
function PlanAutoRejectedRow({ reason, plan }: { reason?: string; plan?: string }) {
  return (
    <div data-event-type="plan_auto_rejected" className="px-4 py-3">
      <div className="rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 space-y-1.5">
        <div className="flex items-center gap-2 text-xs font-medium text-amber-700 dark:text-amber-400">
          <CornerUpLeft className="h-3.5 w-3.5 shrink-0" />
          <span>Mentor returned the plan for revision</span>
        </div>
        {reason ? <p className="text-xs text-foreground/80">{reason}</p> : null}
        <PlanDisclosure plan={plan} />
      </div>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// turn_complete — subtle divider with the turn's tokens by kind and its time.  #
// --------------------------------------------------------------------------- #


/** The turn's tokens as the footer reads them, or why there are none. */
function TurnTokensLine({ event }: { event: TurnCompleteEvent }) {
  const tokens = event.tokens
  if (tokens === undefined) return null
  if (!tokens.reported) {
    return <span className="text-amber-700 dark:text-amber-400">tokens not reported</span>
  }
  const totals = kindTotals(tokens)
  return (
    <>
      {CAP_KINDS.map((kind) => (
        <span key={kind} data-testid={`turn-tokens-${kind}`} className="tabular-nums">
          {KIND_LABELS[kind].toLowerCase()} {formatTokenCount(totals[kind])}
        </span>
      ))}
    </>
  )
}


function TurnCompleteRow({
  event,
  onShowTokens,
}: {
  event: TurnCompleteEvent
  onShowTokens?: (event: TurnCompleteEvent) => void
}) {
  const idx = 'turn-complete' // no id on the event — stable key fine
  // A drill-down only when the turn says what it spent; a row written before 2026-10-28 carries
  // no tokens and stays a plain divider.
  const interactive = event.tokens !== undefined && Boolean(onShowTokens)

  const meta = (
    <div
      className={cn(
        'flex min-w-0 flex-wrap items-center justify-center gap-x-2 gap-y-0.5 text-xs',
        interactive
          ? 'text-muted-foreground/70 group-hover:text-foreground/80 transition-colors'
          : 'text-muted-foreground/60',
      )}
    >
      <TurnTokensLine event={event} />
      <span className="tabular-nums">{(event.duration_ms / 1000).toFixed(1)} s</span>
    </div>
  )

  return (
    <div
      data-event-type="turn_complete"
      data-event-id={idx}
      data-testid={`event-${idx}`}
      className="px-4 py-2 flex items-center gap-3"
    >
      <div className="h-px min-w-4 flex-1 bg-border/60" />
      {interactive ? (
        <button
          type="button"
          data-testid="turn-complete-tokens-trigger"
          onClick={() => onShowTokens?.(event)}
          aria-label="Show this turn's tokens by model"
          className="group inline-flex min-w-0 cursor-pointer items-center rounded-md px-1 focus:outline-none focus-visible:ring-1 focus-visible:ring-ring"
        >
          {meta}
        </button>
      ) : (
        meta
      )}
      <div className="h-px min-w-4 flex-1 bg-border/60" />
    </div>
  )
}


// --------------------------------------------------------------------------- #
// error — destructive slab.                                                    #
// --------------------------------------------------------------------------- #


function ErrorRow({ event }: { event: ErrorEvent }) {
  return (
    <div
      data-event-type="error"
      data-event-id="error"
      data-testid="event-error"
      className="px-4 py-3"
    >
      <div className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 flex items-start gap-2">
        <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-destructive" />
        <div className="space-y-1 min-w-0">
          <div className="text-xs font-medium font-mono text-destructive">
            {event.code}
          </div>
          <p className="text-sm text-foreground/90 wrap-anywhere">
            {event.message}
          </p>
        </div>
      </div>
    </div>
  )
}


/**
 * A non-fatal notice from the runner.
 *
 * These were persisted from the day warnings existed and rendered by nothing:
 * the live frame went into a React state array with no reader, and the history
 * kind had no row. So "Sign-in did not complete. Please try again." reached the
 * database, and the person it was written for saw a green tick instead
 * (2026-08-18, task 0b5ef2ec). Quieter than an error — the turn continues — but
 * never silent.
 */
function WarningRow({ event }: { event: ChatWarningEvent }) {
  return (
    <div
      data-event-type="warning"
      data-event-id={`warning:${event.code}`}
      data-testid="event-warning"
      className="px-4 py-2"
    >
      <div className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5">
        <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-400" />
        <div className="min-w-0 space-y-0.5">
          {event.code ? (
            <div className="font-mono text-xs text-amber-800 dark:text-amber-300">
              {event.code}
            </div>
          ) : null}
          <p className="text-sm text-foreground/85 wrap-anywhere">
            {event.message}
          </p>
        </div>
      </div>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Header — the conversation label, the live pulse, and what the task spent.     #
// --------------------------------------------------------------------------- #


function ChatStreamHeader({
  isStreaming,
  summary,
  budget,
}: {
  isStreaming?: boolean
  summary?: TaskTokenSummary
  budget: BudgetStatus
}) {
  let readout: ReactNode = null
  if (budget.level !== 'none') readout = <TokenLimitMeter budget={budget} />
  else if (summary && summary.turns_with_tokens + summary.turns_without_tokens > 0) {
    readout = <TaskTokensBadge summary={summary} />
  }
  return (
    <header className="flex shrink-0 items-center gap-2 border-b px-4 py-2">
      <span className="text-xs font-medium text-muted-foreground">Conversation</span>
      {isStreaming ? (
        <span data-testid="chat-stream-pulse" aria-label="streaming" className="relative flex h-2 w-2">
          <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-amber-400 opacity-75" />
          <span className="relative inline-flex h-2 w-2 rounded-full bg-amber-500" />
        </span>
      ) : null}
      {readout}
    </header>
  )
}


/** "N turns reported no tokens" — the totals beside it are then a lower bound. */
function unmeasuredNote(turns: number): string {
  return turns > 0 ? `${turns} turn${turns === 1 ? '' : 's'} reported no tokens and are not counted` : ''
}


function TaskTokensBadge({ summary }: { summary: TaskTokenSummary }) {
  const unmeasured = unmeasuredNote(summary.turns_without_tokens)
  if (summary.turns_with_tokens === 0) {
    // Nothing was measured: zeros here would read as "spent nothing".
    return (
      <span data-testid="task-tokens-badge" title={unmeasured} className="ml-auto text-xs text-amber-700 dark:text-amber-400">
        Task tokens not reported
      </span>
    )
  }
  return (
    <span
      data-testid="task-tokens-badge"
      title={['Every turn of this task, by kind of token', unmeasured].filter(Boolean).join('. ')}
      className="ml-auto inline-flex min-w-0 flex-wrap items-center justify-end gap-x-2 text-xs text-muted-foreground"
    >
      <span>Task</span>
      {CAP_KINDS.map((kind, i) => (
        <span key={kind} className={cn('tabular-nums', i >= 2 && 'hidden sm:inline')}>
          {KIND_LABELS[kind].toLowerCase()}{' '}
          <span className="font-medium text-foreground">{formatTokenCount(summary[kind])}</span>
        </span>
      ))}
      {unmeasured ? <span className="text-amber-700 dark:text-amber-400">+ unmeasured</span> : null}
    </span>
  )
}


const _LIMIT_HUE: Record<string, string> = {
  ok: 'text-foreground',
  warning: 'text-amber-700 dark:text-amber-400',
  exceeded: 'text-destructive',
}


function TokenLimitMeter({ budget }: { budget: BudgetStatus }) {
  const unmeasured = unmeasuredNote(budget.unmeasuredTurns)
  return (
    <span
      data-testid="token-limit-meter"
      data-budget-level={budget.level}
      title={['Spent by every turn of this task against its token limits', unmeasured].filter(Boolean).join('. ')}
      className="ml-auto inline-flex min-w-0 flex-wrap items-center justify-end gap-x-3 text-xs text-muted-foreground"
    >
      {budget.kinds.map((k) => (
        <span key={k.kind} data-testid={`token-limit-${k.kind}`} data-budget-level={k.level} className="tabular-nums">
          {KIND_LABELS[k.kind]}{' '}
          <span className={cn('font-medium', _LIMIT_HUE[k.level])}>{formatTokenCount(k.spent)}</span>
          <span className="text-muted-foreground/50"> / </span>
          {formatTokenCount(k.cap)}
        </span>
      ))}
    </span>
  )
}


function TokenLimitBanner({ budget }: { budget: BudgetStatus }) {
  const reached = budget.kinds.filter((k) => k.level === 'exceeded')
  return (
    <div
      data-testid="token-limit-banner"
      className="flex shrink-0 items-start gap-2 border-b border-amber-500/40 bg-amber-500/10 px-4 py-2 text-sm"
    >
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700 dark:text-amber-400" />
      <p className="min-w-0">
        <span className="font-medium text-amber-800 dark:text-amber-300">Token limit reached. </span>
        <span className="text-foreground/80">
          {reached.map((k) => `${KIND_LABELS[k.kind]} ${formatTokenCount(k.spent)} of ${formatTokenCount(k.cap)}`).join(', ')}
          {' '}— the task refuses new turns.
        </span>
      </p>
    </div>
  )
}


// --------------------------------------------------------------------------- #
// Empty state                                                                  #
// --------------------------------------------------------------------------- #


function EmptyState() {
  return (
    <div className="flex h-full items-center justify-center p-4">
      <div className="max-w-sm space-y-2 text-center">
        <MessageSquare aria-hidden="true" className="mx-auto h-8 w-8 text-muted-foreground/50" />
        <p className="text-base font-semibold">No messages yet</p>
        <p className="text-sm text-muted-foreground">
          Write to the agent below — its reply streams in here.
        </p>
      </div>
    </div>
  )
}


export default ChatStream
