/**
 * What reaches the screen when the persisted transcript and the live store
 * disagree — including the shape that broke production on 2026-10-21: a
 * conversation longer than the server's window, where history is SHORTER than
 * the store and still authoritative.
 */
import { describe, it, expect } from 'vitest'
import { mergeHistoryWithPendingSends, separateQueued } from './hydrate-history'
import {
  foldConversationHistory,
  type ConversationMessageRow,
} from '../api/use-conversation-messages'
import type { ChatMessage } from '../types'

/** The server returns the LAST `limit` rows, chronological — state-service's
 *  `order_by(seq.desc()).limit(limit)` reversed. Default limit, api-gateway. */
const SERVER_WINDOW = 1000

function row(p: Partial<ConversationMessageRow>): ConversationMessageRow {
  return {
    id: 0,
    conversation_id: 'c',
    user_id: 'u',
    project_id: 'p',
    prompt_request_id: '',
    role: '',
    kind: '',
    content: '',
    payload: null,
    attachments: null,
    seq: 0,
    turn_seq: 0,
    created_at: 0,
    ...p,
  }
}

/** One finished turn as the bridge persists it: the question, the tool calls
 *  it made, the answer, the terminal row. */
function turnRows(turn: number, firstSeq: number, tools: number): ConversationMessageRow[] {
  const prid = `r${turn}`
  const rows: ConversationMessageRow[] = [
    row({ seq: firstSeq, role: 'user', kind: 'user_message', content: `question ${turn}`, prompt_request_id: prid }),
  ]
  for (let t = 0; t < tools; t++) {
    rows.push(row({
      seq: firstSeq + 1 + t * 2, role: 'assistant', kind: 'tool_start', prompt_request_id: prid,
      payload: { tool_use_id: `${prid}-t${t}`, tool: 'Read', input: {} },
    }))
    rows.push(row({
      seq: firstSeq + 2 + t * 2, role: 'assistant', kind: 'tool_result', prompt_request_id: prid,
      payload: { tool_use_id: `${prid}-t${t}`, content: 'x', is_error: false },
    }))
  }
  rows.push(row({
    seq: firstSeq + 1 + tools * 2, role: 'assistant', kind: 'assistant_text',
    content: `answer ${turn}`, prompt_request_id: prid,
  }))
  rows.push(row({
    seq: firstSeq + 2 + tools * 2, role: 'system', kind: 'turn_complete', prompt_request_id: prid,
    payload: { model: 'sonnet' },
  }))
  return rows
}

/** A transcript of `turns` finished turns, each with `tools` tool calls. */
function transcript(turns: number, tools: number): ConversationMessageRow[] {
  const rows: ConversationMessageRow[] = []
  for (let t = 1; t <= turns; t++) rows.push(...turnRows(t, rows.length + 1, tools))
  return rows
}

/** What the server hands the UI for a conversation of this length. */
function served(rows: ConversationMessageRow[]): ChatMessage[] {
  return foldConversationHistory(rows.slice(-SERVER_WINDOW)).messages
}

const echo = (content: string): ChatMessage => ({ role: 'user', content, pendingSend: true })

