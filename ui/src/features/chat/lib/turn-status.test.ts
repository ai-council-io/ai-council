/**
 * The caption under the in-flight answer bubble — what the screen SAYS a turn
 * is doing.
 *
 * This exists as a pure function because the first version of it did not. It
 * lived inline in ChatPage's JSX behind `isStreamingHere && !inFlightBubble`,
 * and `inFlightBubble` is non-null from the instant the local turn starts — so
 * the honest caption could never render for the person who had just pressed
 * Send, which is the only person the 2026-08-27 incident was about. Every unit
 * test was green: they all tested the hook, and nothing could reach the
 * decision.
 */

import { describe, expect, it } from 'vitest'

import {
  formatElapsed,
  runningSubAgents,
  subAgentDescriptions,
  turnStatusLine,
} from './turn-status'

const IDLE = { streaming: false, started: false, hasOutput: false }

describe('turnStatusLine — a turn that has not begun is not "working"', () => {
  it('says nothing when no turn is in flight', () => {
    expect(turnStatusLine(IDLE)).toBeNull()
  })

  it('says QUEUED while the turn is only accepted', () => {
    expect(turnStatusLine({ ...IDLE, streaming: true })).toBe('Queued · waiting to start')
  })

  it('says WORKING once the runner has produced something', () => {
    expect(turnStatusLine({ ...IDLE, streaming: true, started: true })).toBe('Working')
  })

  it('is REACHABLE while the answer bubble is on screen — the defect this file exists for', () => {
    // The local sender always has a bubble (empty, rendering dots). A caption
    // gated on the bubble's ABSENCE is a caption they can never see.
    const line = turnStatusLine({
      streaming: true, started: false, hasOutput: false,
    })

    expect(line).toBe('Queued · waiting to start')
  })

  it('falls silent once tokens are arriving — they are their own evidence', () => {
    expect(turnStatusLine({
      streaming: true, started: true, hasOutput: true,
    })).toBeNull()
  })
})

describe('turnStatusLine — the caption counts NOTHING', () => {
  /**
   * It used to say "Working · 3 background tasks running", fifteen pixels below
   * a tool row already saying "5 tools running". Two counts of overlapping
   * things in one glance is a puzzle for the reader, not information — so the
   * count moved to the row (which also names WHAT is running and for how long)
   * and the caption kept the one question the row cannot answer: has this turn
   * begun at all.
   */
  it('never mentions a number, however much is in flight', () => {
    const line = turnStatusLine({ streaming: true, started: true, hasOutput: false })

    expect(line).toBe('Working')
    expect(line).not.toMatch(/\d/)
  })

  it('says nothing once output is arriving — the tokens are their own evidence', () => {
    expect(turnStatusLine({ streaming: true, started: true, hasOutput: true })).toBeNull()
  })

  it('says nothing at all when the turn is over', () => {
    expect(turnStatusLine({ streaming: false, started: true, hasOutput: true })).toBeNull()
  })
})


/**
 * The sub-agent count, and the measurement that CORRECTS an earlier one.
 *
 * A first pass concluded there was no live producer for "how many sub-agents are
 * running", on the grounds that an `Agent` tool_result arrives at LAUNCH. That
 * was wrong, and wrong because of the instrument: the gap was measured in
 * TRANSCRIPT LINES and read as duration. Adjacent lines mean only that nothing
 * else was logged between them.
 *
 * Re-measured by timestamp on the same transcript (2026-08-27, claude 2.1.247):
 *
 *     0.3 s   0.3 s   0.4 s      <- a first trio that failed instantly
 *    17.4 s  16.3 s  62.2 s      <- the real run
 *
 * The result arrives at COMPLETION. The user saw it before the measurement did:
 * the chat's own tool list showed two Agents ticked and a third still spinning.
 * The status the spinner reads is the same one counted here.
 */
describe('runningSubAgents — the pulse, derived from what the UI already tracks', () => {
  const call = (tool: string, status: 'running' | 'completed' | 'error') =>
    ({ tool, status, input: {} })

  it('counts the sub-agents that have not come back', () => {
    expect(runningSubAgents([
      call('Agent', 'running'),
      call('Agent', 'running'),
      call('Agent', 'completed'),
    ])).toBe(2)
  })

  it('is zero when every sub-agent has returned', () => {
    expect(runningSubAgents([call('Agent', 'completed'), call('Agent', 'error')])).toBe(0)
  })

  it('ignores ordinary tools — a long Bash is not a sub-agent', () => {
    expect(runningSubAgents([
      call('Bash', 'running'),
      call('Glob', 'running'),
      call('brief_me_on', 'running'),
    ])).toBe(0)
  })

  it('counts a running sub-agent among running ordinary tools', () => {
    expect(runningSubAgents([
      call('Bash', 'running'),
      call('Agent', 'running'),
      call('Glob', 'completed'),
    ])).toBe(1)
  })

  it('is zero on an empty list', () => {
    expect(runningSubAgents([])).toBe(0)
  })

  it('counts Task as well — the tool has carried both names', () => {
    expect(runningSubAgents([call('Task', 'running')])).toBe(1)
  })
})


/**
 * The brief the sub-agent was given — the one thing a waiting person wants and
 * the only place it has ever been available.
 *
 * It lives at `input.description`, and the test says so on purpose: a first cut
 * read a top-level `c.description`, which type-checked against `ToolCallInfo`
 * (optional, structurally compatible) and would have rendered nothing, forever,
 * with every gate green. Same shape as the line-vs-time error above — a field
 * the type allows and the producer never emits.
 */
describe('subAgentDescriptions — what the sub-agents were actually asked', () => {
  const agent = (status: 'running' | 'completed', description?: string) =>
    ({ tool: 'Agent', status, input: description ? { description } : {} })

  it('lists the briefs of the sub-agents still working', () => {
    expect(subAgentDescriptions([
      agent('running', 'Summarise what parser-service does'),
      agent('running', 'Summarise what graph-service does'),
    ])).toEqual([
      'Summarise what parser-service does',
      'Summarise what graph-service does',
    ])
  })

  it('drops the ones that have already answered', () => {
    expect(subAgentDescriptions([
      agent('completed', 'Already done'),
      agent('running', 'Still going'),
    ])).toEqual(['Still going'])
  })

  it('skips a sub-agent that carries no brief rather than printing a blank row', () => {
    expect(subAgentDescriptions([agent('running'), agent('running', 'Real one')]))
      .toEqual(['Real one'])
  })

  it('ignores ordinary tools even when their input has a description', () => {
    expect(subAgentDescriptions([
      { tool: 'Bash', status: 'running' as const, input: { description: 'run tests' } },
    ])).toEqual([])
  })
})

describe('formatElapsed — a clock, because a spinner asserts and a clock answers', () => {
  it.each([
    [0, '0:00'],
    [1_000, '0:01'],
    [62_200, '1:02'],
    [600_000, '10:00'],
  ])('renders %ims as %s', (ms, expected) => {
    expect(formatElapsed(ms)).toBe(expected)
  })

  it('never renders a negative clock from a skewed reading', () => {
    expect(formatElapsed(-5_000)).toBe('0:00')
  })
})
