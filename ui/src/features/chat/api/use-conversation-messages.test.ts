/**
 * Tests for `rowsToMessages` — folding persisted conversation rows back into
 * renderable chat messages (migration 025).
 */
import { describe, expect, it } from 'vitest'
import {
  foldConversationHistory,
  isLatestTurnInFlight,
  rowsToMessages,
  viewTranscript,
  type ConversationMessageRow,
} from './use-conversation-messages'

function row(p: Partial<ConversationMessageRow>): ConversationMessageRow {
  return {
    id: 0,
    conversation_id: 'c',
    user_id: 'u',
    project_id: 'p',
    prompt_request_id: '',
    role: '',
    kind: '',
    content: '',
    payload: null,
    attachments: null,
    seq: 0,
    turn_seq: 0,
    created_at: 0,
    ...p,
  }
}

describe('rowsToMessages', () => {
  it('groups a turn into a user bubble + an assistant bubble with paired tools', () => {
    const rows = [
      row({ id: 1, seq: 1, role: 'user', kind: 'user_message', content: 'hi', prompt_request_id: 'r1', turn_seq: 0 }),
      row({
        id: 2, seq: 2, role: 'assistant', kind: 'tool_start', prompt_request_id: 'r1', turn_seq: 1,
        payload: { tool_use_id: 't1', tool: 'Read', input: { path: 'x' } },
      }),
      row({
        id: 3, seq: 3, role: 'assistant', kind: 'tool_result', prompt_request_id: 'r1', turn_seq: 2,
        payload: { tool_use_id: 't1', content: 'file body', is_error: false },
      }),
      row({ id: 4, seq: 4, role: 'assistant', kind: 'assistant_text', content: 'the answer', prompt_request_id: 'r1', turn_seq: 3 }),
      row({
        id: 5, seq: 5, role: 'system', kind: 'turn_complete', prompt_request_id: 'r1', turn_seq: 4,
        payload: { model: 'sonnet', tokens: { models: [], reported: false }, duration_ms: 100 },
      }),
    ]

    const msgs = rowsToMessages(rows)
    expect(msgs).toHaveLength(2)
    expect(msgs[0]).toMatchObject({ role: 'user', content: 'hi' })
    expect(msgs[1]).toMatchObject({ role: 'assistant', content: 'the answer', model: 'sonnet' })
    expect(msgs[1].toolCalls).toHaveLength(1)
    expect(msgs[1].toolCalls?.[0]).toMatchObject({
      id: 't1', tool: 'Read', result: 'file body', status: 'completed',
    })
  })

  it('reads a persisted AI Council hook refusal back as a Council notice, a real failure as an error', () => {
    const rows = [
      row({ id: 1, seq: 1, role: 'user', kind: 'user_message', content: 'hi', prompt_request_id: 'r1' }),
      row({
        id: 2, seq: 2, role: 'assistant', kind: 'tool_start', prompt_request_id: 'r1',
        payload: { tool_use_id: 't1', tool: 'Read', input: { file_path: '/x.ts' } },
      }),
      row({
        id: 3, seq: 3, role: 'assistant', kind: 'tool_result', prompt_request_id: 'r1',
        payload: {
          tool_use_id: 't1',
          content: 'PreToolUse:Read hook error: [AI Council hook notice — not Read output]\nThis message was produced by…',
          is_error: true,
        },
      }),
      row({
        id: 4, seq: 4, role: 'assistant', kind: 'tool_start', prompt_request_id: 'r1',
        payload: { tool_use_id: 't2', tool: 'Bash', input: { command: 'false' } },
      }),
      row({
        id: 5, seq: 5, role: 'assistant', kind: 'tool_result', prompt_request_id: 'r1',
        payload: { tool_use_id: 't2', content: 'Exit code 1', is_error: true },
      }),
    ]
    const calls = rowsToMessages(rows)[1].toolCalls ?? []
    expect(calls.map((c) => c.status)).toEqual(['council-notice', 'error'])
  })

  it('concatenates multiple assistant_text segments in one turn', () => {
    const rows = [
      row({ id: 1, seq: 1, role: 'assistant', kind: 'assistant_text', content: 'foo ', prompt_request_id: 'r1' }),
      row({ id: 2, seq: 2, role: 'assistant', kind: 'assistant_text', content: 'bar', prompt_request_id: 'r1' }),
    ]
    expect(rowsToMessages(rows)[0]).toMatchObject({ role: 'assistant', content: 'foo bar' })
  })

  it('keeps text said before a tool call out of the answer body', () => {
    const rows = [
      row({ id: 1, seq: 1, role: 'user', kind: 'user_message', content: 'q', prompt_request_id: 'r1' }),
      row({
        id: 2, seq: 2, role: 'assistant', kind: 'assistant_text', prompt_request_id: 'r1',
        content: 'I will start with the knowledge base.',
        payload: { interim: true },
      }),
      row({
        id: 3, seq: 3, role: 'assistant', kind: 'tool_start', prompt_request_id: 'r1',
        payload: { tool_use_id: 't1', tool: 'ToolSearch', input: {} },
      }),
      row({
        id: 4, seq: 4, role: 'assistant', kind: 'tool_result', prompt_request_id: 'r1',
        payload: { tool_use_id: 't1', content: 'ok', is_error: false },
      }),
      row({
        id: 5, seq: 5, role: 'assistant', kind: 'assistant_text', prompt_request_id: 'r1',
        content: '**Short answer:** the project is a CRM.',
      }),
    ]
    const msgs = rowsToMessages(rows)
    expect(msgs[1].content).toBe('**Short answer:** the project is a CRM.')
    expect(msgs[1].activity).toEqual(['I will start with the knowledge base.'])
    expect(msgs[1].toolCalls).toHaveLength(1)
  })

  it('puts the answer to a message said mid-turn, written as narration, right under that message', () => {
    const rows = [
      row({ id: 1, seq: 1, role: 'user', kind: 'user_message', content: 'read the files', prompt_request_id: 'r1' }),
      row({
        id: 2, seq: 2, role: 'assistant', kind: 'tool_start', prompt_request_id: 'r1',
        payload: { tool_use_id: 't1', tool: 'Bash', input: {} },
      }),
      row({ id: 3, seq: 3, role: 'user', kind: 'user_message', content: 'how is it going?', prompt_request_id: 'r2' }),
      row({
        id: 4, seq: 4, role: 'assistant', kind: 'assistant_text', prompt_request_id: 'r2',
        content: 'Read two of six files, moving on.', payload: { interim: true, narration: true },
      }),
      row({
        id: 5, seq: 5, role: 'assistant', kind: 'tool_start', prompt_request_id: 'r2',
        payload: { tool_use_id: 't2', tool: 'Bash', input: {} },
      }),
      row({ id: 6, seq: 6, role: 'assistant', kind: 'assistant_text', content: 'The sum is 79.', prompt_request_id: 'r2' }),
    ]
    const msgs = rowsToMessages(rows)
    const asked = msgs.findIndex((m) => m.role === 'user' && m.content === 'how is it going?')
    expect(msgs[asked + 1]).toMatchObject({
      role: 'assistant', activity: ['Read two of six files, moving on.'], content: 'The sum is 79.',
    })
  })

  it('separates consecutive answer segments with a blank line', () => {
    const rows = [
      row({ id: 1, seq: 1, role: 'assistant', kind: 'assistant_text', content: 'First.', prompt_request_id: 'r1' }),
      row({ id: 2, seq: 2, role: 'assistant', kind: 'assistant_text', content: 'Second.', prompt_request_id: 'r1' }),
    ]
    expect(rowsToMessages(rows)[0].content).toBe('First.\n\nSecond.')
  })

  it('renders an error row as an assistant bubble', () => {
    const rows = [
      row({ id: 1, seq: 1, role: 'user', kind: 'user_message', content: 'q', prompt_request_id: 'r1' }),
      row({ id: 2, seq: 2, role: 'system', kind: 'error', content: 'rate limited', prompt_request_id: 'r1' }),
    ]
    const msgs = rowsToMessages(rows)
    expect(msgs[1]).toMatchObject({ role: 'assistant', content: 'rate limited' })
  })

  it('maps persisted attachment descriptors to file chips (no base64 data)', () => {
    const rows = [
      row({
        id: 1, seq: 1, role: 'user', kind: 'user_message', content: 'see this',
        attachments: [{ name: 'shot.png', mime_type: 'image/png', type: 'image', size: 42 }],
      }),
    ]
    const att = rowsToMessages(rows)[0].attachments
    expect(att).toEqual([
      { type: 'file', data: '', mimeType: 'image/png', name: 'shot.png', size: 42 },
    ])
  })

  it('drops a tool-only assistant turn with no text', () => {
    // An assistant turn that produced only a (still-running) tool but no text
    // and no completion still renders, carrying the tool call.
    const rows = [
      row({
        id: 1, seq: 1, role: 'assistant', kind: 'tool_start', prompt_request_id: 'r1',
        payload: { tool_use_id: 't1', tool: 'Grep', input: {} },
      }),
    ]
    const msgs = rowsToMessages(rows)
    expect(msgs).toHaveLength(1)
    expect(msgs[0].toolCalls?.[0]).toMatchObject({ id: 't1', status: 'running' })
  })
})

