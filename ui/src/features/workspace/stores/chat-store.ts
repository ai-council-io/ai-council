/**
 * Single source of truth for workspace chat state, keyed per task.
 *
 * Replaces the pile of refs + racing effects in the old `useTaskWs` (events
 * rebuilt every mount via merge/replace heuristics on divergent ids). Here:
 *
 *   • ONE ordered event list per task, each entry tagged with its `turnId`
 *     (the prompt_request_id it belongs to) so reconciliation is per-turn.
 *   • Switching tasks SELECTS a slice — never clears + rebuilds. Optimistic /
 *     in-flight events live in the slice and survive a switch (the "message
 *     vanishes until F5" bug).
 *   • Hydration MERGES per turn: a SETTLED turn is taken wholesale from history
 *     (authoritative, ordered, deduped → no duplicate questions); the in-flight
 *     turn keeps its live events; optimistic messages are preserved. Never a
 *     blind global replace.
 *   • Turn lifecycle (`idle | running | awaiting | error`) is explicit state set
 *     in ONE place; `isStreaming` / the working indicator derive from it.
 *
 * The reducer functions are pure + exported for unit testing; the Zustand store
 * is a thin wrapper that threads them through `byTask[taskId]`.
 */

import { create } from 'zustand'

import type { ChatEvent, UserMessageEvent } from '../types/chat-events'
import type { TaskChatMessage } from '../api/use-task-messages'
import {
  chatEventKey,
  extractQuestionOutcome,
  extractResolution,
  normalizeHistoryRow,
} from '../lib/normalize-event'


export type TurnPhase = 'idle' | 'running' | 'awaiting' | 'error'

/**
 * What happened to a question card after the human answered it.
 *
 * `submitted` is all the client can know on its own — the POST landed. Every
 * other status comes from the runner, which is the only party that knows
 * whether the answer WORKED. Collapsing a card on `submitted` alone is what
 * showed a green "signed in" over a sign-in that had failed.
 */
export interface QuestionResolution {
  answer: string
  /** `resumed` is not a runner verdict and never will be: nothing was left
   *  to produce one. It means the answer outlived its turn and was sent as a
   *  NEW message, which is a settled end-state — a card left on `submitted`
   *  would wait forever for a verdict nobody is computing. */
  status: 'submitted' | 'checking' | 'accepted' | 'rejected' | 'expired' | 'resumed'
  /** The runner's reason — what to do differently. Set for rejected/expired. */
  message?: string
}

export interface StoredEvent {
  /** Canonical dedup key (chatEventKey) — '' for keyless text/thinking runs. */
  key: string
  /** The prompt_request_id (turn) this event belongs to; a clientId for an
   *  un-acked optimistic message. */
  turnId: string
  ev: ChatEvent
  /** Set when THIS socket produced the event (optimistic send / live stream).
   *  Absent on rows hydrated from history. It is what tells a reconcile which
   *  buffer entries history cannot supply (un-acked optimistic, a brand-new
   *  turn) and — for the streamed turn — whether the buffer carried the turn
   *  from its birth (the sending tab) or is only a suffix (reload/other tab). */
  live?: boolean
}

export interface TaskChatState {
  events: StoredEvent[]
  resolutions: {
    permission: Record<string, 'allow' | 'deny'>
    question: Record<string, QuestionResolution>
  }
  turn: { phase: TurnPhase; activePrid: string | null }
  /** prids whose turn has TERMINALIZED (turn_complete/error). A late stream event
   *  for one of these — notably a `question_raised` flushed AFTER `turn_complete`
   *  when the agent is restarted mid-question — must NOT revive the finished turn
   *  into a perpetual `awaiting` that gates the input forever. */
  settledTurns: ReadonlySet<string>
  /** Turns whose runner ACTUALLY began — a `session_started`, or output that
   *  only a started runner can produce.
   *
   *  A dispatched turn and a running turn are not the same thing, and the chat
   *  used to show the same bouncing "working" dots for both: a message merely
   *  queued behind another turn, or parked waiting for a sign-in, claimed the
   *  agent was thinking about it. This is the fact that separates them. */
  startedTurns: ReadonlySet<string>
  /** optimistic clientId → server prompt_request_id, once acked. */
  aliases: Record<string, string>
  /** The turn THIS socket is actively LIVE-streaming (set only by real worker
   *  stream events, never by a history-derived phase). In `reconcileHistory` the
   *  live buffer is authoritative for it ONLY when the buffer also carries the
   *  turn's own user message (this socket sent it, so the buffer holds the turn
   *  from its first event). A suffix buffer — reload mid-turn, a second tab, a
   *  live event racing the first poll — leaves history authoritative for the
   *  turn and merges just the live events history cannot supply yet; skipping
   *  history wholesale on a suffix buffer hid the whole persisted turn behind
   *  the previous turn's terminal banner (observed live 2026-08-07, task
   *  50952b78: "new messages appear and vanish"). */
  liveStreamPrid: string | null
}


