import { describe, expect, it } from 'vitest'

import {
  aliasOptimistic,
  applyLive,
  applyOptimistic,
  applyQuestionOutcome,
  applyResolution,
  applyTurnComplete,
  dropOptimistic,
  emptyTaskState,
  reconcileHistory,
  useChatStore,
  type TaskChatState,
} from './chat-store'
import type { ChatEvent } from '../types/chat-events'
import type { TaskChatMessage } from '../api/use-task-messages'


const userMsgs = (st: TaskChatState) =>
  st.events.filter((se) => se.ev.type === 'user_message')
const questions = (st: TaskChatState) =>
  st.events.filter((se) => se.ev.type === 'question_raised')

function row(p: Partial<TaskChatMessage>): TaskChatMessage {
  return {
    id: 0, task_id: 't', user_id: 'u', project_id: 'p', session_id: '',
    prompt_request_id: '', role: 'assistant', kind: 'assistant_text',
    content: '', payload: null, attachments: null, seq: 0, change_seq: 0,
    turn_seq: 0,
    created_at: 0, ...p,
  }
}


describe('chat-store reducers — dedup + turn phase', () => {
  it('applyLive dedups a discrete event by key (tool partial → complete = ONE item)', () => {
    let st = emptyTaskState()
    const partial: ChatEvent = { type: 'tool_start', id: 'tu_1', tool: 'Read', input: {} }
    const complete: ChatEvent = { type: 'tool_start', id: 'tu_1', tool: 'Read', input: { file_path: '/x' } }
    st = applyLive(st, partial, 'p1')
    st = applyLive(st, complete, 'p1')
    const tools = st.events.filter((se) => se.ev.type === 'tool_start')
    expect(tools).toHaveLength(1)
    expect((tools[0].ev as { input: unknown }).input).toEqual({ file_path: '/x' })
  })

  it('keeps a live tool_start AND its tool_result (result must not overwrite start)', () => {
    // Both carry the tool_use_id; if they shared a store key the result would
    // overwrite the start, leaving an orphan "N lines" row with no tool header.
    let st = emptyTaskState()
    st = applyLive(st, { type: 'tool_start', id: 'tu_9', tool: 'Bash', input: { command: 'ls' } }, 'p1')
    st = applyLive(st, { type: 'tool_result', id: 'tu_9', content: 'a\nb', isError: false, councilNotice: false }, 'p1')
    expect(st.events.filter((se) => se.ev.type === 'tool_start')).toHaveLength(1)
    expect(st.events.filter((se) => se.ev.type === 'tool_result')).toHaveLength(1)
  })

  it('a live event after a reconnect ADDS to the turn this socket showed, never wipes it', () => {
    // The gateway's resume_stream only RE-ATTACHES the live subscriber — the
    // prompt-event queue is a replay-less pub/sub (persistence is server-side),
    // so nothing is ever re-delivered on resume. The old "replay reset" dropped
    // the turn's whole buffer on the first event after a resume, on the
    // assumption of a full replay that no longer exists — observed live
    // 2026-08-07 (task 50952b78) as the transcript collapsing to the error
    // banner the moment the worker emitted again.
    let st = emptyTaskState()
    st = applyOptimistic(st, 'optimistic:c1', 'go', [], false)
    st = aliasOptimistic(st, 'optimistic:c1', 'p1')
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'Hello ' }, 'p1')
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'world' }, 'p1')
    st = applyLive(st, { type: 'tool_start', id: 'tu1', tool: 'Bash', input: {} }, 'p1')

    // Reconnect happens; the first NEW event after it must append, not reset.
    st = applyLive(st, { type: 'tool_result', id: 'tu1', content: 'done', isError: false, councilNotice: false }, 'p1')
    st = reconcileHistory(st, [
      row({ id: 1, seq: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'go' }),
    ])

    expect(st.events.filter((e) => e.ev.type === 'user_message')).toHaveLength(1)
    expect(st.events.filter((e) => e.ev.type === 'tool_start')).toHaveLength(1)
    expect(st.events.filter((e) => e.ev.type === 'tool_result')).toHaveLength(1)
    const text = st.events
      .filter((e) => e.ev.type === 'text_delta')
      .map((e) => (e.ev as { text: string }).text)
      .join('')
    expect(text).toBe('Hello world')
  })

  it('applyLive appends text deltas (accumulating, not deduped)', () => {
    let st = emptyTaskState()
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'Hel' }, 'p1')
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'lo' }, 'p1')
    const texts = st.events.filter((se) => se.ev.type === 'text_delta')
    expect(texts).toHaveLength(2)
  })

  it('turn phase: running on first stream event, awaiting on question, idle on complete', () => {
    let st = emptyTaskState()
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'hi' }, 'p1')
    expect(st.turn).toEqual({ phase: 'running', activePrid: 'p1' })
    st = applyLive(st, { type: 'question_raised', id: 'q1', question: '?' }, 'p1')
    expect(st.turn.phase).toBe('awaiting')
    st = applyTurnComplete(st)
    expect(st.turn).toEqual({ phase: 'idle', activePrid: null })
  })

  it('turn_complete stays running when a queued message is pending', () => {
    let st = emptyTaskState()
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'hi' }, 'p1')
    st = applyOptimistic(st, 'optimistic:c1', 'next', [], true) // queued
    st = applyTurnComplete(st)
    expect(st.turn.phase).toBe('running')
  })

  it('review_ok mentor row after turn_complete does NOT revive the finished turn', () => {
    // `review_ok` is emitted AFTER the worker turn's terminal turn_complete. It must
    // annotate the closed turn, never flip the phase back to 'running' — otherwise
    // the UI is stranded as perpetually "working" with no later event to settle it.
    let st = emptyTaskState()
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'hi' }, 'p1')
    expect(st.turn.phase).toBe('running')
    st = applyTurnComplete(st)
    expect(st.turn).toEqual({ phase: 'idle', activePrid: null })
    st = applyLive(st, {
      type: 'mentor_message', id: 'mentor:p1:abc', variant: 'review_ok',
      content: 'Mentor watched this turn — no concerns.',
    }, 'p1')
    expect(st.turn).toEqual({ phase: 'idle', activePrid: null }) // stays settled
    // ...and the row is still recorded so it renders — just non-activating.
    expect(st.events.some((se) => se.ev.type === 'mentor_message')).toBe(true)
  })

  it('question_raised AFTER turn_complete does NOT revive the turn (no input wedge)', () => {
    // Restart-race artifact: the agent is restarted while a turn is paused on a
    // question; a buffered `question_raised` is flushed AFTER `turn_complete`. It
    // must NOT flip the settled turn back to 'awaiting' (which gated the chat input
    // forever and routed answers to a dead turn).
    let st = emptyTaskState()
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'working' }, 'p1')
    expect(st.turn.phase).toBe('running')
    st = applyTurnComplete(st)
    expect(st.turn).toEqual({ phase: 'idle', activePrid: null })
    st = applyLive(st, { type: 'question_raised', id: 'q_late', question: '?' }, 'p1')
    expect(st.turn).toEqual({ phase: 'idle', activePrid: null }) // stays settled, input free
    // The question still renders as a (historical) row — it's just non-gating.
    expect(st.events.some((se) => se.ev.type === 'question_raised')).toBe(true)
  })
})