describe('isLatestTurnInFlight', () => {
  it('empty history is not in-flight', () => {
    expect(isLatestTurnInFlight([])).toBe(false)
  })

  it('a fresh user_message (no assistant reply yet) is in-flight', () => {
    const rows = [row({ id: 1, seq: 1, kind: 'user_message', role: 'user', content: 'hi' })]
    expect(isLatestTurnInFlight(rows)).toBe(true)
  })

  it('a partially-streamed turn (newest row assistant_text) is in-flight', () => {
    const rows = [
      row({ id: 1, seq: 1, kind: 'user_message', role: 'user', content: 'hi' }),
      row({ id: 2, seq: 2, kind: 'assistant_text', role: 'assistant', content: 'par' }),
    ]
    expect(isLatestTurnInFlight(rows)).toBe(true)
  })

  it('a completed turn (newest row turn_complete) is not in-flight', () => {
    const rows = [
      row({ id: 1, seq: 1, kind: 'user_message', role: 'user', content: 'hi' }),
      row({ id: 2, seq: 2, kind: 'assistant_text', role: 'assistant', content: 'done' }),
      row({ id: 3, seq: 3, kind: 'turn_complete', role: 'system' }),
    ]
    expect(isLatestTurnInFlight(rows)).toBe(false)
  })

  it('a failed turn (newest row error) is not in-flight', () => {
    const rows = [
      row({ id: 1, seq: 1, kind: 'user_message', role: 'user', content: 'hi' }),
      row({ id: 2, seq: 2, kind: 'error', role: 'system', content: 'boom' }),
    ]
    expect(isLatestTurnInFlight(rows)).toBe(false)
  })
})