describe('mergeHistoryWithPendingSends', () => {
  it('takes the persisted transcript whole when nothing local is in flight', () => {
    const history: ChatMessage[] = [
      { role: 'user', content: 'q', promptRequestId: 'r1' },
      { role: 'assistant', content: 'a', promptRequestId: 'r1' },
    ]
    expect(mergeHistoryWithPendingSends(history, undefined)).toBe(history)
    expect(mergeHistoryWithPendingSends(history, [])).toBe(history)
  })

  it('takes a SHORTER history — the server window decides its length, not staleness', () => {
    // The 2026-10-21 production defect: past the server's window the folded
    // transcript can be shorter than the store, and the old length guard read
    // that as "stale" and froze the screen for the rest of the conversation.
    const history: ChatMessage[] = [
      { role: 'user', content: 'q2', promptRequestId: 'r2' },
      { role: 'assistant', content: 'a2', promptRequestId: 'r2' },
    ]
    const live: ChatMessage[] = [
      { role: 'user', content: 'q1', promptRequestId: 'r1' },
      { role: 'assistant', content: 'a1', promptRequestId: 'r1' },
      { role: 'user', content: 'q2', promptRequestId: 'r2' },
    ]
    expect(mergeHistoryWithPendingSends(history, live)).toBe(history)
  })

  it('keeps a message the server has not taken yet', () => {
    // What the old guard was for: the optimistic echo must outlive the poll
    // that lands between the send and the persisted row.
    const pending = echo('just typed')
    expect(mergeHistoryWithPendingSends([], [pending])).toEqual([pending])
  })

  it('retires an echo when the turn it was acked with is in the transcript', () => {
    const acked: ChatMessage = { ...echo('hello'), promptRequestId: 'r7' }
    const history: ChatMessage[] = [{ role: 'user', content: 'hello', promptRequestId: 'r7' }]
    expect(mergeHistoryWithPendingSends(history, [acked])).toBe(history)
  })

  it('tells two sends of the SAME text apart — the turn id is the identity, not the content', () => {
    // The production conversation repeated one message verbatim; a content
    // match would have dropped the second echo before it was ever persisted.
    const first: ChatMessage = { ...echo('следующий пост'), promptRequestId: 'r1' }
    const second = echo('следующий пост')
    const history: ChatMessage[] = [
      { role: 'user', content: 'следующий пост', promptRequestId: 'r1' },
      { role: 'assistant', content: 'a1', promptRequestId: 'r1' },
    ]
    expect(mergeHistoryWithPendingSends(history, [first, second])).toEqual([...history, second])
  })
})

describe('a conversation longer than the server window', () => {
  it('shrinks the transcript the UI is served — the premise of the defect', () => {
    // Positive control: without this the test below could pass on code that
    // never meets a shorter history.
    const rows = transcript(100, 4)
    expect(rows.length).toBeGreaterThan(SERVER_WINDOW)
    const before = served(rows.slice(0, rows.length - 12))
    const after = served(rows)
    expect(after.length).toBeLessThan(before.length + 2)
  })

  it('still shows the answer to the message just sent', () => {
    const all = transcript(100, 4)
    const lastTurn = all.filter((r) => r.prompt_request_id === 'r100')
    const before = all.slice(0, all.length - lastTurn.length)

    // The client opens the conversation, then sends a message.
    let live = mergeHistoryWithPendingSends(served(before), undefined)
    const sent: ChatMessage = { ...echo('question 100'), promptRequestId: 'r100' }
    live = [...live, sent]

    // The turn runs and finishes; the window drops as many old rows as the
    // turn added, so the transcript the UI is served got no longer.
    const settled = served(all)
    expect(settled.length).toBeLessThanOrEqual(live.length)

    live = mergeHistoryWithPendingSends(settled, live)
    expect(live.at(-1)).toMatchObject({ role: 'assistant', content: 'answer 100' })
    expect(live.filter((m) => m.content === 'question 100')).toHaveLength(1)
  })
})


describe('a message sent while the turn ran', () => {
  const user = (content: string, prid: string, extra: Partial<ChatMessage> = {}): ChatMessage => (
    { role: 'user', content, promptRequestId: prid, ...extra }
  )

  it('holds the piece of answer streamed before the message until the transcript shows the message', () => {
    const held: ChatMessage = { role: 'assistant', content: 'answer A so far', promptRequestId: 'a', heldUntil: 'b' }
    const taken = user('also B', 'b', { pendingSend: true })
    const before = [user('question A', 'a')]

    expect(mergeHistoryWithPendingSends(before, [...before, held, taken])).toEqual([...before, held, taken])

    const after = [...before, { role: 'assistant', content: 'answer A' } as ChatMessage, user('also B', 'b')]
    expect(mergeHistoryWithPendingSends(after, [...before, held, taken])).toBe(after)
  })

  it('shows a waiting message once, below the conversation, as long as nobody has read it', () => {
    const local = user('also B', 'b', { pendingSend: true, queued: true })
    const fromHistory = user('also B', 'b', { queued: true, rowId: 3 })
    const otherTab = user('from the other tab', 'c', { queued: true, rowId: 2 })

    const split = separateQueued([user('question A', 'a'), local], [otherTab, fromHistory])
    expect(split.messages.map((m) => m.content)).toEqual(['question A'])
    expect(split.queued).toEqual([otherTab, local])

    const read = separateQueued([user('question A', 'a'), user('also B', 'b')], [fromHistory])
    expect(read.queued).toEqual([])
  })
})
