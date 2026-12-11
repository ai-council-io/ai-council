import { describe, expect, it } from 'vitest'
import { EMPTY_SEGMENT, isEmptySegment, reduceSegment, type LiveSegment, type SegmentFrame } from './live-segment'

function fold(frames: SegmentFrame[]): LiveSegment {
  return frames.reduce(reduceSegment, EMPTY_SEGMENT)
}

describe('reduceSegment', () => {
  it('appends text as it streams', () => {
    expect(fold([
      { type: 'text_delta', text: 'Hel' },
      { type: 'text_delta', text: 'lo' },
    ]).text).toBe('Hello')
  })

  it('moves what was said before a tool call beside the tools, not into the answer', () => {
    const seg = fold([
      { type: 'text_delta', text: 'Checking the config.' },
      { type: 'tool_start', tool_use_id: 't1', tool: 'Read', input: { path: 'a' } },
      { type: 'tool_result', tool_use_id: 't1', content: 'ok', is_error: false },
      { type: 'text_delta', text: 'The answer.' },
    ])
    expect(seg.activity).toEqual(['Checking the config.'])
    expect(seg.text).toBe('The answer.')
    expect(seg.toolCalls).toEqual([
      { id: 't1', tool: 'Read', input: { path: 'a' }, result: 'ok', isError: false, status: 'completed' },
    ])
  })

  it('keeps a narration note beside the tools, after what was said before it', () => {
    const seg = fold([
      { type: 'text_delta', text: 'Starting with n1.' },
      { type: 'narration', text: 'Read two of six files, moving on.' },
      { type: 'tool_start', tool_use_id: 't1', tool: 'Bash', input: {} },
    ])
    expect(seg.activity).toEqual(['Starting with n1.', 'Read two of six files, moving on.'])
    expect(seg.text).toBe('')
  })

  it('updates a re-sent tool start in place and marks a failed result', () => {
    const seg = fold([
      { type: 'tool_start', tool_use_id: 't1', tool: 'Bash', input: {} },
      { type: 'tool_start', tool_use_id: 't1', tool: 'Bash', input: { command: 'ls' } },
      { type: 'tool_result', tool_use_id: 't1', content: 'denied', is_error: true },
    ])
    expect(seg.toolCalls).toHaveLength(1)
    expect(seg.toolCalls[0]).toMatchObject({ input: { command: 'ls' }, status: 'error', isError: true })
  })

  it('marks a call an AI Council hook held back as a Council notice, not a failure', () => {
    const seg = fold([
      { type: 'tool_start', tool_use_id: 't1', tool: 'Read', input: { file_path: '/x.ts' } },
      {
        type: 'tool_result',
        tool_use_id: 't1',
        content: 'PreToolUse:Read hook error: [AI Council hook notice — not Read output]\nThis message was produced by…',
        is_error: true,
      },
    ])
    expect(seg.toolCalls[0]).toMatchObject({ status: 'council-notice', isError: true })
  })

  it('treats a question like a tool boundary', () => {
    const seg = fold([{ type: 'text_delta', text: 'Let me ask.' }, { type: 'question_raised' }])
    expect(seg).toMatchObject({ text: '', activity: ['Let me ask.'] })
  })

  it('never changes the shared empty piece', () => {
    fold([{ type: 'text_delta', text: 'x' }])
    expect(isEmptySegment(EMPTY_SEGMENT)).toBe(true)
  })
})