describe('foldConversationHistory', () => {
  it('keeps the in-flight USER message in messages and exposes the partial answer separately', () => {
    const rows = [
      // settled prior turn
      row({ id: 1, seq: 1, kind: 'user_message', role: 'user', content: 'Q1', prompt_request_id: 'r0' }),
      row({ id: 2, seq: 2, kind: 'assistant_text', role: 'assistant', content: 'A1', prompt_request_id: 'r0' }),
      row({ id: 3, seq: 3, kind: 'turn_complete', role: 'system', prompt_request_id: 'r0' }),
      // in-flight turn (no terminal): user question stays in `messages`; its
      // partial answer is returned in `inFlightAssistant` so the UI can render
      // it from the live stream OR the poll without double-rendering.
      row({ id: 4, seq: 4, kind: 'user_message', role: 'user', content: 'Q2', prompt_request_id: 'r1' }),
      row({ id: 5, seq: 5, kind: 'assistant_text', role: 'assistant', content: 'partial', prompt_request_id: 'r1' }),
    ]
    const { messages, inFlight, inFlightAssistant } = foldConversationHistory(rows)
    expect(inFlight).toBe(true)
    // settled turn + the in-flight USER message (the question stays visible).
    expect(messages.map((m) => [m.role, m.content])).toEqual([
      ['user', 'Q1'], ['assistant', 'A1'], ['user', 'Q2'],
    ])
    // the answer-so-far is delivered separately (never lost, never doubled).
    expect(inFlightAssistant).toMatchObject({ role: 'assistant', content: 'partial' })
  })

  it('inFlightAssistant is null when the in-flight turn has no answer yet', () => {
    const rows = [
      row({ id: 1, seq: 1, kind: 'user_message', role: 'user', content: 'Q', prompt_request_id: 'r1' }),
    ]
    const { messages, inFlight, inFlightAssistant } = foldConversationHistory(rows)
    expect(inFlight).toBe(true)
    expect(messages.map((m) => m.content)).toEqual(['Q'])  // question visible
    expect(inFlightAssistant).toBeNull()
  })

  it('includes everything once the turn has terminated', () => {
    const rows = [
      row({ id: 1, seq: 1, kind: 'user_message', role: 'user', content: 'Q', prompt_request_id: 'r1' }),
      row({ id: 2, seq: 2, kind: 'assistant_text', role: 'assistant', content: 'A', prompt_request_id: 'r1' }),
      row({ id: 3, seq: 3, kind: 'turn_complete', role: 'system', prompt_request_id: 'r1' }),
    ]
    const { messages, inFlight } = foldConversationHistory(rows)
    expect(inFlight).toBe(false)
    expect(messages.map((m) => [m.role, m.content])).toEqual([['user', 'Q'], ['assistant', 'A']])
  })
})