describe('chat-store reducers — optimistic + ack', () => {
  it('aliasOptimistic re-keys the optimistic message to its prid', () => {
    let st = emptyTaskState()
    st = applyOptimistic(st, 'optimistic:c1', 'hello', [], false)
    expect(userMsgs(st)[0].turnId).toBe('optimistic:c1')
    st = aliasOptimistic(st, 'optimistic:c1', 'p1')
    expect(userMsgs(st)[0].turnId).toBe('p1')
    expect(userMsgs(st)[0].key).toBe('p1')
    expect((userMsgs(st)[0].ev as { id: string }).id).toBe('p1')
    expect(st.aliases['optimistic:c1']).toBe('p1')
  })

  it('dropOptimistic removes a message the server never took, and idles the turn', () => {
    // A submit that failed on both transports must leave no bubble behind: the
    // text goes back to the composer, and a row claiming a message the backend
    // never saw is the same lie in the other direction.
    let st = emptyTaskState()
    st = applyOptimistic(st, 'optimistic:c1', 'hello', [], false)
    expect(st.turn.phase).toBe('running')
    st = dropOptimistic(st, 'optimistic:c1')
    expect(userMsgs(st)).toHaveLength(0)
    expect(st.turn).toEqual({ phase: 'idle', activePrid: null })
  })

  it('dropOptimistic leaves a turn that is genuinely running alone', () => {
    // Interjection: a send that fails mid-turn must not cancel the turn the
    // worker is still driving.
    let st = emptyTaskState()
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'working' }, 'p1')
    st = applyOptimistic(st, 'optimistic:c2', 'and also', [], true)
    st = dropOptimistic(st, 'optimistic:c2')
    expect(userMsgs(st)).toHaveLength(0)
    expect(st.turn.activePrid).toBe('p1')
    expect(st.turn.phase).toBe('running')
  })

  it('dropOptimistic never touches a message the server already acked', () => {
    let st = emptyTaskState()
    st = applyOptimistic(st, 'optimistic:c1', 'hello', [], false)
    st = aliasOptimistic(st, 'optimistic:c1', 'p1')
    st = dropOptimistic(st, 'optimistic:c1')
    expect(userMsgs(st)).toHaveLength(1)
  })
})


