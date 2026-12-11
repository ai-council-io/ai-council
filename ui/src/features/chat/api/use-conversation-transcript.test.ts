/**
 * The accumulating transcript cache: a tail, deltas on top, older pages below.
 *
 * Mirrors the task transcript's contract (ADR-085,
 * `knowledge/note/288df869b8fb49548f01def7b1af5518`), which this chat did not
 * have: it re-read the last 1000 rows every poll and silently showed whatever
 * fitted, so a conversation past that length lost its head with nothing saying
 * so (production, 2026-10-21).
 *
 * The rules under test are the ones that cost the workspace real defects:
 * merge by `id` and never by `seq`; a delta row from below the loaded window
 * is dropped rather than spliced into a hole; a page that overlaps what is
 * already held must not double it; and the cursor advances even when a poll
 * brings nothing.
 */
import { describe, it, expect } from 'vitest'
import {
  fromResponse,
  mergeDelta,
  prependPage,
  type ConversationMessagesResponse,
  type ConversationMessageRow,
  type ConversationTranscript,
} from './use-conversation-messages'

function row(over: Partial<ConversationMessageRow> = {}): ConversationMessageRow {
  return {
    id: over.seq ?? 1,
    conversation_id: 'c',
    user_id: 'u',
    project_id: 'p',
    prompt_request_id: 'r1',
    role: 'assistant',
    kind: 'assistant_text',
    content: '',
    payload: null,
    attachments: null,
    seq: 1,
    turn_seq: 0,
    created_at: 0,
    ...over,
  }
}

function resp(
  messages: ConversationMessageRow[],
  over: Partial<ConversationMessagesResponse> = {},
): ConversationMessagesResponse {
  return {
    messages,
    has_more_before: false,
    oldest_seq: messages[0]?.seq ?? 0,
    latest_seq: messages[messages.length - 1]?.seq ?? 0,
    total_count: messages.length,
    ...over,
  }
}

function transcript(over: Partial<ConversationTranscript> = {}): ConversationTranscript {
  const rows = over.rows ?? [row({ seq: 10, id: 10 }), row({ seq: 11, id: 11 })]
  return {
    rows,
    hasMoreBefore: true,
    oldestSeq: rows[0]?.seq ?? 0,
    latestSeq: rows[rows.length - 1]?.seq ?? 0,
    totalCount: 100,
    ...over,
  }
}

describe('fromResponse', () => {
  it('carries how much history sits above the window', () => {
    const t = fromResponse(resp([row({ seq: 90, id: 90 }), row({ seq: 91, id: 91 })], {
      has_more_before: true, oldest_seq: 90, latest_seq: 91, total_count: 1086,
    }))
    expect(t.rows.map((r) => r.seq)).toEqual([90, 91])
    expect(t.hasMoreBefore).toBe(true)
    expect(t.oldestSeq).toBe(90)
    expect(t.latestSeq).toBe(91)
    expect(t.totalCount).toBe(1086)
  })
})

describe('mergeDelta', () => {
  it('an idle poll advances the cursor and leaves the rows alone', () => {
    const current = transcript()
    const next = mergeDelta(current, resp([], { latest_seq: 11, total_count: 100 }))
    expect(next.rows).toBe(current.rows)   // identity: no re-render, no re-fold
    expect(next.latestSeq).toBe(11)
    expect(next.hasMoreBefore).toBe(true)  // a delta says nothing about the head
  })

  it('appends what arrived since the last look', () => {
    const next = mergeDelta(
      transcript(),
      resp([row({ seq: 12, id: 12, content: 'the answer' })], { total_count: 101 }),
    )
    expect(next.rows.map((r) => r.seq)).toEqual([10, 11, 12])
    expect(next.latestSeq).toBe(12)
    expect(next.totalCount).toBe(101)
  })

  it('merges by id, so a row delivered twice renders once', () => {
    const current = transcript()
    const next = mergeDelta(current, resp([row({ seq: 11, id: 11, content: 'again' })]))
    expect(next.rows).toHaveLength(2)
    expect(next.rows[1].content).toBe('again')
  })

  it('drops a row from below the loaded window instead of opening a hole', () => {
    const current = transcript({
      rows: [row({ seq: 100, id: 100 }), row({ seq: 101, id: 101 })], oldestSeq: 100,
    })
    const next = mergeDelta(current, resp([row({ seq: 3, id: 3 })], { latest_seq: 101 }))
    expect(next.rows.map((r) => r.id)).toEqual([100, 101])
    expect(next.latestSeq).toBe(101)
  })

  it('never moves the cursor backwards', () => {
    const current = transcript({ latestSeq: 40 })
    expect(mergeDelta(current, resp([], { latest_seq: 5 })).latestSeq).toBe(40)
  })
})

describe('prependPage', () => {
  it('splices older rows above, in seq order', () => {
    const next = prependPage(
      transcript(),
      resp([row({ seq: 8, id: 8 }), row({ seq: 9, id: 9 })], { has_more_before: true }),
    )
    expect(next.rows.map((r) => r.seq)).toEqual([8, 9, 10, 11])
    expect(next.oldestSeq).toBe(8)
    expect(next.hasMoreBefore).toBe(true)
  })

  it('closes the door when the page reached the first row', () => {
    const next = prependPage(
      transcript(),
      resp([row({ seq: 1, id: 1 })], { has_more_before: false }),
    )
    expect(next.hasMoreBefore).toBe(false)
  })

  it('an overlapping page does not double what is already held', () => {
    const next = prependPage(
      transcript(),
      resp([row({ seq: 9, id: 9 }), row({ seq: 10, id: 10 })]),
    )
    expect(next.rows.map((r) => r.id)).toEqual([9, 10, 11])
  })

  it('keeps a row a poll added while the page was in flight', () => {
    const current = transcript({
      rows: [row({ seq: 10, id: 10 }), row({ seq: 11, id: 11 }), row({ seq: 12, id: 12 })],
    })
    const next = prependPage(current, resp([row({ seq: 9, id: 9 })]))
    expect(next.rows.map((r) => r.id)).toEqual([9, 10, 11, 12])
  })
})
