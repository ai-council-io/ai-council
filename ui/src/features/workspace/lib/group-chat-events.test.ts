import { describe, expect, it } from 'vitest'
import type { ChatEvent } from '../types/chat-events'
import { groupChatEvents } from './group-chat-events'


function think(id: string, text = 't'): ChatEvent {
  return { type: 'thinking_delta', id, text }
}


function text(id: string, t = 'x'): ChatEvent {
  return { type: 'text_delta', id, text: t }
}


function toolStart(
  id: string,
  tool = 'Read',
  input: Record<string, unknown> = {},
): ChatEvent {
  return { type: 'tool_start', id, tool, input }
}


function toolResult(id: string, content = 'ok', isError = false): ChatEvent {
  return { type: 'tool_result', id, content, isError, councilNotice: false }
}


describe('groupChatEvents', () => {
  it('returns empty array for empty input', () => {
    expect(groupChatEvents([])).toEqual([])
  })

  it('passes through a single non-thinking, non-text event unchanged', () => {
    const result = groupChatEvents([
      { type: 'turn_complete', duration_ms: 100 },
    ])
    expect(result).toHaveLength(1)
    expect(result[0]?.kind).toBe('event')
  })

  it('wraps a single thinking event in a thinking-group', () => {
    const result = groupChatEvents([think('a')])
    expect(result).toHaveLength(1)
    expect(result[0]?.kind).toBe('thinking-group')
    if (result[0]?.kind === 'thinking-group') {
      expect(result[0].events).toHaveLength(1)
    }
  })

  it('merges consecutive thinking events into one group', () => {
    const result = groupChatEvents([think('a'), think('b'), think('c')])
    expect(result).toHaveLength(1)
    if (result[0]?.kind === 'thinking-group') {
      expect(result[0].events.map((e) => e.id)).toEqual(['a', 'b', 'c'])
    }
  })

  it('non-thinking event splits the run', () => {
    const result = groupChatEvents([
      think('a'),
      think('b'),
      text('t1'),
      think('c'),
      think('d'),
    ])
    expect(result.map((r) => r.kind)).toEqual([
      'thinking-group',
      'text-group',
      'thinking-group',
    ])
    if (result[0]?.kind === 'thinking-group') {
      expect(result[0].events.map((e) => e.id)).toEqual(['a', 'b'])
    }
    if (result[2]?.kind === 'thinking-group') {
      expect(result[2].events.map((e) => e.id)).toEqual(['c', 'd'])
    }
  })

  it('preserves order across mixed input', () => {
    const result = groupChatEvents([
      text('t1'),
      think('th1'),
      think('th2'),
      text('t2'),
    ])
    expect(result.map((r) => r.kind)).toEqual([
      'text-group',
      'thinking-group',
      'text-group',
    ])
  })

  it('produces deterministic keys for identical input', () => {
    const a = groupChatEvents([think('x'), think('y')])
    const b = groupChatEvents([think('x'), think('y')])
    expect(a[0]?.key).toBe(b[0]?.key)
  })

  it('keeps a group key STABLE as its run grows (no remount on each delta)', () => {
    // The old key embedded the delta count, so every streamed delta changed the
    // key and React remounted the group (flicker, lost accordion state). The key
    // is now position-based and must NOT change when more deltas join the run.
    const before = groupChatEvents([think('x')])
    const after = groupChatEvents([think('x'), think('y'), think('z')])
    expect(before[0]?.key).toBe(after[0]?.key)
  })

  it('disambiguates two separate runs in one turn (shared first id)', () => {
    // Live text deltas of a turn share id `<prid>:text`; two runs split by a
    // tool must still get distinct keys (via position).
    const result = groupChatEvents([
      text('p:text'), toolStart('a'), toolResult('a'), text('p:text'),
    ])
    const textGroups = result.filter((r) => r.kind === 'text-group')
    expect(textGroups).toHaveLength(2)
    expect(textGroups[0]?.key).not.toBe(textGroups[1]?.key)
  })
})