describe('chat-store reducers — reconcileHistory (per-turn merge, no dup)', () => {
  it('a question that streamed live AND is in settled history renders ONCE', () => {
    // Live: turn p1 streamed a question. Then it completed and history (with the
    // question + its turn_complete) is hydrated → the settled turn is taken from
    // history, the live copy dropped → exactly one question.
    let st = emptyTaskState()
    st = applyLive(st, { type: 'question_raised', id: 'q_7', question: '?' }, 'p1')
    expect(questions(st)).toHaveLength(1)
    const history: TaskChatMessage[] = [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'go' }),
      row({ id: 2, kind: 'question_raised', prompt_request_id: 'p1', content: '?', payload: { question_id: 'q_7' } }),
      row({ id: 3, kind: 'turn_complete', prompt_request_id: 'p1' }),
    ]
    st = reconcileHistory(st, history)
    expect(questions(st)).toHaveLength(1) // NOT two
  })

  it('switch-and-back: an abandoned old non-terminal turn stays chronological (not at bottom)', () => {
    // Repro of the task switch-and-back dup/disorder: the store kept live events
    // from the first visit, including an OLD turn (pOld) that streamed but never
    // got a turn_complete (a 0-event / abandoned turn), plus a NEWER turn (pNew)
    // that completed after it. The task is now idle. On re-hydrate, pOld must come
    // from HISTORY at its chronological position — NOT be live-carried and appended
    // after pNew (which resurfaced old messages at the bottom).
    let st = emptyTaskState()
    st = applyLive(st, { type: 'text_delta', id: 'pOld:t', text: 'OLD turn text' }, 'pOld')
    st = applyLive(st, { type: 'text_delta', id: 'pNew:t', text: 'NEW turn text' }, 'pNew')
    st = applyTurnComplete(st) // task went idle (phase idle, activePrid null)
    expect(st.turn.phase).toBe('idle')
    const history: TaskChatMessage[] = [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'pOld', role: 'user', content: 'old ask' }),
      row({ id: 2, kind: 'assistant_text', prompt_request_id: 'pOld', role: 'assistant', content: 'OLD turn text' }),
      // pOld has NO turn_complete — abandoned/0-event turn
      row({ id: 3, kind: 'user_message', prompt_request_id: 'pNew', role: 'user', content: 'new ask' }),
      row({ id: 4, kind: 'assistant_text', prompt_request_id: 'pNew', role: 'assistant', content: 'NEW turn text' }),
      row({ id: 5, kind: 'turn_complete', prompt_request_id: 'pNew' }),
    ]
    st = reconcileHistory(st, history)
    const order = st.events.map((se) => se.turnId)
    expect(order.lastIndexOf('pOld')).toBeLessThan(order.indexOf('pNew')) // chronological
    const oldText = st.events.filter(
      (se) => se.ev.type === 'text_delta' && (se.ev as { text: string }).text === 'OLD turn text',
    )
    expect(oldText).toHaveLength(1) // not duplicated
  })

  it('preserves an un-acked optimistic message across hydration (no vanish)', () => {
    // Optimistic message under a clientId not present in history → preserved.
    let st = emptyTaskState()
    st = applyOptimistic(st, 'optimistic:c1', 'typed but not sent yet', [], false)
    const history: TaskChatMessage[] = [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'pX', role: 'user', content: 'older turn' }),
      row({ id: 2, kind: 'turn_complete', prompt_request_id: 'pX' }),
    ]
    st = reconcileHistory(st, history)
    const contents = userMsgs(st).map((se) => (se.ev as { content: string }).content)
    expect(contents).toContain('typed but not sent yet')
    expect(contents).toContain('older turn')
  })

  it('does NOT replace an in-flight turn with lagging partial history (live tool pair survives)', () => {
    // Live store has a folded tool pair for the still-streaming turn p1. A
    // mid-stream refetch returns only the tool_start persisted so far (the
    // result hasn't been written yet) and p1 has NO terminal. The live pair must
    // survive — replacing with the partial history would orphan the result
    // ("N lines" with no header) and could double the text.
    let st = emptyTaskState()
    st = applyLive(st, { type: 'tool_start', id: 'tu_1', tool: 'Bash', input: {} }, 'p1')
    st = applyLive(st, { type: 'tool_result', id: 'tu_1', content: 'x\ny', isError: false, councilNotice: false }, 'p1')
    const partial: TaskChatMessage[] = [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'go' }),
      row({ id: 2, kind: 'tool_start', prompt_request_id: 'p1', payload: { tool_use_id: 'tu_1', tool: 'Bash' } }),
    ]
    st = reconcileHistory(st, partial)
    expect(st.events.filter((se) => se.ev.type === 'tool_start')).toHaveLength(1)
    expect(st.events.filter((se) => se.ev.type === 'tool_result')).toHaveLength(1)
  })

  it('a turn not yet in history: keyed events render now, text waits for the next poll', () => {
    // The brand-new turn p2 has no persisted rows yet. Keyed live events can be
    // deduped against future history rows (their key is stable), so they render
    // at once; keyless text deltas have no stable id to match a persisted row
    // against, so they wait one poll (<=1s) for history instead of risking
    // doubled text. Server-side persistence sees every event, so the wait is
    // safe.
    let st = emptyTaskState()
    st = applyLive(st, { type: 'tool_start', id: 'tu7', tool: 'Bash', input: {} }, 'p2')
    st = applyLive(st, { type: 'text_delta', id: 'p2:text', text: 'streaming now' }, 'p2')
    const history: TaskChatMessage[] = [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'done turn' }),
      row({ id: 2, kind: 'turn_complete', prompt_request_id: 'p1' }),
    ]
    st = reconcileHistory(st, history)
    expect(st.events.filter((se) => se.ev.type === 'tool_start')).toHaveLength(1)
    expect(st.events.filter((se) => se.ev.type === 'text_delta')).toHaveLength(0)

    // Next poll persists the text; history owns it, exactly once, and the keyed
    // event collapses onto its row.
    st = reconcileHistory(st, [
      ...history,
      row({ id: 3, kind: 'assistant_text', prompt_request_id: 'p2', content: 'streaming now' }),
      row({ id: 4, kind: 'tool_start', prompt_request_id: 'p2', payload: { tool_use_id: 'tu7', tool: 'Bash' } }),
    ])
    const texts = st.events
      .filter((se) => se.ev.type === 'text_delta')
      .map((se) => (se.ev as { text: string }).text)
    expect(texts).toEqual(['streaming now'])
    expect(st.events.filter((se) => se.ev.type === 'tool_start')).toHaveLength(1)
  })

  it('an abandoned earlier turn does NOT read as in-flight when a later turn ended', () => {
    // Turn p1 was interrupted (no terminal) and superseded by p2 which errored.
    // Nothing is in flight — the chat must be idle, not "streaming" forever.
    let st = emptyTaskState()
    const history: TaskChatMessage[] = [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'a' }),
      row({ id: 2, kind: 'tool_start', prompt_request_id: 'p1', payload: { tool_use_id: 'tu1', tool: 'Read' } }),
      row({ id: 3, kind: 'user_message', prompt_request_id: 'p2', role: 'user', content: 'status?' }),
      row({ id: 4, kind: 'error', prompt_request_id: 'p2', content: 'boom' }),
    ]
    st = reconcileHistory(st, history)
    expect(st.turn).toEqual({ phase: 'idle', activePrid: null })
  })

  it('seeds resolutions from history', () => {
    let st = emptyTaskState()
    const history: TaskChatMessage[] = [
      row({ id: 1, kind: 'question_raised', prompt_request_id: 'p1', content: '?', payload: { question_id: 'q_7' } }),
      row({ id: 2, kind: 'question_answered', prompt_request_id: 'p1', role: 'user', content: 'opt A', payload: { question_id: 'q_7' } }),
    ]
    st = reconcileHistory(st, history)
    expect(st.resolutions.question['q_7']).toEqual({
      answer: 'opt A', status: 'submitted', message: undefined,
    })
  })

  it('settles a card whose answer had to start a new turn', () => {
    // `resumed` is the one status no runner will ever confirm: nothing was left
    // to confirm it. History is the only place it survives a reload, so a card
    // left on `submitted` would wait for a verdict nobody is computing.
    let st = emptyTaskState()
    const history: TaskChatMessage[] = [
      row({ id: 1, kind: 'question_raised', prompt_request_id: 'p1', content: '?', payload: { question_id: 'q_7' } }),
      row({
        id: 2, kind: 'question_answered', prompt_request_id: 'p1', role: 'user', content: 'opt A',
        payload: { question_id: 'q_7', resumed_as_new_turn: true, resumed_prompt_request_id: 'p2' },
      }),
    ]
    st = reconcileHistory(st, history)
    expect(st.resolutions.question['q_7']).toEqual({
      answer: 'opt A', status: 'resumed', message: undefined,
    })
  })

  it('takes the runner verdict over the bare fact that an answer landed', () => {
    // "The answer reached the server" and "the answer worked" are different
    // claims, and a card that only knows the first showed a green tick over a
    // sign-in that had failed (2026-08-18, task 0b5ef2ec).
    let st = emptyTaskState()
    const history: TaskChatMessage[] = [
      row({ id: 1, kind: 'question_raised', prompt_request_id: 'p1', content: '?', payload: { question_id: 'q_7' } }),
      row({ id: 2, kind: 'question_answered', prompt_request_id: 'p1', role: 'user', content: 'a link', payload: { question_id: 'q_7' } }),
      row({ id: 3, kind: 'question_outcome', prompt_request_id: 'p1', content: 'That is the sign-in link, not the code.', payload: { question_id: 'q_7', status: 'rejected' } }),
    ]
    st = reconcileHistory(st, history)
    expect(st.resolutions.question['q_7']).toEqual({
      answer: 'a link',
      status: 'rejected',
      message: 'That is the sign-in link, not the code.',
    })
  })

  it('does not let a re-polled answer row undo a verdict', () => {
    // History replays the answer row on every poll; if it reset the status the
    // card would fall back to "checking" forever.
    let st = emptyTaskState()
    st = applyQuestionOutcome(st, 'q_7', 'accepted', 'Signed in.')
    st = applyResolution(st, 'question', 'q_7', 'the-code')
    expect(st.resolutions.question['q_7'].status).toBe('accepted')
  })

  it('settles a stale-running turn that completed while the tab was away', () => {
    // Regression: the turn was streaming (phase running, activePrid p1) when the
    // user navigated off. It completed server-side while away, so the live
    // turn_complete was missed but its full rows + terminal are now in history.
    // The stale `running` must NOT make p1 read as in-flight (which would skip
    // its terminal/full rows and strand the spinner forever) — the completed
    // answer must hydrate and the phase must settle to idle.
    let st = emptyTaskState()
    st = applyOptimistic(st, 'ck1', 'hi', [], false)
    st = aliasOptimistic(st, 'ck1', 'p1')
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'LIVE_PARTIAL' }, 'p1')
    expect(st.turn).toEqual({ phase: 'running', activePrid: 'p1' })

    const history: TaskChatMessage[] = [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'hi' }),
      row({ id: 2, kind: 'assistant_text', prompt_request_id: 'p1', content: 'FULL_ANSWER' }),
      row({ id: 3, kind: 'turn_complete', prompt_request_id: 'p1' }),
    ]
    st = reconcileHistory(st, history)

    // Phase settled — no perpetual "running".
    expect(st.turn).toEqual({ phase: 'idle', activePrid: null })
    // The completed answer hydrated from history; the stale live partial dropped.
    const texts = st.events
      .filter((se) => se.ev.type === 'text_delta')
      .map((se) => (se.ev as { text: string }).text)
    expect(texts).toContain('FULL_ANSWER')
    expect(texts).not.toContain('LIVE_PARTIAL')
  })

  it('an in-flight turn NOT live-streamed here is taken from HISTORY (single source / fan-out)', () => {
    // Fresh tab / reload: no live stream on this socket. The poll must surface
    // the running turn's in-flight text from history — the bug was that a turn
    // merely DERIVED from history got skipped as "live" and never updated.
    let st = emptyTaskState()
    const history = [
      row({ id: 1, seq: 1, prompt_request_id: 'p1', kind: 'user_message', role: 'user', content: 'hi' }),
      row({ id: 2, seq: 2, prompt_request_id: 'p1', kind: 'assistant_text', content: 'IN_FLIGHT_FROM_POLL' }),
    ]
    st = reconcileHistory(st, history)
    expect(st.turn.phase).toBe('running')   // derived from history (no terminal)
    expect(st.liveStreamPrid).toBeNull()     // we never streamed it
    const texts = st.events
      .filter((se) => se.ev.type === 'text_delta')
      .map((se) => (se.ev as { text: string }).text)
    expect(texts).toContain('IN_FLIGHT_FROM_POLL')
  })

  it('a mid-turn interjection renders AFTER the streaming turn, never above it', () => {
    // Repro 2026-08-06 (task 50952b78): turn p1 streaming live, the human speaks
    // into it — the interjection becomes its OWN turn p2, persisted mid-turn. The
    // streamed turn's history rows are skipped wholesale (the live buffer is the
    // source), and that buffer was appended AFTER every other turn's history rows —
    // so the interjection's row, the only "other turn" in history, rendered at the
    // TOP of the chat, above the very question it interrupted. The live turn's
    // block belongs at its chronological slot, before the turn it precedes.
    let st = emptyTaskState()
    st = applyOptimistic(st, 'optimistic:c1', 'original question', [], false)
    st = aliasOptimistic(st, 'optimistic:c1', 'p1')
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'working' }, 'p1')
    expect(st.liveStreamPrid).toBe('p1')
    // Mid-turn voice: queued send, acked to its own prid; the running turn keeps
    // activePrid (events drive it).
    st = applyOptimistic(st, 'optimistic:c2', 'wait — why the bridge?', [], true)
    st = aliasOptimistic(st, 'optimistic:c2', 'p2')
    expect(st.turn.activePrid).toBe('p1')

    const history: TaskChatMessage[] = [
      row({ id: 1, seq: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'original question' }),
      row({ id: 2, seq: 2, kind: 'assistant_text', prompt_request_id: 'p1', content: 'working' }),
      row({ id: 3, seq: 3, kind: 'user_message', prompt_request_id: 'p2', role: 'user', content: 'wait — why the bridge?' }),
    ]
    st = reconcileHistory(st, history)

    const order = st.events.map((se) => se.turnId)
    expect(order.lastIndexOf('p1')).toBeLessThan(order.indexOf('p2'))
    expect(userMsgs(st)).toHaveLength(2) // both questions, once each
  })

  it('the buffer owns the streamed turn ONLY when this socket saw the turn born', () => {
    // The live buffer is authoritative for the streamed turn only if it holds
    // the turn's own user message (this socket sent it — the buffer carries the
    // turn from its first event). Then lagging history for it is skipped.
    let st = emptyTaskState()
    st = applyOptimistic(st, 'optimistic:c1', 'hi', [], false)
    st = aliasOptimistic(st, 'optimistic:c1', 'p1')
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'LIVE_TAIL' }, 'p1')
    expect(st.liveStreamPrid).toBe('p1')
    const history = [
      row({ id: 1, seq: 1, prompt_request_id: 'p1', kind: 'user_message', role: 'user', content: 'hi' }),
      row({ id: 2, seq: 2, prompt_request_id: 'p1', kind: 'assistant_text', content: 'HISTORY_LAGGED' }),
    ]
    st = reconcileHistory(st, history)
    const texts = st.events
      .filter((se) => se.ev.type === 'text_delta')
      .map((se) => (se.ev as { text: string }).text)
    expect(texts).toContain('LIVE_TAIL')        // live buffer kept
    expect(texts).not.toContain('HISTORY_LAGGED') // lagging history for the owned turn skipped
  })

  it('a reload mid-turn keeps the persisted turn; a new live event merges, never collapses', () => {
    // Repro 2026-08-07 (task 50952b78): the tab reloaded while turn p2 ran. The
    // re-attached subscriber delivered the worker's next event, which flipped
    // liveStreamPrid to p2 — and the old wholesale "skip the streamed turn's
    // history" then hid every persisted p2 row, collapsing the transcript to
    // the previous turn's error banner ("new messages appear and vanish").
    // The live buffer is only a SUFFIX here: history stays authoritative for
    // the turn; a keyed live event renders at once unless history has it.
    const history = [
      row({ id: 1, seq: 1, kind: 'user_message', prompt_request_id: 'p2', role: 'user', content: 'go' }),
      row({ id: 2, seq: 2, kind: 'assistant_text', prompt_request_id: 'p2', content: 'working' }),
      row({ id: 3, seq: 3, kind: 'tool_start', prompt_request_id: 'p2', payload: { tool_use_id: 'tu1', tool: 'Bash', input: {} } }),
    ]
    let st = reconcileHistory(emptyTaskState(), history)
    expect(st.turn.activePrid).toBe('p2') // derived in-flight from history

    // Re-attached subscriber: a re-delivered keyed event + a fresh one.
    st = applyLive(st, { type: 'tool_start', id: 'tu1', tool: 'Bash', input: { command: 'ls' } }, 'p2')
    st = applyLive(st, { type: 'tool_result', id: 'tu9', content: 'fresh', isError: false, councilNotice: false }, 'p2')
    st = reconcileHistory(st, history)

    expect(userMsgs(st)).toHaveLength(1) // the persisted turn is intact
    expect(st.events.filter((se) => se.ev.type === 'text_delta')).toHaveLength(1)
    expect(st.events.filter((se) => se.ev.type === 'tool_start')).toHaveLength(1) // no dup
    expect(st.events.filter((se) => se.ev.type === 'tool_result')).toHaveLength(1) // fresh merged
  })

  it('a live event racing ahead of the first poll must not hide the persisted turn', () => {
    // Load race: the re-attached subscriber delivers a worker event BEFORE the
    // first history poll lands. liveStreamPrid flips on, and the old wholesale
    // skip then treated the (still-empty) live buffer as the turn's source —
    // every persisted row of the turn vanished behind the previous turn's
    // terminal banner. History must stay the source for a turn the buffer
    // never carried from birth.
    let st = emptyTaskState()
    st = applyLive(st, { type: 'tool_result', id: 'tu9', content: 'fresh', isError: false, councilNotice: false }, 'p2')
    expect(st.liveStreamPrid).toBe('p2')
    st = reconcileHistory(st, [
      row({ id: 1, seq: 1, kind: 'user_message', prompt_request_id: 'p2', role: 'user', content: 'go' }),
      row({ id: 2, seq: 2, kind: 'assistant_text', prompt_request_id: 'p2', content: 'working' }),
      row({ id: 3, seq: 3, kind: 'tool_start', prompt_request_id: 'p2', payload: { tool_use_id: 'tu1', tool: 'Bash', input: {} } }),
    ])
    expect(userMsgs(st)).toHaveLength(1)
    expect(st.events.filter((se) => se.ev.type === 'text_delta')).toHaveLength(1)
    expect(st.events.filter((se) => se.ev.type === 'tool_start')).toHaveLength(1)
    expect(st.events.filter((se) => se.ev.type === 'tool_result')).toHaveLength(1)
  })

  it('a reload mid-turn renders a fresh text chunk exactly once, once history persists it', () => {
    // Keyless deltas can't be deduped by key, so on a suffix buffer they wait
    // for history (<= one poll) instead of risking doubled text.
    const history = [
      row({ id: 1, seq: 1, kind: 'user_message', prompt_request_id: 'p2', role: 'user', content: 'go' }),
      row({ id: 2, seq: 2, kind: 'assistant_text', prompt_request_id: 'p2', content: 'working' }),
    ]
    let st = reconcileHistory(emptyTaskState(), history)
    st = applyLive(st, { type: 'text_delta', id: 'p2:text', text: ' more' }, 'p2')
    st = reconcileHistory(st, history)
    // Not doubled: the unpersisted chunk defers to history (one poll of latency).
    expect(st.events.filter((se) => se.ev.type === 'text_delta')).toHaveLength(1)

    // Next poll carries the chunk; history now owns both, still no dup.
    st = reconcileHistory(st, [
      ...history,
      row({ id: 3, seq: 3, kind: 'assistant_text', prompt_request_id: 'p2', content: ' more' }),
    ])
    const texts = st.events
      .filter((se) => se.ev.type === 'text_delta')
      .map((se) => (se.ev as { text: string }).text)
    expect(texts).toEqual(['working', ' more'])
  })
})