export function emptyTaskState(): TaskChatState {
  return {
    events: [],
    resolutions: { permission: {}, question: {} },
    turn: { phase: 'idle', activePrid: null },
    settledTurns: new Set(),
    startedTurns: new Set(),
    aliases: {},
    liveStreamPrid: null,
  }
}


const _STREAM_TYPES: ReadonlySet<string> = new Set([
  'text_delta', 'thinking_delta', 'tool_start', 'tool_result',
  'permission_request', 'question_raised', 'mentor_message',
])


/** Add an optimistic user message under a client-minted key (pre-ack). */
export function applyOptimistic(
  state: TaskChatState,
  clientKey: string,
  content: string,
  attachments: string[],
  queued: boolean,
): TaskChatState {
  const ev: UserMessageEvent = {
    type: 'user_message', id: clientKey, content, attachments, queued,
  }
  return {
    ...state,
    events: [...state.events, { key: clientKey, turnId: clientKey, ev, live: true }],
    // A fresh (non-queued) send means a turn is starting; keep 'running' if a
    // turn is already active (queued send).
    turn: state.turn.phase === 'idle' && !queued
      ? { phase: 'running', activePrid: state.turn.activePrid }
      : state.turn,
  }
}


/** Remove an optimistic message the server never took.
 *
 *  The send path renders the echo before the transport runs, so a submit that
 *  fails on BOTH transports must leave no trace: the text goes back to the
 *  composer, and a bubble claiming a message the backend never saw would be the
 *  same lie in the other direction. Only un-acked entries are droppable — once
 *  aliased to a prid the row is the server's, not ours. */
export function dropOptimistic(
  state: TaskChatState, clientKey: string,
): TaskChatState {
  const events = state.events.filter((se) => se.key !== clientKey)
  if (events.length === state.events.length) return state
  return {
    ...state,
    events,
    // The echo is what flipped an idle task to 'running' (applyOptimistic);
    // with no acked turn behind it there is nothing left running.
    turn: state.turn.activePrid === null
      ? { phase: 'idle', activePrid: null }
      : state.turn,
  }
}


/** Re-key an optimistic message to its server prompt_request_id (on ack). */
export function aliasOptimistic(
  state: TaskChatState, clientKey: string, prid: string,
): TaskChatState {
  let changed = false
  const events = state.events.map((se) => {
    if (se.turnId === clientKey && se.ev.type === 'user_message') {
      changed = true
      return { key: prid, turnId: prid, ev: { ...se.ev, id: prid }, live: true }
    }
    return se
  })
  if (!changed) return state
  return { ...state, events, aliases: { ...state.aliases, [clientKey]: prid } }
}


/** Upsert one LIVE event into the active turn. Discrete events dedup by key
 *  (a later tool_start with full input replaces its empty partial); text /
 *  thinking deltas accumulate (append). Updates turn phase + activePrid. */