describe('groupChatEvents — tool-call pairing (T6.4)', () => {
  it('lone tool_start renders as in-flight tool-call item with result undefined', () => {
    const result = groupChatEvents([toolStart('a', 'Read', { file_path: '/x' })])
    expect(result).toHaveLength(1)
    expect(result[0]?.kind).toBe('tool-call')
    if (result[0]?.kind === 'tool-call') {
      expect(result[0].result).toBeUndefined()
      expect(result[0].start.tool).toBe('Read')
    }
  })

  it('matching tool_start + tool_result fold into one tool-call item', () => {
    const result = groupChatEvents([
      toolStart('a', 'Edit', { file_path: '/y' }),
      toolResult('a', 'modified'),
    ])
    expect(result).toHaveLength(1)
    if (result[0]?.kind === 'tool-call') {
      expect(result[0].start.id).toBe('a')
      expect(result[0].result?.content).toBe('modified')
    }
  })

  it('preserves item key when result lands (no remount)', () => {
    const before = groupChatEvents([toolStart('a', 'Read')])
    const after = groupChatEvents([toolStart('a', 'Read'), toolResult('a', 'ok')])
    expect(before[0]?.key).toBe(after[0]?.key)
  })

  it('lone tool_result (no preceding start) falls through to plain event row', () => {
    const result = groupChatEvents([toolResult('orphan', 'late')])
    expect(result).toHaveLength(1)
    expect(result[0]?.kind).toBe('event')
  })

  it('handles interleaved tool calls — a.start b.start a.result b.result', () => {
    const result = groupChatEvents([
      toolStart('a', 'Read', { file_path: '/a' }),
      toolStart('b', 'Bash', { command: 'ls' }),
      toolResult('a', 'a-content'),
      toolResult('b', 'b-content'),
    ])
    expect(result).toHaveLength(2)
    expect(result.map((r) => r.kind)).toEqual(['tool-call', 'tool-call'])
    if (result[0]?.kind === 'tool-call') {
      expect(result[0].start.id).toBe('a')
      expect(result[0].result?.content).toBe('a-content')
    }
    if (result[1]?.kind === 'tool-call') {
      expect(result[1].start.id).toBe('b')
      expect(result[1].result?.content).toBe('b-content')
    }
  })

  it('tool calls coexist with thinking groups in the right order', () => {
    const result = groupChatEvents([
      think('th1'),
      toolStart('a', 'Read'),
      toolResult('a'),
      think('th2'),
    ])
    expect(result.map((r) => r.kind)).toEqual([
      'thinking-group',
      'tool-call',
      'thinking-group',
    ])
  })

  it('tool start without result keeps result undefined when followed by other events', () => {
    const result = groupChatEvents([
      toolStart('a', 'Read'),
      text('t1'),
    ])
    if (result[0]?.kind === 'tool-call') {
      expect(result[0].result).toBeUndefined()
    }
  })
})


describe('groupChatEvents — text_delta grouping', () => {
  it('wraps a single text_delta in a text-group', () => {
    const result = groupChatEvents([text('a', 'hello')])
    expect(result).toHaveLength(1)
    expect(result[0]?.kind).toBe('text-group')
    if (result[0]?.kind === 'text-group') {
      expect(result[0].events).toHaveLength(1)
      expect(result[0].events[0]?.text).toBe('hello')
    }
  })

  it('merges consecutive text_deltas into one text-group', () => {
    // Mid-word split — exactly the failure mode this fix is for.
    const result = groupChatEvents([
      text('a', 'claude-haiku-4'),
      text('a', '-5-20251001'),
    ])
    expect(result).toHaveLength(1)
    if (result[0]?.kind === 'text-group') {
      expect(result[0].events.map((e) => e.text)).toEqual([
        'claude-haiku-4',
        '-5-20251001',
      ])
    }
  })

  it('non-text event splits the run of text deltas', () => {
    const result = groupChatEvents([
      text('a', 'hello '),
      text('a', 'world'),
      toolStart('t1', 'Read'),
      text('b', 'after tool'),
    ])
    expect(result.map((r) => r.kind)).toEqual([
      'text-group',
      'tool-call',
      'text-group',
    ])
  })

  it('thinking_delta interleave splits text run', () => {
    const result = groupChatEvents([
      text('a', 'hi '),
      think('th1'),
      text('a', 'again'),
    ])
    expect(result.map((r) => r.kind)).toEqual([
      'text-group',
      'thinking-group',
      'text-group',
    ])
  })

  it('produces stable key based on first delta id + run length', () => {
    const a = groupChatEvents([text('x', 'a'), text('x', 'b')])
    const b = groupChatEvents([text('x', 'a'), text('x', 'b')])
    expect(a[0]?.key).toBe(b[0]?.key)
  })

  it('dedupes a duplicate tool_start into one item, keeping the complete input', () => {
    // The bridge/DB emits two tool_start rows per tool_use_id: a PARTIAL one with
    // empty input, then the COMPLETE one with the full input. They must collapse
    // to ONE tool-call item (so React keys stay unique — duplicate keys corrupt
    // list order on re-render) AND keep the complete input, not the empty partial.
    const result = groupChatEvents([
      toolStart('toolu_1', 'Bash', {}),
      toolStart('toolu_1', 'Bash', { command: 'grep -rn foo' }),
      toolResult('toolu_1', 'matches'),
    ])
    expect(result).toHaveLength(1)
    expect(result[0]?.kind).toBe('tool-call')
    expect(result[0]?.key).toBe('tool-call:toolu_1')
    if (result[0]?.kind === 'tool-call') {
      expect(result[0].start.input).toEqual({ command: 'grep -rn foo' })
      expect(result[0].result).toBeDefined()
    }
  })

  it('keeps tool-call keys unique across many duplicate starts', () => {
    const result = groupChatEvents([
      toolStart('a'), toolStart('a'),
      toolStart('b'), toolStart('b'),
    ])
    const keys = result.map((r) => r.key)
    expect(keys).toEqual(['tool-call:a', 'tool-call:b'])
    expect(new Set(keys).size).toBe(keys.length) // all unique
  })
})