describe('foldConversationHistory — parked AskUserQuestion recovery', () => {
  const QSPEC = JSON.stringify({
    kind: 'question',
    questions: [{ question: 'Which service?', options: [{ label: 'gateway' }] }],
  })

  it('recovers an unanswered question row as pendingQuestion (reload mid-question)', () => {
    const rows = [
      row({ id: 1, seq: 1, kind: 'user_message', role: 'user', content: 'help', prompt_request_id: 'r1' }),
      row({ id: 2, seq: 2, kind: 'assistant_text', role: 'assistant', content: 'thinking', prompt_request_id: 'r1' }),
      row({
        id: 3, seq: 3, kind: 'question', role: 'assistant', prompt_request_id: 'r1',
        payload: { question_id: 'q1', question: QSPEC },
      }),
    ]
    const { inFlight, pendingQuestion, messages } = foldConversationHistory(rows)
    expect(inFlight).toBe(true)  // a parked question is a non-terminal newest row
    expect(pendingQuestion).toEqual({
      questionId: 'q1',
      questions: [{ question: 'Which service?', options: [{ label: 'gateway' }] }],
    })
    // The user's message stays visible; the question is delivered via the card.
    expect(messages.map((m) => m.content)).toContain('help')
  })

  it('does NOT surface a question that already has a question_answered row', () => {
    const rows = [
      row({ id: 1, seq: 1, kind: 'user_message', role: 'user', content: 'help', prompt_request_id: 'r1' }),
      row({
        id: 2, seq: 2, kind: 'question', role: 'assistant', prompt_request_id: 'r1',
        payload: { question_id: 'q1', question: QSPEC },
      }),
      row({
        id: 3, seq: 3, kind: 'question_answered', role: 'user', content: '{"answers":{"Which service?":"gateway"}}',
        prompt_request_id: 'r1', payload: { question_id: 'q1' },
      }),
      row({ id: 4, seq: 4, kind: 'assistant_text', role: 'assistant', content: 'ok', prompt_request_id: 'r1' }),
    ]
    const { inFlight, pendingQuestion } = foldConversationHistory(rows)
    expect(inFlight).toBe(true)  // still streaming the post-answer continuation
    expect(pendingQuestion).toBeNull()
  })

  it('no pendingQuestion once the turn has terminated', () => {
    const rows = [
      row({
        id: 1, seq: 1, kind: 'question', role: 'assistant', prompt_request_id: 'r1',
        payload: { question_id: 'q1', question: QSPEC },
      }),
      row({ id: 2, seq: 2, kind: 'turn_complete', role: 'system', prompt_request_id: 'r1' }),
    ]
    expect(foldConversationHistory(rows).pendingQuestion).toBeNull()
  })
})


// --------------------------------------------------------------------------- #
// Messages sent while a turn ran (claude-bridge `chat_inbox`)                 #
// --------------------------------------------------------------------------- #

