import { describe, expect, it } from 'vitest'
import {
  fromResponse,
  latestTaskTurnInFlight,
  mergeDelta,
  prependPage,
  type TaskChatMessage,
  type TaskChatMessagesResponse,
  type TaskChatTranscript,
} from './use-task-messages'

// --------------------------------------------------------------------------- #
// The transcript cache: it accumulates, and the two ways that can go wrong    #
// are a row rendered twice and a row silently missing. Both were live         #
// defects, so both are pinned here.                                           #
// --------------------------------------------------------------------------- #

function row(over: Partial<TaskChatMessage> = {}): TaskChatMessage {
  return {
    id: 1,
    task_id: 't',
    user_id: 'u',
    project_id: 'p',
    session_id: '',
    prompt_request_id: 'turn-1',
    role: 'assistant',
    kind: 'assistant_text',
    content: '',
    payload: null,
    attachments: null,
    seq: 1,
    change_seq: 1,
    turn_seq: 0,
    created_at: 0,
    ...over,
  }
}

function resp(
  messages: TaskChatMessage[],
  over: Partial<TaskChatMessagesResponse> = {},
): TaskChatMessagesResponse {
  return {
    messages,
    has_more_before: false,
    oldest_seq: messages[0]?.seq ?? 0,
    latest_change_seq: Math.max(0, ...messages.map((m) => m.change_seq)),
    total_count: messages.length,
    ...over,
  }
}

function transcript(over: Partial<TaskChatTranscript> = {}): TaskChatTranscript {
  const messages = over.messages ?? []
  return {
    messages,
    hasMoreBefore: false,
    oldestSeq: messages[0]?.seq ?? 0,
    latestChangeSeq: Math.max(0, ...messages.map((m) => m.change_seq)),
    totalCount: messages.length,
    ...over,
  }
}

describe('fromResponse', () => {
  it('carries how much history sits behind the window', () => {
    // The counters ARE the fix. A window with no idea what it is a window of
    // is what let a 684-row task render 500 rows and say nothing.
    const t = fromResponse(
      resp([row({ id: 9, seq: 500 })], {
        has_more_before: true,
        oldest_seq: 500,
        total_count: 684,
      }),
    )
    expect(t.hasMoreBefore).toBe(true)
    expect(t.oldestSeq).toBe(500)
    expect(t.totalCount).toBe(684)
  })
})

describe('mergeDelta', () => {
  it('an idle poll changes nothing but advances the cursor', () => {
    const current = transcript({ messages: [row({ id: 1, seq: 1 })] })
    const next = mergeDelta(current, resp([], { latest_change_seq: 7, total_count: 1 }))
    expect(next.messages).toEqual(current.messages)
    expect(next.latestChangeSeq).toBe(7)
  })

  it('appends genuinely new rows', () => {
    const current = transcript({ messages: [row({ id: 1, seq: 1 })] })
    const next = mergeDelta(current, resp([row({ id: 2, seq: 2, change_seq: 2 })]))
    expect(next.messages.map((m) => m.id)).toEqual([1, 2])
  })

  it('replaces a row edited in place, without doubling it', () => {
    // A turn's terminal is REWRITTEN when a completion supersedes an earlier
    // failure, and the rewrite can move it to a new seq. Keyed by seq the same
    // row would appear twice: once as the old error, once as the new verdict.
    const current = transcript({
      messages: [
        row({ id: 1, seq: 1, kind: 'error', change_seq: 1 }),
        row({ id: 2, seq: 2, kind: 'user_message', change_seq: 2 }),
      ],
    })
    const next = mergeDelta(
      current,
      resp([row({ id: 1, seq: 3, kind: 'turn_complete', change_seq: 9 })]),
    )
    expect(next.messages).toHaveLength(2)
    const moved = next.messages.find((m) => m.id === 1)
    expect(moved?.kind).toBe('turn_complete')
    expect(next.messages.map((m) => m.seq)).toEqual([2, 3])
  })

  it('drops an edited row from BELOW the loaded window', () => {
    // An ancient turn can be rewritten at any time. Splicing that one row in
    // would render seq 3 directly above seq 100 — a hole presented as history.
    // Paging back to that region reads it as it now stands.
    const current = transcript({
      messages: [row({ id: 10, seq: 100 }), row({ id: 11, seq: 101 })],
      oldestSeq: 100,
      hasMoreBefore: true,
    })
    const next = mergeDelta(
      current,
      resp([row({ id: 3, seq: 3, change_seq: 50 })], { latest_change_seq: 50 }),
    )
    expect(next.messages.map((m) => m.id)).toEqual([10, 11])
    expect(next.oldestSeq).toBe(100)
    // The cursor still advances — the row is skipped, not re-requested forever.
    expect(next.latestChangeSeq).toBe(50)
  })

  it('never lets the cursor go backwards', () => {
    const current = transcript({ messages: [row()], latestChangeSeq: 40 })
    const next = mergeDelta(current, resp([], { latest_change_seq: 5 }))
    expect(next.latestChangeSeq).toBe(40)
  })
})