export function applyLive(
  state: TaskChatState, ev: ChatEvent, turnId: string,
): TaskChatState {
  let { turn } = state
  let events = state.events
  // The WORKER's own events own the turn lifecycle ('running'); the user send
  // starts it and turn_complete/error end it. Mentor rows only ANNOTATE a turn —
  // they must NEVER flip the phase to 'running'. This is critical for `review_ok`,
  // which is emitted AFTER the turn's terminal turn_complete: treating it as turn
  // activity would revive a finished turn into a perpetual "working" state with no
  // later event to settle it. (`improved`/`note` AUGMENT/steer rows are followed by
  // worker events or another turn_complete, so they were never the stranding case —
  // but the same principle applies: the worker, not the mentor, drives the phase.)
  // A turn that already terminalized must never be revived by a late stream event
  // (e.g. a `question_raised` flushed after `turn_complete` on an agent restart).
  // Such events still render in history, but they do NOT touch the turn phase.
  const settled = !!turnId && state.settledTurns.has(turnId)
  const isStream = _STREAM_TYPES.has(ev.type)
  const switched = isStream && ev.type !== 'mentor_message' && !!turnId
    && turn.activePrid !== turnId && !settled
  if (switched) {
    turn = { phase: 'running', activePrid: turnId }
  }
  // A real WORKER stream event means THIS socket is live-streaming this turn, so
  // reconcileHistory should prefer the live buffer for it (and take every other
  // turn — including one merely derived from history — from the poll). Mentor
  // rows only annotate; they don't make the live buffer the turn's source.
  let liveStreamPrid = state.liveStreamPrid
  if (isStream && ev.type !== 'mentor_message' && !!turnId && !settled) {
    liveStreamPrid = turnId
  }
  // Output only a started runner can produce — the fact the indicator reads to
  // tell "the agent is working" from "the message is waiting its turn".
  const startedTurns = (!!turnId && _STARTED_EVENT_TYPES.has(ev.type))
    ? new Set([...state.startedTurns, turnId])
    : state.startedTurns
  // Flip the pending user-message bubble out of 'queued' as soon as ANY of its
  // turn's stream events arrive — including the mentor AUGMENT row, so a queued
  // turn stops showing "queued" the moment it actually begins (independent of the
  // phase flip above).
  if (isStream && !!turnId
    && events.some((se) => se.turnId === turnId
      && se.ev.type === 'user_message' && se.ev.queued)) {
    events = events.map((se) =>
      se.turnId === turnId && se.ev.type === 'user_message' && se.ev.queued
        ? { ...se, ev: { ...se.ev, queued: false } }
        : se,
    )
  }
  if ((ev.type === 'question_raised' || ev.type === 'permission_request') && !settled) {
    turn = { phase: 'awaiting', activePrid: turnId || turn.activePrid }
  }

  const key = chatEventKey(ev)
  const isAccumulating = ev.type === 'text_delta' || ev.type === 'thinking_delta'

  if (key && !isAccumulating) {
    const idx = events.findIndex((se) => se.key === key)
    if (idx >= 0) {
      events = events.slice()
      events[idx] = { key, turnId, ev, live: true }
    } else {
      events = [...events, { key, turnId, ev, live: true }]
    }
  } else {
    // text/thinking deltas: append (the renderer folds adjacent ones).
    events = [...events, { key: key ?? '', turnId, ev, live: true }]
  }
  return { ...state, events, turn, liveStreamPrid, startedTurns }
}


/** Apply a turn_complete: clear active turn; stay 'running' if a queued
 *  message is still pending (its first event will re-activate), else idle. */
export function applyTurnComplete(state: TaskChatState): TaskChatState {
  const hasQueued = state.events.some(
    (se) => se.ev.type === 'user_message' && se.ev.queued === true,
  )
  return {
    ...state,
    turn: { phase: hasQueued ? 'running' : 'idle', activePrid: null },
    settledTurns: _withSettled(state.settledTurns, state.turn.activePrid),
    // The live stream for this turn ended — its settled rows now come from the
    // poll (history), so stop treating the live buffer as its source.
    liveStreamPrid: null,
  }
}


export function applyError(state: TaskChatState): TaskChatState {
  return {
    ...state,
    turn: { phase: 'error', activePrid: null },
    settledTurns: _withSettled(state.settledTurns, state.turn.activePrid),
    liveStreamPrid: null,
  }
}