describe('chat-store (zustand) — per-task isolation survives a switch', () => {
  it('an optimistic message in task A is still there after touching task B', () => {
    const s = useChatStore.getState()
    s.optimistic('task-A', 'optimistic:c1', 'message in A', [], false)
    // "Switch" to B and stream something there.
    s.live('task-B', { type: 'text_delta', id: 'pB:text', text: 'B work' }, 'pB')
    // Switch back to A — its slice is intact (never cleared).
    const a = useChatStore.getState().byTask['task-A']
    expect(a.events.some((se) => (se.ev as { content?: string }).content === 'message in A')).toBe(true)
  })
})


describe('applyResolution', () => {
  it('records permission + question answers', () => {
    let st = emptyTaskState()
    st = applyResolution(st, 'permission', 'perm_3', 'deny')
    st = applyResolution(st, 'question', 'q_7', 'my answer')
    expect(st.resolutions.permission['perm_3']).toBe('deny')
    expect(st.resolutions.question['q_7']).toEqual({
      answer: 'my answer', status: 'submitted', message: undefined,
    })
  })
})


describe('a phase that nothing supports', () => {
  it('stops running when the queued turn behind it never arrives', () => {
    // `applyTurnComplete` keeps `running` while a queued message waits for its
    // own turn, and clears activePrid. When that turn never comes — the agent
    // took the message and dropped it — every repair below was keyed on an
    // active prid, so nothing could ever clear the phase and the working dots
    // spun for thirty minutes (2026-08-18, task 0b5ef2ec).
    let st = emptyTaskState()
    st = applyOptimistic(st, 'ck1', 'first', [], false)
    st = aliasOptimistic(st, 'ck1', 'p1')
    st = applyOptimistic(st, 'ck2', 'second', [], true)  // queued behind p1
    st = applyTurnComplete(st)
    expect(st.turn).toEqual({ phase: 'running', activePrid: null })

    // History knows about p1 and its terminal, and nothing else is open.
    st = reconcileHistory(st, [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'first' }),
      row({ id: 2, kind: 'turn_complete', prompt_request_id: 'p1', role: 'system', content: '' }),
    ])

    expect(st.turn.phase).toBe('idle')
  })
})