describe('foldConversationHistory — a message sent while the turn ran', () => {
  const userA = row({ id: 1, seq: 1, kind: 'user_message', content: 'question A', prompt_request_id: 'a' })
  const toolA = row({
    id: 2, seq: 2, kind: 'tool_start', prompt_request_id: 'a', payload: { tool_use_id: 't1', tool: 'Bash', input: {} },
  })
  const queuedB = row({ id: 3, seq: 3, kind: 'queued_message', content: 'also B', prompt_request_id: 'b' })

  it('waits below the turn, and does not make the turn look like its own', () => {
    const folded = foldConversationHistory([userA, toolA, queuedB])

    expect(folded.inFlight).toBe(true)
    expect(folded.messages.map((m) => m.content)).toEqual(['question A'])
    expect(folded.inFlightAssistant?.toolCalls).toHaveLength(1)
    expect(folded.queued).toEqual([expect.objectContaining({ content: 'also B', promptRequestId: 'b', queued: true })])
    expect(isLatestTurnInFlight([userA, toolA, queuedB])).toBe(true)
  })

  it('joins the conversation where the model read it, and the turn ends on its answer', () => {
    const rows = [
      userA, toolA, queuedB,
      row({ id: 4, seq: 4, kind: 'tool_result', prompt_request_id: 'a', payload: { tool_use_id: 't1', content: 'ok' } }),
      row({ id: 5, seq: 5, kind: 'assistant_text', content: 'answer A', prompt_request_id: 'a' }),
      row({ id: 6, seq: 6, kind: 'user_message', content: 'also B', prompt_request_id: 'b' }),
      row({ id: 7, seq: 7, kind: 'assistant_text', content: 'answer B', prompt_request_id: 'b' }),
      row({ id: 8, seq: 8, kind: 'turn_complete', prompt_request_id: 'b' }),
    ]
    const folded = foldConversationHistory(rows)

    expect(folded.inFlight).toBe(false)
    expect(folded.queued).toEqual([])
    expect(folded.messages.map((m) => `${m.role}: ${m.content}`)).toEqual([
      'user: question A', 'assistant: answer A', 'user: also B', 'assistant: answer B',
    ])
  })

  it('keeps an unread message beside the reason it was not answered', () => {
    const rows = [
      userA, queuedB,
      row({ id: 4, seq: 4, kind: 'error', content: 'Turn interrupted: the session expired.', prompt_request_id: 'a' }),
      row({ id: 5, seq: 5, kind: 'error', content: 'Not answered: the session expired.', prompt_request_id: 'b' }),
    ]
    const folded = foldConversationHistory(rows)

    expect(folded.inFlight).toBe(false)
    expect(folded.queued).toEqual([])
    expect(folded.messages.map((m) => `${m.role}: ${m.content}`)).toEqual([
      'user: question A',
      'assistant: Turn interrupted: the session expired.',
      'user: also B',
      'assistant: Not answered: the session expired.',
    ])
  })

  it('is not a turn in flight when only a waiting message follows the last answer', () => {
    const done = row({ id: 4, seq: 4, kind: 'turn_complete', prompt_request_id: 'a' })
    expect(isLatestTurnInFlight([userA, done, queuedB])).toBe(false)
  })
})

// A live answer ends when the transcript closes ITS turn (ADR-043 I3), so the view names every turn
// the transcript has closed — by a terminal row of that turn, whatever turn is newest.
describe('viewTranscript — the turns the transcript has closed', () => {
  it('names each turn with a terminal row, and no turn still running or merely waiting', () => {
    const rows = [
      row({ seq: 1, prompt_request_id: 'a', kind: 'user_message' }),
      row({ seq: 2, prompt_request_id: 'a', kind: 'assistant_text', content: 'x' }),
      row({ seq: 3, prompt_request_id: 'a', kind: 'turn_complete' }),
      row({ seq: 4, prompt_request_id: 'b', kind: 'user_message' }),
      row({ seq: 5, prompt_request_id: 'b', kind: 'error', content: 'stopped' }),
      row({ seq: 6, prompt_request_id: 'c', kind: 'user_message' }),
      row({ seq: 7, prompt_request_id: 'd', kind: 'queued_message' }),
    ]
    const view = viewTranscript(rows)
    expect([...view.endedTurns].sort()).toEqual(['a', 'b'])
    expect(view.inFlight).toBe(true)
  })
})
