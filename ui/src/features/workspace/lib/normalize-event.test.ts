import { describe, expect, it } from 'vitest'

import {
  chatEventKey,
  extractResolution,
  normalizeHistoryRow,
  normalizeWireEvent,
  type WireEvent,
} from './normalize-event'
import type { TaskChatMessage } from '../api/use-task-messages'


function row(partial: Partial<TaskChatMessage>): TaskChatMessage {
  return {
    id: 0, task_id: 't', user_id: 'u', project_id: 'p', session_id: '',
    prompt_request_id: '', role: 'assistant', kind: 'assistant_text',
    content: '', payload: null, attachments: null, seq: 0, change_seq: 0,
    turn_seq: 0,
    created_at: 0,
    ...partial,
  }
}

function keyOf(ev: ReturnType<typeof normalizeWireEvent>): string | null {
  return ev ? chatEventKey(ev) : null
}


describe('normalize-event — live and hydrated produce identical keys', () => {
  it('tool: live tool_use_id == hydrated payload.tool_use_id', () => {
    const live: WireEvent = {
      type: 'tool_start', prompt_request_id: 'p1', tool_use_id: 'tu_1',
      tool: 'Read', input: { file_path: '/x' },
    }
    const hist = row({
      kind: 'tool_start', prompt_request_id: 'p1',
      payload: { tool_use_id: 'tu_1', tool: 'Read', input_json: '{"file_path":"/x"}' },
    })
    expect(keyOf(normalizeWireEvent(live))).toBe('tu_1')
    expect(keyOf(normalizeHistoryRow(hist))).toBe('tu_1')
  })

  it('question: live question_id == hydrated payload.question_id', () => {
    const live: WireEvent = {
      type: 'question_raised', prompt_request_id: 'p1', question_id: 'q_7', question: '{...}',
    }
    const hist = row({
      kind: 'question_raised', prompt_request_id: 'p1', content: '{...}',
      payload: { question_id: 'q_7' },
    })
    expect(keyOf(normalizeWireEvent(live))).toBe('q_7')
    expect(keyOf(normalizeHistoryRow(hist))).toBe('q_7')
  })

  it('permission: live request_id == hydrated payload.request_id', () => {
    const live: WireEvent = {
      type: 'permission_request', prompt_request_id: 'p1', request_id: 'perm_3',
      prompt: 'rm x', destructive: true,
    }
    const hist = row({
      kind: 'permission_request', prompt_request_id: 'p1', content: 'rm x',
      payload: { request_id: 'perm_3', destructive: true },
    })
    expect(keyOf(normalizeWireEvent(live))).toBe('perm_3')
    expect(keyOf(normalizeHistoryRow(hist))).toBe('perm_3')
  })

  it('user_message: live (acked) prid == hydrated prid', () => {
    const live: WireEvent = { type: 'user_message', prompt_request_id: 'p9' } as WireEvent
    // user_message isn't produced by normalizeWireEvent (optimistic echo is store-side);
    // the hydrated row keys by prid, which the store aliases the optimistic clientId to.
    const hist = row({ kind: 'user_message', prompt_request_id: 'p9', role: 'user', content: 'hi' })
    expect(keyOf(normalizeHistoryRow(hist))).toBe('p9')
    void live
  })

  it('mentor: live mentor:<prid>:<hash> == hydrated (same content)', () => {
    const content = 'use the shared helper'
    const live: WireEvent = {
      type: 'mentor_message', prompt_request_id: 'p1', variant: 'note', content,
    }
    const hist = row({
      kind: 'mentor_note', prompt_request_id: 'p1', role: 'mentor', content,
      payload: { variant: 'note' },
    })
    const liveKey = keyOf(normalizeWireEvent(live))
    const histKey = keyOf(normalizeHistoryRow(hist))
    expect(liveKey).toBe(histKey)
    expect(liveKey).toMatch(/^mentor:p1:/)
  })
})


describe('normalize-event — a tool result an AI Council hook held back', () => {
  const NOTICE =
    'PreToolUse:Read hook error: [AI Council hook notice — not Read output]\n'
    + 'This message was produced by the AI Council "deliver-to-agent" PreToolUse hook'

  it('is a Council notice both live and from history', () => {
    const live = normalizeWireEvent({
      type: 'tool_result', prompt_request_id: 'p1', tool_use_id: 'tu_1', content: NOTICE, is_error: true,
    })
    const hist = normalizeHistoryRow(row({
      kind: 'tool_result', prompt_request_id: 'p1', content: NOTICE,
      payload: { tool_use_id: 'tu_1', is_error: true },
    }))
    expect(live).toMatchObject({ type: 'tool_result', isError: true, councilNotice: true })
    expect(hist).toMatchObject({ type: 'tool_result', isError: true, councilNotice: true })
  })

  it('leaves a real failure a failure', () => {
    const live = normalizeWireEvent({
      type: 'tool_result', prompt_request_id: 'p1', tool_use_id: 'tu_2', content: 'Exit code 1', is_error: true,
    })
    expect(live).toMatchObject({ type: 'tool_result', isError: true, councilNotice: false })
  })
})


describe('normalize-event — keys + variants', () => {
  it('chatEventKey is null for lifecycle markers', () => {
    expect(chatEventKey({ type: 'turn_complete', duration_ms: 1 } as never)).toBeNull()
    expect(chatEventKey({ type: 'error', message: 'm', code: 'c' } as never)).toBeNull()
  })

  it('mentor variant rides via payload.variant (checked/retry/error)', () => {
    for (const v of ['checked', 'retry', 'error'] as const) {
      const ev = normalizeHistoryRow(row({
        kind: 'mentor_note', prompt_request_id: 'p1', content: 'c', payload: { variant: v },
      }))
      expect(ev).toMatchObject({ type: 'mentor_message', variant: v })
    }
    // Unknown payload variant falls back to the kind-based default.
    const fallback = normalizeHistoryRow(row({
      kind: 'mentor_note', prompt_request_id: 'p1', content: 'c', payload: { variant: 'bogus' },
    }))
    expect(fallback).toMatchObject({ variant: 'note' })
  })

  it('extractResolution pulls answered questions + decided permissions', () => {
    expect(extractResolution(row({
      kind: 'question_answered', content: 'opt A', payload: { question_id: 'q_7' },
    }))).toEqual({
      kind: 'question', id: 'q_7', value: 'opt A', resumedAsNewTurn: false,
    })
    expect(extractResolution(row({
      kind: 'permission_resolved', payload: { request_id: 'perm_3', decision: 'allow' },
    }))).toEqual({ kind: 'permission', id: 'perm_3', value: 'allow' })
    expect(extractResolution(row({ kind: 'assistant_text' }))).toBeNull()
  })
})