describe('which turns actually started', () => {
  it('a queued message behind a finished turn is not started', () => {
    // The exact shape of the 2026-08-18 spinner: turn A completes, B waits.
    let st = emptyTaskState()
    st = applyOptimistic(st, 'ck1', 'first', [], false)
    st = aliasOptimistic(st, 'ck1', 'p1')
    st = applyLive(st, { type: 'text_delta', id: 'p1:text', text: 'hi' }, 'p1')
    st = applyOptimistic(st, 'ck2', 'second', [], true)
    st = applyTurnComplete(st)

    expect(st.turn.phase).toBe('running')      // a message is still pending…
    expect(st.turn.activePrid).toBeNull()      // …but nothing is executing
    expect(st.startedTurns.has('p1')).toBe(true)
  })

  it('real output marks the turn started', () => {
    let st = emptyTaskState()
    st = applyLive(st, { type: 'tool_start', id: 't1', tool: 'Read', input: {} }, 'p1')
    expect(st.startedTurns.has('p1')).toBe(true)
  })

  it('a sign-in card or a warning does NOT mark a turn started', () => {
    // These are precisely what a turn emits when it is NOT doing the work it
    // was sent to do; counting them would restore the lie in a new place.
    let st = emptyTaskState()
    st = applyLive(st, {
      type: 'question_raised', id: 'q1', question: '{"kind":"reauth","authorize_url":"https://x"}',
    }, 'p1')
    st = applyLive(st, {
      type: 'warning', message: 'sign-in open elsewhere', code: 'reauth_in_progress',
    }, 'p1')
    expect(st.startedTurns.has('p1')).toBe(false)
  })

  it('derives started turns from history after a reload', () => {
    // `session_started` is never persisted, so hydration reads the output only
    // a started runner can leave behind.
    let st = emptyTaskState()
    st = reconcileHistory(st, [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'hi' }),
      row({ id: 2, kind: 'assistant_text', prompt_request_id: 'p1', content: 'answer' }),
      row({ id: 3, kind: 'user_message', prompt_request_id: 'p2', role: 'user', content: 'second' }),
    ])
    expect(st.startedTurns.has('p1')).toBe(true)
    expect(st.startedTurns.has('p2')).toBe(false)
  })

  it('a turn waiting on a sign-in stays not-started across a reload', () => {
    let st = emptyTaskState()
    st = reconcileHistory(st, [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'hi' }),
      row({ id: 2, kind: 'warning', prompt_request_id: 'p1', role: 'system', content: 'card open elsewhere', payload: { code: 'reauth_in_progress' } }),
    ])
    expect(st.turn.phase).toBe('running')       // it IS in flight…
    expect(st.startedTurns.has('p1')).toBe(false)  // …and it is NOT working
  })
})