/** History kinds only a STARTED runner can produce.
 *
 *  Deliberately excludes `warning` and `question_raised`: the sign-in notice and
 *  the sign-in card are exactly what a turn emits when it is NOT doing the work
 *  it was sent to do, and counting them as "started" would restore the lie in a
 *  new place. */
const _STARTED_ROW_KINDS: ReadonlySet<string> = new Set([
  'assistant_text', 'tool_start', 'tool_result', 'thinking_delta',
  'mentor_message', 'mentor_note', 'mentor_review_ok',
])


/** Live event types that prove the same thing. */
const _STARTED_EVENT_TYPES: ReadonlySet<string> = new Set([
  'text_delta', 'thinking_delta', 'tool_start', 'tool_result', 'mentor_message',
])


/** Mark a turn settled (terminalized) so a late stream event can't revive it. */
function _withSettled(
  settled: ReadonlySet<string>, prid: string | null,
): ReadonlySet<string> {
  return prid ? new Set([...settled, prid]) : settled
}


export function applyResolution(
  state: TaskChatState, kind: 'permission' | 'question', id: string, value: string,
): TaskChatState {
  if (kind === 'permission') {
    const v = value === 'allow' || value === 'deny' ? value : 'allow'
    return {
      ...state,
      resolutions: {
        ...state.resolutions,
        permission: { ...state.resolutions.permission, [id]: v },
      },
    }
  }
  const prior = state.resolutions.question[id]
  return {
    ...state,
    resolutions: {
      ...state.resolutions,
      question: {
        ...state.resolutions.question,
        // A verdict already in hand outranks a re-hydrated answer: history
        // replays the answer row on every poll, and letting it reset the
        // status would flip a resolved card back to "checking" forever.
        [id]: { answer: value, status: prior?.status ?? 'submitted', message: prior?.message },
      },
    },
  }
}


/** Record the runner's verdict on an answered card. */
export function applyQuestionOutcome(
  state: TaskChatState,
  id: string,
  status: QuestionResolution['status'],
  message: string,
): TaskChatState {
  const prior = state.resolutions.question[id]
  return {
    ...state,
    resolutions: {
      ...state.resolutions,
      question: {
        ...state.resolutions.question,
        [id]: { answer: prior?.answer ?? '', status, message },
      },
    },
  }
}


/**
 * Merge persisted history into the slice — PER TURN, never a blind replace.
 *
 * History is authoritative + ordered for every turn it contains, so those turns
 * are taken wholesale (this is what dedups a question that also streamed live).
 * The ONE turn this socket is actively streaming is taken from its live buffer
 * instead (history lags it), spliced back in at that turn's chronological slot.
 * Live events whose turn is NOT yet in history at all (an un-acked optimistic
 * message / a brand-new turn) are preserved, appended after the settled history
 * (they are the newest). Resolutions are seeded from history.
 */
/**
 * Derive the turn the worker is on from persisted history: the EARLIEST turn
 * (chronological) with no terminal (turn_complete/error) — the one actually
 * executing, never a type-ahead turn queued behind it. `awaiting` if that turn
 * has an unanswered question / undecided permission, else `running`. `null` when
 * every turn finished. This is the post-reload bootstrap for answer/cancel
 * routing (activePrid) AND the resume_stream target.
 */
