/**
 * The live piece of an answer this socket is streaming: text, the activity said before tool
 * calls, and the tool calls themselves.
 *
 * One turn can carry several pieces. A message said into a running turn (claude-bridge
 * `live_turn_input`) is read by the model at its next step, and from that moment the answer
 * belongs to the new message — so the piece streamed so far is handed back (`take`) and kept on
 * screen until the transcript shows it, and a new piece starts under the new message.
 *
 * What it does NOT do: decide what a frame means for the turn. It only folds frames into text and
 * tool rows; the socket hook owns the turn.
 */
import { useCallback, useRef, useState } from 'react'
import type { ToolCallInfo } from '../types'
import { toolResultStatus } from './tool-result-status'

export interface LiveSegment {
  text: string
  /** What the model said while working — text before a tool call and narration notes (persisted `interim`). */
  activity: string[]
  toolCalls: ToolCallInfo[]
}

/** The frames a piece is folded from (a subset of the bridge's turn frames). */
export type SegmentFrame =
  | { type: 'text_delta'; text: string }
  | { type: 'narration'; text: string }
  | { type: 'tool_start'; tool_use_id: string; tool: string; input: Record<string, unknown> }
  | { type: 'tool_result'; tool_use_id: string; content: string; is_error: boolean }
  | { type: 'question_raised' }

export const EMPTY_SEGMENT: LiveSegment = Object.freeze({ text: '', activity: [], toolCalls: [] }) as LiveSegment

/** True when the piece holds nothing worth showing. */
export function isEmptySegment(segment: LiveSegment): boolean {
  return !segment.text && segment.activity.length === 0 && segment.toolCalls.length === 0
}

/** The model stopped to call a tool or ask: what it said just before was a status line. */
function textToActivity(segment: LiveSegment): LiveSegment {
  if (!segment.text) return segment
  return { ...segment, text: '', activity: [...segment.activity, segment.text] }
}

function withToolStart(calls: ToolCallInfo[], frame: Extract<SegmentFrame, { type: 'tool_start' }>): ToolCallInfo[] {
  const idx = calls.findIndex((c) => c.id === frame.tool_use_id)
  if (idx < 0) {
    return [...calls, { id: frame.tool_use_id, tool: frame.tool, input: frame.input, status: 'running' }]
  }
  return calls.map((c, i) => (i === idx ? { ...c, input: frame.input } : c))
}

function withToolResult(calls: ToolCallInfo[], frame: Extract<SegmentFrame, { type: 'tool_result' }>): ToolCallInfo[] {
  return calls.map((c) => (c.id !== frame.tool_use_id ? c : {
    ...c,
    result: frame.content,
    isError: frame.is_error,
    status: toolResultStatus(frame.is_error, frame.content),
  }))
}

/** Fold one frame into the piece. A frame of any other type leaves it as it is. */
export function reduceSegment(segment: LiveSegment, frame: SegmentFrame): LiveSegment {
  switch (frame.type) {
    case 'text_delta':
      return { ...segment, text: segment.text + frame.text }
    case 'narration': {
      // A note the model said between tool calls, delivered whole (bridge `NarrationResponse`).
      const moved = textToActivity(segment)
      return { ...moved, activity: [...moved.activity, frame.text] }
    }
    case 'tool_start': {
      const moved = textToActivity(segment)
      return { ...moved, toolCalls: withToolStart(moved.toolCalls, frame) }
    }
    case 'tool_result': {
      const moved = textToActivity(segment)
      return { ...moved, toolCalls: withToolResult(moved.toolCalls, frame) }
    }
    case 'question_raised':
      return textToActivity(segment)
    default:
      return segment
  }
}

/** The live piece as React state, with a ref so a frame handler reads what it last wrote. */
export function useLiveSegment() {
  const ref = useRef<LiveSegment>(EMPTY_SEGMENT)
  const [segment, setSegment] = useState<LiveSegment>(EMPTY_SEGMENT)
  const put = useCallback((next: LiveSegment) => {
    ref.current = next
    setSegment(next)
  }, [])
  const fold = useCallback((frame: SegmentFrame) => put(reduceSegment(ref.current, frame)), [put])
  const clear = useCallback(() => put(EMPTY_SEGMENT), [put])
  /** Hand back what streamed so far and start an empty piece. */
  const take = useCallback((): LiveSegment => {
    const done = ref.current
    put(EMPTY_SEGMENT)
    return done
  }, [put])
  return { segment, fold, clear, take }
}
