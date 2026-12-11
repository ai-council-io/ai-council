import { describe, expect, it } from 'vitest'

import type { ChatEvent, MentorMessageEvent } from '../types/chat-events'
import { activityLabel, deriveTurnActivity, formatElapsed } from './turn-activity'

const user: ChatEvent = { type: 'user_message', id: 'p1', content: 'fix it', attachments: [] }
const mentor = (variant: MentorMessageEvent['variant'], at?: number): ChatEvent => ({
  type: 'mentor_message', id: `m:${variant}:${at ?? 0}`, variant, content: variant, at,
})
const text: ChatEvent = { type: 'text_delta', id: 't1', text: 'on it' }
const tool: ChatEvent = { type: 'tool_start', id: 'b1', tool: 'Bash', input: {} }
const warning: ChatEvent = { type: 'warning', code: 'mcp_server_unavailable', message: 'x' }

describe('deriveTurnActivity — who is working right now', () => {
  it('says nothing when no turn is running', () => {
    expect(deriveTurnActivity([user, mentor('preparing', 1)], false, true)).toBeNull()
  })

  it('a message nothing has started on is queued', () => {
    expect(deriveTurnActivity([user], true, false)).toEqual({ actor: 'queued' })
  })

  it('names the mentor while it reads before the worker starts (task 6a5c67d4)', () => {
    expect(deriveTurnActivity([user, mentor('preparing', 1000)], true, true)).toEqual({
      actor: 'mentor', phase: 'preparing', since: 1000,
    })
  })

  it('a failed and retried mentor attempt is still the mentor preparing', () => {
    const a = deriveTurnActivity([user, mentor('preparing', 5), mentor('retry'), warning], true, true)
    expect(a).toEqual({ actor: 'mentor', phase: 'preparing', since: 5 })
  })

  it('hands over to the agent once the guidance is out, thinking until it says something', () => {
    expect(deriveTurnActivity([user, mentor('preparing', 1), mentor('improved')], true, true))
      .toEqual({ actor: 'agent', thinking: true })
    expect(deriveTurnActivity([user, mentor('preparing', 1), mentor('improved'), tool], true, true))
      .toEqual({ actor: 'agent', thinking: false })
  })

  it('names the mentor reviewing the plan and the finished work', () => {
    const work = [user, mentor('preparing', 1), mentor('improved'), tool, text]
    expect(deriveTurnActivity([...work, mentor('triaging', 7)], true, true))
      .toEqual({ actor: 'mentor', phase: 'triaging', since: 7 })
    expect(deriveTurnActivity([...work, mentor('reviewing', 9)], true, true))
      .toEqual({ actor: 'mentor', phase: 'reviewing', since: 9 })
  })

  it('a steer puts the agent back to work, and the next review is the mentor again', () => {
    const steered = [user, text, mentor('reviewing', 9), mentor('note'), tool]
    expect(deriveTurnActivity(steered, true, true)).toEqual({ actor: 'agent', thinking: false })
    expect(deriveTurnActivity([...steered, mentor('reviewing', 12)], true, true))
      .toEqual({ actor: 'mentor', phase: 'reviewing', since: 12 })
  })

  it('a marker from an EARLIER turn does not speak for this one', () => {
    const earlier = [user, mentor('reviewing', 9), { ...user, id: 'p2' }]
    expect(deriveTurnActivity(earlier, true, true)).toEqual({ actor: 'agent', thinking: true })
  })
})

describe('activityLabel', () => {
  it('words each state for the person reading the chat', () => {
    expect(activityLabel({ actor: 'mentor', phase: 'preparing' }))
      .toBe("Mentor is reading the project's knowledge for your request")
    expect(activityLabel({ actor: 'mentor', phase: 'triaging' })).toBe("Mentor is reviewing the agent's plan")
    expect(activityLabel({ actor: 'mentor', phase: 'reviewing' })).toBe('Mentor is reviewing the finished work')
    expect(activityLabel({ actor: 'agent', thinking: true })).toBe('Agent is thinking')
    expect(activityLabel({ actor: 'agent', thinking: false })).toBe('Agent is working')
    expect(activityLabel({ actor: 'queued' })).toBe('Queued — waiting to start')
  })
})

describe('formatElapsed', () => {
  it('reads minutes and seconds since the phase began', () => {
    expect(formatElapsed(1_000, 131_000)).toBe('2:10')
    expect(formatElapsed(1_000, 1_000)).toBe('0:00')
  })

  it('says nothing for an unknown start or a clock behind it', () => {
    expect(formatElapsed(undefined, 5_000)).toBeNull()
    expect(formatElapsed(9_000, 5_000)).toBeNull()
  })
})