export function deriveTurnFromHistory(
  rows: readonly TaskChatMessage[],
  resolutions: TaskChatState['resolutions'],
): { phase: TurnPhase; activePrid: string } | null {
  const order: string[] = []
  const terminal = new Set<string>()
  for (const row of rows) {
    const prid = row.prompt_request_id
    if (!prid) continue
    if (!order.includes(prid)) order.push(prid)
    if (row.kind === 'turn_complete' || row.kind === 'error') terminal.add(prid)
  }
  if (order.length === 0) return null
  // Nothing is in flight unless the LATEST turn is still open. An earlier
  // non-terminal turn followed by a newer (even errored) turn was abandoned /
  // superseded — it must NOT read as forever-"running".
  if (terminal.has(order[order.length - 1])) return null
  // The running turn is the EARLIEST still-open one (never a type-ahead turn
  // queued behind it, whose event queue isn't open yet).
  const inflight = order.find((p) => !terminal.has(p))
  if (!inflight) return null

  let awaiting = false
  for (const row of rows) {
    if (row.prompt_request_id !== inflight) continue
    const payload = row.payload ?? {}
    if (row.kind === 'question_raised') {
      const qid = typeof payload.question_id === 'string' ? payload.question_id : ''
      if (!resolutions.question[qid]) awaiting = true
    }
    if (row.kind === 'permission_request') {
      const rid = typeof payload.request_id === 'string' ? payload.request_id : ''
      if (!resolutions.permission[rid]) awaiting = true
    }
  }
  return { phase: awaiting ? 'awaiting' : 'running', activePrid: inflight }
}


