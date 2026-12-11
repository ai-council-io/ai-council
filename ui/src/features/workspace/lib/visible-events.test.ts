import { describe, expect, it } from 'vitest'

import type { ChatEvent } from '../types/chat-events'
import { visibleEvents } from './visible-events'

const user = (id: string): ChatEvent => ({ type: 'user_message', id, content: id, attachments: [] })
const start = (id: string): ChatEvent => ({ type: 'tool_start', id, tool: 'Bash', input: {} })
const result = (id: string): ChatEvent => ({ type: 'tool_result', id, content: 'ok', isError: false, councilNotice: false })
const warn = (message = 'playwright failed'): ChatEvent => ({
  type: 'warning', code: 'mcp_server_unavailable', message,
})

const kinds = (events: ChatEvent[]) =>
  events.map((e) => (e.type === 'mentor_message' ? `mentor:${e.variant}` : e.type))

describe('visibleEvents — what the transcript draws', () => {
  it('keeps the mentor phase announcements out of the transcript', () => {
    const events: ChatEvent[] = [
      user('p1'),
      { type: 'mentor_message', id: 'm1', variant: 'preparing', content: 'x' },
      { type: 'mentor_message', id: 'm2', variant: 'improved', content: 'guidance' },
      { type: 'mentor_message', id: 'm3', variant: 'reviewing', content: 'x' },
      { type: 'mentor_message', id: 'm4', variant: 'review_ok', content: 'ok' },
    ]
    expect(kinds(visibleEvents(events))).toEqual(['user_message', 'mentor:improved', 'mentor:review_ok'])
  })

  it('drops a tool result whose tool was never shown (a question or plan card)', () => {
    // Task 6a5c67d4 rows 100 and 108: "1 lines" and "106 lines" under the cards.
    const events = [user('p1'), start('b1'), result('b1'), result('ask1')]
    expect(visibleEvents(events).map((e) => ('id' in e ? e.id : ''))).toEqual(['p1', 'b1', 'b1'])
  })

  it('shows the same warning once per turn, and again in the next turn', () => {
    const events = [user('p1'), warn(), start('b1'), warn(), user('p2'), warn()]
    expect(kinds(visibleEvents(events))).toEqual([
      'user_message', 'warning', 'tool_start', 'user_message', 'warning',
    ])
  })

  it('keeps two different warnings of one turn', () => {
    expect(kinds(visibleEvents([user('p1'), warn('a'), warn('b')]))).toEqual([
      'user_message', 'warning', 'warning',
    ])
  })

  it('drops event types this build does not know', () => {
    const unknown = { type: 'from_the_future' } as unknown as ChatEvent
    expect(kinds(visibleEvents([user('p1'), unknown]))).toEqual(['user_message'])
  })
})