describe('a card its own turn has already answered', () => {
  const card = (id: number, prid: string, qid: string) =>
    row({ id, kind: 'question_raised', prompt_request_id: prid,
      content: '{"kind":"reauth","authorize_url":"https://x"}', payload: { question_id: qid } })

  it('settles when the verdict row is there', () => {
    let st = emptyTaskState()
    st = reconcileHistory(st, [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'go' }),
      card(2, 'p1', 'q1'),
      row({ id: 3, kind: 'question_answered', prompt_request_id: 'p1', role: 'user', content: 'abc#def', payload: { question_id: 'q1' } }),
      row({ id: 4, kind: 'question_outcome', prompt_request_id: 'p1', content: 'Signed in.', payload: { question_id: 'q1', status: 'accepted' } }),
    ])
    expect(st.resolutions.question['q1']?.status).toBe('accepted')
  })

  it('settles even when the verdict never arrived, because the turn worked', () => {
    // The 2026-08-18 shape: one browser saw "signed in", another sat on
    // "checking the sign-in code…" while the answer streamed into both. The
    // work could not exist unless the sign-in gate had opened, so history
    // settles the card without the event.
    let st = emptyTaskState()
    st = reconcileHistory(st, [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'go' }),
      card(2, 'p1', 'q1'),
      row({ id: 3, kind: 'question_answered', prompt_request_id: 'p1', role: 'user', content: 'abc#def', payload: { question_id: 'q1' } }),
      row({ id: 4, kind: 'question_outcome', prompt_request_id: 'p1', content: 'Checking…', payload: { question_id: 'q1', status: 'checking' } }),
      row({ id: 5, kind: 'mentor_message', prompt_request_id: 'p1', content: 'guidance', payload: { variant: 'improved' } }),
    ])
    expect(st.resolutions.question['q1']?.status).toBe('accepted')
  })

  it('does NOT invent a success from a bare terminal', () => {
    // A refused sign-in ends the turn with no work at all. Treating "the turn
    // ended" as confirmation would put the green tick back over a failure —
    // the exact defect this whole change removed.
    let st = emptyTaskState()
    st = reconcileHistory(st, [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'go' }),
      card(2, 'p1', 'q1'),
      row({ id: 3, kind: 'question_answered', prompt_request_id: 'p1', role: 'user', content: 'a link', payload: { question_id: 'q1' } }),
      row({ id: 4, kind: 'turn_complete', prompt_request_id: 'p1', role: 'system', content: '' }),
    ])
    expect(st.resolutions.question['q1']?.status).toBe('submitted')
  })

  it('never overrides an explicit refusal', () => {
    let st = emptyTaskState()
    st = reconcileHistory(st, [
      row({ id: 1, kind: 'user_message', prompt_request_id: 'p1', role: 'user', content: 'go' }),
      card(2, 'p1', 'q1'),
      row({ id: 3, kind: 'question_outcome', prompt_request_id: 'p1', content: 'That is the link, not the code.', payload: { question_id: 'q1', status: 'rejected' } }),
      row({ id: 4, kind: 'assistant_text', prompt_request_id: 'p1', content: 'later work' }),
    ])
    expect(st.resolutions.question['q1']?.status).toBe('rejected')
  })
})