export function reconcileHistory(
  state: TaskChatState, rows: readonly TaskChatMessage[],
): TaskChatState {
  const resolutions = {
    permission: { ...state.resolutions.permission },
    question: { ...state.resolutions.question },
  }

  // Pass 1: terminal turns + resolutions. A turn is SETTLED only when it has a
  // terminal (turn_complete/error) row — NOT merely when some of its rows are
  // persisted (the persister lags the live stream).
  const terminalTurns = new Set<string>()
  // question_id → the turn that raised it, so a card can be checked against
  // what its own turn did next.
  const questionTurn = new Map<string, string>()
  for (const row of rows) {
    if (row.kind === 'question_raised' && row.prompt_request_id) {
      const qid = (row.payload ?? {}).question_id
      if (typeof qid === 'string' && qid) questionTurn.set(qid, row.prompt_request_id)
    }
    const res = extractResolution(row)
    if (res) {
      if (res.kind === 'permission') {
        resolutions.permission[res.id] = res.value as 'allow' | 'deny'
      } else {
        const priorStatus = resolutions.question[res.id]?.status
        resolutions.question[res.id] = {
          answer: res.value,
          // A resumed answer settles the card by itself — history is the only
          // place this survives a reload, since no `question_outcome` will
          // ever arrive for it.
          status: priorStatus ?? (res.resumedAsNewTurn ? 'resumed' : 'submitted'),
          message: resolutions.question[res.id]?.message,
        }
      }
    }
    // The runner's verdict on an answered card. Rows arrive in order, so a
    // verdict recorded here survives the answer row that precedes it and, on a
    // later poll, is re-applied on top of it.
    const verdict = extractQuestionOutcome(row)
    if (verdict) {
      resolutions.question[verdict.id] = {
        answer: resolutions.question[verdict.id]?.answer ?? '',
        status: verdict.status,
        message: verdict.message,
      }
    }
    if (row.kind === 'turn_complete' || row.kind === 'error') {
      if (row.prompt_request_id) terminalTurns.add(row.prompt_request_id)
    }
  }

  // Pass 2: ONLY the turn we are ACTIVELY streaming (phase running/awaiting) is
  // taken from the live buffer — its history rows lag the live stream. EVERY other
  // turn is authoritative from HISTORY in chronological order, including an OLD
  // non-terminal turn that was abandoned (e.g. a 0-event turn that never got a
  // turn_complete). The old basis (`!terminalTurns`) live-carried every non-terminal
  // turn and appended them AFTER all hydrated history — so an abandoned old turn
  // resurfaced at the BOTTOM on task switch-and-back (the store keeps live events
  // across a task switch, so liveCarry was non-empty there but empty on a refresh).
  // The live active turn — but ONLY treat it as in-flight (taken from the live
  // buffer, its history rows skipped) if it has NOT terminalized in history. If
  // the turn completed while this tab was away (navigated off / backgrounded),
  // its terminal row is now in history while the surviving slice still says
  // `running`; treating it as in-flight would SKIP its terminal + full rows out
  // of hydration, stranding the phase at `running` forever and hiding the
  // completed answer (the "completes-while-away" bug). Cross-check history.
  const liveActivePrid =
    (state.turn.phase === 'running' || state.turn.phase === 'awaiting')
      ? state.turn.activePrid
      : null
  // "Running with nothing running": `applyTurnComplete` keeps the phase at
  // `running` when a queued message is still waiting for its own turn, and
  // clears `activePrid`. Every repair below is keyed on an active prid, so that
  // state had no way back — the dots span for as long as the tab stayed open.
  //
  // Scope, honestly: the 2026-08-18 spinner (task 0b5ef2ec) is NOT this case.
  // There the queued message had a persisted row of its own with no terminal,
  // so history genuinely read as "a turn is open" — and it was the backend that
  // lied, by accepting a message it then dropped. That is fixed where it broke
  // (ADR-069: an accepted message now always gets a turn or an honest terminal
  // row). This repairs the neighbouring hole: a phase no history supports at
  // all, which is stale by definition.
  const orphanRunning = state.turn.phase === 'running' && state.turn.activePrid === null
  const staleRunning =
    (liveActivePrid !== null && terminalTurns.has(liveActivePrid)) || orphanRunning
  const inflightPrid =
    liveActivePrid !== null && !terminalTurns.has(liveActivePrid)
      ? liveActivePrid
      : null

  // The streamed turn is taken from the LIVE buffer ONLY when this socket
  // carried it from BIRTH — the buffer holds the turn's own user message, which
  // only the SENDING tab has (its optimistic message; user_message is never
  // streamed, so a suffix buffer never contains one). Then the buffer leads
  // history and is authoritative, and the turn's history rows are skipped.
  // A SUFFIX buffer — reload mid-turn, a second tab, a live event racing ahead
  // of the first poll — is the opposite: history is authoritative for the turn,
  // and the buffer contributes only what history cannot supply yet (keyed
  // events it has no row for; keyless deltas wait one poll, they cannot be
  // deduped against history without doubling text). Skipping history wholesale
  // for a suffix buffer hid the WHOLE persisted turn behind the previous
  // turn's terminal banner — observed live 2026-08-07 (task 50952b78) as "new
  // messages appear and vanish".
  const streamPrid =
    inflightPrid !== null && inflightPrid === state.liveStreamPrid
      ? inflightPrid
      : null
  const ownsStream = streamPrid !== null && state.events.some(
    (se) => se.live === true && se.turnId === streamPrid
      && se.ev.type === 'user_message',
  )
  const skipPrid = ownsStream ? streamPrid : null

  // Everything is authoritative from history in chronological order, except the
  // owned streamed turn (live buffer leads) and live events history cannot
  // supply yet. The owned turn's block is spliced back in at ITS chronological
  // slot — where its first history row sits — never appended at the end.
  // Appending was wrong the moment a NEWER turn existed in history while the
  // older one still streamed (a mid-turn interjection gets its own turn): the
  // interjection's row was the only "other turn" in history, so it rendered at
  // the TOP of the chat, above the very question it interrupted (observed live
  // 2026-08-06, task 50952b78). A block can only sit at its turn's position,
  // and the streaming turn precedes every turn started after it.
  const hydrated: StoredEvent[] = []
  const streamKeys = new Set<string>()
  let liveTurnSlot = -1
  let streamTailSlot = -1
  for (const row of rows) {
    const prid = row.prompt_request_id
    if (prid && prid === skipPrid) {
      if (liveTurnSlot === -1) liveTurnSlot = hydrated.length
      continue
    }
    if (extractResolution(row)) continue
    const ev = normalizeHistoryRow(row)
    if (!ev) continue
    hydrated.push({ key: chatEventKey(ev) ?? '', turnId: prid, ev })
    if (prid && prid === streamPrid) {
      const k = chatEventKey(ev)
      if (k) streamKeys.add(k)
      streamTailSlot = hydrated.length
    }
  }

  // Keep a live event only when history cannot supply it: the OWNED streamed
  // turn's whole buffer (its history lags the live stream); for a suffix
  // buffer, only unseen KEYED events of the streamed turn (a re-delivered
  // tool_start collapses onto its row, a fresh tool_result renders at once),
  // placed right after the turn's history rows; and any turn not in history at
  // all (an un-acked optimistic message / a brand-new turn not yet persisted).
  // A turn that IS in history but is NOT streamed here is taken from history at
  // its chronological position — this is what stops an abandoned old turn being
  // appended at the bottom.
  const historyPrids = new Set(
    rows.map((r) => r.prompt_request_id).filter(Boolean),
  )
  const liveTurnBlock = skipPrid === null
    ? []
    : state.events.filter((se) => se.live === true && se.turnId === skipPrid)
  const liveMerge = !ownsStream && streamPrid !== null
    ? state.events.filter((se) =>
      se.live === true
      && se.turnId === streamPrid
      && se.key !== ''
      && !streamKeys.has(se.key)
      && se.ev.type !== 'text_delta'
      && se.ev.type !== 'thinking_delta')
    : []
  const tailLive = state.events.filter(
    (se) => se.live === true
      && se.turnId !== skipPrid
      && se.turnId !== streamPrid
      && !historyPrids.has(se.turnId),
  )

  // Derive the turn from history when nothing live is active (fresh load /
  // post-reload bootstrap) OR when the live active turn has terminalized in
  // history while we were away (`staleRunning`) — a stale `running` must not
  // survive, else the working indicator spins forever and the completed answer
  // stays hidden. Otherwise don't clobber a turn that's genuinely mid-stream.
  const turn = (state.turn.phase === 'idle' || state.turn.phase === 'error' || staleRunning)
    ? (deriveTurnFromHistory(rows, resolutions) ?? { phase: 'idle' as const, activePrid: null })
    : state.turn

  // Carry forward terminalized turns so a post-reload replay of a late event
  // (e.g. a `question_raised` persisted after `turn_complete`) can't revive them.
  const settledTurns = new Set([...state.settledTurns, ...terminalTurns])
  // `session_started` is deliberately not persisted, so after a reload "did it
  // start?" is answered by what only a started runner can leave behind: real
  // output. A turn with no output rows and no terminal has not begun — which is
  // exactly the state the indicator must stop calling "working".
  const startedTurns = new Set(state.startedTurns)
  for (const row of rows) {
    if (row.prompt_request_id && _STARTED_ROW_KINDS.has(row.kind)) {
      startedTurns.add(row.prompt_request_id)
    }
  }

  // A card cannot still be "checking" once its own turn has got on with the
  // work it was blocking. The verdict is one event crossing five hops
  // (runner → agent → gateway → persister → poll), and a viewer that misses it
  // has no other way back: observed live 2026-08-18 on task 836b87d2, where one
  // browser showed "signed in" and another sat on "checking the sign-in code…"
  // while the answer was already streaming into both.
  //
  // History settles it without the event. The sign-in gate is what stands
  // between the card and the worker — output only exists if that gate opened —
  // so real output after the card IS the confirmation. A bare terminal is not:
  // a failed sign-in ends the turn with no work at all, and that path carries
  // its own explicit verdict, which is already recorded above and wins.
  for (const [qid, prid] of questionTurn) {
    const res = resolutions.question[qid]
    const unsettled = res && (res.status === 'submitted' || res.status === 'checking')
    if (unsettled && startedTurns.has(prid)) {
      resolutions.question[qid] = { ...res, status: 'accepted' }
    }
  }
  // Drop the live-stream marker once that turn has terminalized in history — its
  // rows are now authoritative from the poll, so future reconciles use history.
  const liveStreamPrid =
    state.liveStreamPrid !== null && terminalTurns.has(state.liveStreamPrid)
      ? null
      : state.liveStreamPrid
  // No history row marked the owned turn's slot (its first event is not
  // persisted yet): it IS the newest turn, so its block sits at the end, right
  // before the events history cannot supply at all. For a suffix buffer the
  // unseen keyed live events merge right AFTER the turn's last history row (the
  // turn is in flight, so its history rows are its oldest events).
  const insertAt = liveTurnSlot === -1 ? hydrated.length : liveTurnSlot
  const mergeAt = streamTailSlot === -1 ? hydrated.length : streamTailSlot
  const events = ownsStream
    ? [
      ...hydrated.slice(0, insertAt),
      ...liveTurnBlock,
      ...hydrated.slice(insertAt),
      ...tailLive,
    ]
    : [
      ...hydrated.slice(0, mergeAt),
      ...liveMerge,
      ...hydrated.slice(mergeAt),
      ...tailLive,
    ]
  return {
    ...state, events, resolutions, turn, settledTurns, startedTurns,
    liveStreamPrid,
  }
}