describe('prependPage', () => {
  it('splices older rows in front and keeps the order', () => {
    const current = transcript({
      messages: [row({ id: 5, seq: 5 })],
      oldestSeq: 5,
      hasMoreBefore: true,
      totalCount: 5,
    })
    const next = prependPage(
      current,
      resp([row({ id: 3, seq: 3 }), row({ id: 4, seq: 4 })], {
        has_more_before: true,
        oldest_seq: 3,
        total_count: 5,
      }),
    )
    expect(next.messages.map((m) => m.seq)).toEqual([3, 4, 5])
    expect(next.oldestSeq).toBe(3)
    expect(next.hasMoreBefore).toBe(true)
  })

  it('reaching seq 1 closes the page-back door', () => {
    const current = transcript({
      messages: [row({ id: 2, seq: 2 })], oldestSeq: 2, hasMoreBefore: true,
    })
    const next = prependPage(
      current,
      resp([row({ id: 1, seq: 1 })], { has_more_before: false, oldest_seq: 1 }),
    )
    expect(next.hasMoreBefore).toBe(false)
    expect(next.messages[0].seq).toBe(1)
  })

  it('an overlapping page does not duplicate what is held', () => {
    const current = transcript({
      messages: [row({ id: 4, seq: 4 }), row({ id: 5, seq: 5 })], oldestSeq: 4,
    })
    const next = prependPage(current, resp([row({ id: 4, seq: 4 })]))
    expect(next.messages.map((m) => m.id)).toEqual([4, 5])
  })

  it('a live row that landed mid-flight is not lost', () => {
    // The page-back request and the poll race. Whatever the poll added while
    // the page was in flight has to survive the splice.
    const current = transcript({
      messages: [row({ id: 5, seq: 5 }), row({ id: 6, seq: 6, change_seq: 6 })],
      oldestSeq: 5,
    })
    const next = prependPage(current, resp([row({ id: 4, seq: 4 })]))
    expect(next.messages.map((m) => m.id)).toEqual([4, 5, 6])
  })
})

describe('latestTaskTurnInFlight', () => {
  it('an abandoned earlier turn does not keep the poll fast', () => {
    expect(
      latestTaskTurnInFlight([
        row({ id: 1, prompt_request_id: 'a', kind: 'user_message' }),
        row({ id: 2, prompt_request_id: 'b', kind: 'user_message' }),
        row({ id: 3, prompt_request_id: 'b', kind: 'turn_complete' }),
      ]),
    ).toBe(false)
  })

  it('the latest turn without a terminal is in flight', () => {
    expect(
      latestTaskTurnInFlight([
        row({ id: 1, prompt_request_id: 'a', kind: 'turn_complete' }),
        row({ id: 2, prompt_request_id: 'b', kind: 'user_message' }),
      ]),
    ).toBe(true)
  })
})
