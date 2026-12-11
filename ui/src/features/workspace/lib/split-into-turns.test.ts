import { describe, expect, it } from 'vitest'
import type { ChatEvent } from '../types/chat-events'
import { groupChatEvents } from './group-chat-events'
import { splitIntoTurns } from './split-into-turns'

// --------------------------------------------------------------------------- #
// Reading a long task as a list of TURNS.                                     #
//                                                                             #
// 684 rows of mostly tool traffic, with the four sentences a person actually  #
// wrote scattered through them, is not something anyone reads. The boundary   #
// is derived from the transcript itself — a turn starts where someone speaks  #
// and ends where it terminalizes — because the render layer receives a flat   #
// event list and never sees the store's turn ids.                             #
// --------------------------------------------------------------------------- #

function ask(id: string, content: string): ChatEvent {
  return { type: 'user_message', id, content, attachments: [] }
}

// A terminal carries no id of its own — it belongs to whichever turn it ends,
// which is decided by position in the stream.
function done(): ChatEvent {
  return { type: 'turn_complete', duration_ms: 1 }
}

function failed(): ChatEvent {
  return { type: 'error', message: 'boom', code: 'x' }
}

function text(id: string, body: string): ChatEvent {
  return { type: 'text_delta', id, text: body }
}

function turnsOf(events: ChatEvent[]) {
  return splitIntoTurns(groupChatEvents(events))
}

describe('splitIntoTurns', () => {
  it('a turn runs from the ask to its verdict', () => {
    const turns = turnsOf([
      ask('t1', 'do the first thing'),
      text('t1', 'working'),
      done(),
      ask('t2', 'now the second'),
      text('t2', 'sure'),
    ])
    expect(turns).toHaveLength(2)
    expect(turns[0].ask).toBe('do the first thing')
    expect(turns[0].outcome).toBe('turn_complete')
    expect(turns[1].ask).toBe('now the second')
    // Still open — nothing has ended it.
    expect(turns[1].outcome).toBe('')
  })

  it('a failed turn is marked as failed, not as unfinished', () => {
    const turns = turnsOf([ask('t1', 'x'), failed()])
    expect(turns[0].outcome).toBe('error')
  })

  it('rows before the first ask are their own opening segment', () => {
    // A transcript can start mid-turn (paged back into the middle of one) or
    // carry system rows that pre-date any prompt. Dropping them would hide
    // history; folding them into the next turn would misattribute it.
    const turns = turnsOf([text('t0', 'orphan'), ask('t1', 'the ask')])
    expect(turns).toHaveLength(2)
    expect(turns[0].ask).toBe('')
    expect(turns[1].ask).toBe('the ask')
  })

  it('an empty transcript has no turns', () => {
    expect(turnsOf([])).toEqual([])
  })

  it('every item lands in exactly one turn', () => {
    // The property that matters: collapsing turns must never be able to lose a
    // row or render one twice.
    const events = [
      ask('t1', 'a'), text('t1', 'x'), done(),
      ask('t2', 'b'), text('t2', 'y'), failed(),
      ask('t3', 'c'),
    ]
    const items = groupChatEvents(events)
    const turns = splitIntoTurns(items)
    const flattened = turns.flatMap((t) => t.items)
    expect(flattened).toEqual(items)
  })

  it('keys are stable identities, not positions', () => {
    // Paging older rows in front shifts every index. Keying collapse state by
    // position would silently re-collapse a turn the reader had opened.
    const turns = turnsOf([ask('t1', 'a'), done(), ask('t2', 'b')])
    const keys = turns.map((t) => t.key)
    expect(new Set(keys).size).toBe(keys.length)
  })
})