// --------------------------------------------------------------------------- #
// Zustand store — thin per-task wrapper around the pure reducers.             #
// --------------------------------------------------------------------------- #


interface ChatStore {
  byTask: Record<string, TaskChatState>
  ensure: (taskId: string) => void
  optimistic: (taskId: string, clientKey: string, content: string, attachments: string[], queued: boolean) => void
  ack: (taskId: string, clientKey: string, prid: string) => void
  /** Undo an optimistic message the server never took (submit failed). */
  dropOptimistic: (taskId: string, clientKey: string) => void
  live: (taskId: string, ev: ChatEvent, turnId: string) => void
  turnComplete: (taskId: string) => void
  errored: (taskId: string) => void
  resolve: (taskId: string, kind: 'permission' | 'question', id: string, value: string) => void
  /** The runner really began this turn (`session_started`). Not a chat row —
   *  the fact that separates a working agent from a waiting message. */
  turnStarted: (taskId: string, prid: string) => void
  /** The runner's verdict on an answered question card. */
  questionOutcome: (
    taskId: string, id: string, status: QuestionResolution['status'], message: string,
  ) => void
  hydrate: (taskId: string, rows: readonly TaskChatMessage[]) => void
  setActivePrid: (taskId: string, prid: string | null) => void
}

function mutate(
  set: (fn: (s: ChatStore) => Partial<ChatStore>) => void,
  taskId: string,
  fn: (st: TaskChatState) => TaskChatState,
): void {
  set((s) => ({
    byTask: { ...s.byTask, [taskId]: fn(s.byTask[taskId] ?? emptyTaskState()) },
  }))
}

export const useChatStore = create<ChatStore>((set) => ({
  byTask: {},
  ensure: (taskId) => set((s) => (
    s.byTask[taskId] ? {} : { byTask: { ...s.byTask, [taskId]: emptyTaskState() } }
  )),
  optimistic: (taskId, clientKey, content, attachments, queued) =>
    mutate(set, taskId, (st) => applyOptimistic(st, clientKey, content, attachments, queued)),
  ack: (taskId, clientKey, prid) =>
    mutate(set, taskId, (st) => aliasOptimistic(st, clientKey, prid)),
  dropOptimistic: (taskId, clientKey) =>
    mutate(set, taskId, (st) => dropOptimistic(st, clientKey)),
  live: (taskId, ev, turnId) => mutate(set, taskId, (st) => applyLive(st, ev, turnId)),
  turnComplete: (taskId) => mutate(set, taskId, applyTurnComplete),
  errored: (taskId) => mutate(set, taskId, applyError),
  resolve: (taskId, kind, id, value) =>
    mutate(set, taskId, (st) => applyResolution(st, kind, id, value)),
  turnStarted: (taskId, prid) => mutate(set, taskId, (st) => (
    !prid || st.startedTurns.has(prid)
      ? st
      : { ...st, startedTurns: new Set([...st.startedTurns, prid]) }
  )),
  questionOutcome: (taskId, id, status, message) =>
    mutate(set, taskId, (st) => applyQuestionOutcome(st, id, status, message)),
  hydrate: (taskId, rows) => mutate(set, taskId, (st) => reconcileHistory(st, rows)),
  // Bootstrap the active turn on the submit ack (before the first stream event)
  // so cancel/answer route immediately. Setting a turn from idle means it's now
  // running (submitted, awaiting first event).
  setActivePrid: (taskId, prid) => mutate(set, taskId, (st) => ({
    ...st,
    turn: {
      activePrid: prid,
      phase: prid && st.turn.phase === 'idle' ? 'running' : st.turn.phase,
    },
  })),
}))
