/**
 * Tests for `useClaudeWebSocket` (project AI Chat hook, migration 025).
 *
 * The hook connects per-project and sends a `conversation_id` per turn;
 * conversation context is owned by the backend (no Claude `--resume` session).
 * Covers:
 *   - sendMessage answers with the BRIDGE's word — the `prompt_request_id` ack, or the refusal
 *   - sendMessage queues + flushes on next session_init (carrying conversation_id)
 *   - latest-click-wins replacement of a queued message
 *   - cancel drops in-flight frames until a terminal event
 *   - turn_complete finalizes the assistant message into the conversation store
 *
 * Uses the same MockWebSocket pattern as `use-task-ws.test.ts`.
 */

import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useClaudeWebSocket, SEND_ACK_TIMEOUT_MS } from './use-claude-ws'
import { useChatStore } from '../store/chat-store'
import type { SendResult } from '@/lib/send-result'


/** The hook now uses `useQueryClient` (to invalidate history on turn end), so
 *  every render needs a QueryClient in context. A fresh client per render keeps
 *  tests isolated. */
function renderChat(conversationId: string | undefined = CONVERSATION) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client: qc }, children)
  return renderHook(() => useClaudeWebSocket(PROJECT, conversationId), { wrapper })
}


// --------------------------------------------------------------------------- #
// Mock WebSocket                                                               #
// --------------------------------------------------------------------------- #


type Listener = (e: { data: string }) => void


class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  static CLOSED = 3
  static CLOSING = 2

  static instances: MockWebSocket[] = []

  url: string
  readyState: number = MockWebSocket.CONNECTING
  onopen: (() => void) | null = null
  onmessage: Listener | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  sent: string[] = []

  constructor(url: string) {
    this.url = url
    MockWebSocket.instances.push(this)
  }

  send(data: string): void {
    this.sent.push(data)
  }

  close(): void {
    this.readyState = MockWebSocket.CLOSED
    if (this.onclose) this.onclose()
  }

  emit(payload: unknown): void {
    if (this.onmessage) {
      this.onmessage({ data: JSON.stringify(payload) })
    }
  }
}


let originalWS: typeof globalThis.WebSocket
let originalLocation: Location

const PROJECT = 'proj-1'
const CONVERSATION = 'conv-1'


beforeEach(() => {
  MockWebSocket.instances = []
  originalWS = globalThis.WebSocket
  // @ts-expect-error — replacing the global with a minimal mock
  globalThis.WebSocket = MockWebSocket
  originalLocation = window.location
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: {
      ...window.location,
      protocol: 'http:',
      host: 'localhost:8000',
      href: 'http://localhost:8000/',
    },
  })
  // Token in localStorage with far-future exp so isTokenExpired is false.
  const futureExp = Math.floor(Date.now() / 1000) + 3600
  const payload = btoa(JSON.stringify({ exp: futureExp, sub: 'user-1' }))
  localStorage.setItem('ai-council-token', `header.${payload}.signature`)
  useChatStore.setState({ messagesByConversation: {} })
})


afterEach(() => {
  globalThis.WebSocket = originalWS
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: originalLocation,
  })
  localStorage.clear()
  vi.restoreAllMocks()
})


function getSocket(): MockWebSocket {
  expect(MockWebSocket.instances.length).toBeGreaterThan(0)
  return MockWebSocket.instances[MockWebSocket.instances.length - 1]
}


async function flushMicrotasks(): Promise<void> {
  // connect() awaits one async tick (token refresh check) before opening
  // the socket. Yield so the WebSocket constructor runs before assertions.
  await new Promise<void>((resolve) => setTimeout(resolve, 0))
}


function openSocket(): MockWebSocket {
  const ws = getSocket()
  ws.readyState = MockWebSocket.OPEN
  return ws
}


function messagesFor(conversationId: string) {
  return useChatStore.getState().messagesByConversation[conversationId] ?? []
}


// --------------------------------------------------------------------------- #
// sendMessage queue + flush on session_init                                   #
// --------------------------------------------------------------------------- #


describe('useClaudeWebSocket — pending message queue', () => {
  it('queues a send made while the WS is not OPEN and flushes on session_init', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = getSocket()
    expect(ws.readyState).toBe(MockWebSocket.CONNECTING)

    let sent!: Promise<SendResult>
    act(() => {
      sent = result.current.sendMessage('hello from offline')
    })
    // Optimistic user echo lands in the conversation's store immediately.
    expect(messagesFor(CONVERSATION)).toEqual([
      expect.objectContaining({ role: 'user', content: 'hello from offline' }),
    ])
    expect(result.current.isStreaming).toBe(true)
    expect(ws.sent).toEqual([])

    ws.readyState = MockWebSocket.OPEN
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))

    expect(ws.sent).toHaveLength(1)
    const frame = JSON.parse(ws.sent[0]) as Record<string, unknown>
    expect(frame.type).toBe('user_message')
    expect(frame.content).toBe('hello from offline')
    expect(frame.conversation_id).toBe(CONVERSATION)

    // Sent only once the bridge says it took the turn.
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'prid-1' }))
    await expect(sent).resolves.toEqual({ ok: true })
  })

  it('marks the echo as not-yet-taken, and names its turn when the bridge takes it', async () => {
    // What `mergeHistoryWithPendingSends` reads: the mark keeps the echo on
    // screen through the polls before the row is persisted, and the turn id
    // is what retires it afterwards. Asserted on the real hook, because a
    // fixture carrying these fields would prove only that the test wrote them.
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()

    act(() => { void result.current.sendMessage('hi') })
    expect(messagesFor(CONVERSATION)).toEqual([
      expect.objectContaining({ role: 'user', content: 'hi', pendingSend: true }),
    ])
    expect(messagesFor(CONVERSATION)[0].promptRequestId).toBeUndefined()

    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'prid-7' }))
    expect(messagesFor(CONVERSATION)).toEqual([
      expect.objectContaining({ pendingSend: true, promptRequestId: 'prid-7' }),
    ])
  })

  it('replaces an earlier queued message when the user clicks Send again offline', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = getSocket()

    let first!: Promise<SendResult>
    act(() => { first = result.current.sendMessage('first') })
    act(() => { result.current.sendMessage('second') })
    // The replaced message was never sent — its composer is told so, not that it went.
    await expect(first).resolves.toMatchObject({ ok: false })

    ws.readyState = MockWebSocket.OPEN
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))

    expect(ws.sent).toHaveLength(1)
    expect(JSON.parse(ws.sent[0])).toMatchObject({
      type: 'user_message', content: 'second', conversation_id: CONVERSATION,
    })
  })

  it('sends with an explicit conversationId override (auto-create flow)', async () => {
    const { result } = renderChat(undefined)
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))

    act(() => { result.current.sendMessage('first message', '', undefined, 'fresh-conv') })

    expect(JSON.parse(ws.sent[ws.sent.length - 1])).toMatchObject({
      type: 'user_message', content: 'first message', conversation_id: 'fresh-conv',
    })
    expect(messagesFor('fresh-conv')).toEqual([
      expect.objectContaining({ role: 'user', content: 'first message' }),
    ])
  })
})


// --------------------------------------------------------------------------- #
// resume on (re)connect                                                       #
// --------------------------------------------------------------------------- #


describe('useClaudeWebSocket — no resume on reconnect (poll-driven recovery)', () => {
  it('sends NOTHING on session_init when no message is queued', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))

    // No resume_stream: an in-flight turn on a reconnect / other tab is
    // recovered from the polled persisted rows (single source of truth), not a
    // replayed live stream. The socket just connects and waits.
    expect(ws.sent).toHaveLength(0)
    expect(result.current.isStreaming).toBe(false)
  })

  it('does NOT adopt a stray stream frame on a reconnected socket', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    // Even if a frame arrives, this socket did not start the turn → it must not
    // hijack the live bubble; rendering comes from the poll.
    act(() => ws.emit({ type: 'session_started', session_id: 's', model: 'sonnet' }))
    expect(result.current.isStreaming).toBe(false)
    expect(result.current.streamingConversationId).toBeNull()
  })

  it('does NOT resume when a queued message will start a fresh turn', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = getSocket()
    act(() => { result.current.sendMessage('new turn') })  // queued (socket not OPEN)

    ws.readyState = MockWebSocket.OPEN
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))

    // Only the user_message is sent — no resume_stream for a starting turn.
    expect(ws.sent).toHaveLength(1)
    expect(JSON.parse(ws.sent[0]).type).toBe('user_message')
  })
})


// --------------------------------------------------------------------------- #
// cancel drops in-flight frames                                               #
// --------------------------------------------------------------------------- #


describe('useClaudeWebSocket — cancel-pending frame drop', () => {
  it('ignores text_delta arriving after cancel() until a terminal event lands', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))

    act(() => { result.current.sendMessage('hi') })
    act(() => ws.emit({ type: 'text_delta', text: 'thinking' }))
    expect(result.current.streamingText).toBe('thinking')

    // cancel() ASKS; it no longer asserts the answer. The screen keeps showing
    // work until the bridge says what the stop achieved — see the cancel_ack
    // cases below and services/claude-bridge tests/test_cancel_verdict.py.
    act(() => { result.current.cancel() })
    expect(result.current.isStreaming).toBe(true)

    // Late frame from the wire while the verdict is outstanding — DROPPED, so a
    // stop that DOES land cannot leave a ghost tail behind it.
    act(() => ws.emit({ type: 'text_delta', text: 'late tail' }))
    expect(result.current.streamingText).toBe('thinking')

    // A proven stop clears the streaming state.
    act(() => ws.emit({
      type: 'cancel_ack', outcome: 'stopped', message: 'Response stopped.',
    }))
    expect(result.current.isStreaming).toBe(false)
    expect(result.current.streamingText).toBe('')

    // Terminal event flips cancelPending off; a NEW turn streams normally.
    act(() => ws.emit({
      type: 'turn_complete', session_id: 's', usage: { models: [], reported: false }, duration_ms: 1,
    }))
    act(() => { result.current.sendMessage('next turn') })
    act(() => ws.emit({ type: 'text_delta', text: 'fresh' }))
    expect(result.current.streamingText).toBe('fresh')
  })
})


// --------------------------------------------------------------------------- #
// turn_complete: single-source handoff (the answer is NOT written to the store;
// the live bubble is held until the poll confirms the persisted terminal row).  #
// --------------------------------------------------------------------------- #


describe('useClaudeWebSocket — turn finalization (single source)', () => {
  it('does NOT write the assistant answer to the store on turn_complete', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))

    act(() => { result.current.sendMessage('what is this repo?') })
    act(() => ws.emit({ type: 'session_started', session_id: 's1', model: 'sonnet' }))
    act(() => ws.emit({ type: 'text_delta', text: 'It is ' }))
    act(() => ws.emit({ type: 'text_delta', text: 'AI Council.' }))
    act(() => ws.emit({
      type: 'turn_complete', session_id: 's1', usage: { models: [], reported: false }, duration_ms: 100,
    }))

    // Only the optimistic USER echo is in the store — the assistant answer is
    // rendered from the polled persisted transcript (single source of truth),
    // never written here (which previously double-rendered against the poll).
    expect(messagesFor(CONVERSATION)).toEqual([
      expect.objectContaining({ role: 'user', content: 'what is this repo?' }),
    ])
    // The live bubble is HELD across completion: isStreaming stays set and the
    // final text persists so the sender sees a seamless settle.
    expect(result.current.isStreaming).toBe(true)
    expect(result.current.streamCompletedLocally).toBe(true)
    expect(result.current.streamingText).toBe('It is AI Council.')
  })

  it('moves text said before a tool call into activity, never into the answer', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    act(() => { result.current.sendMessage('what is this repo?') })
    act(() => ws.emit({ type: 'text_delta', text: 'I will start with the knowledge base.' }))
    act(() => ws.emit({
      type: 'tool_start', tool_use_id: 't1', tool: 'ToolSearch', input: {},
    }))

    // The status line is activity from the moment the tool call begins, and
    // the answer bubble no longer starts with it.
    expect(result.current.streamingText).toBe('')
    expect(result.current.streamingActivity).toEqual([
      'I will start with the knowledge base.',
    ])

    act(() => ws.emit({ type: 'text_delta', text: 'It is AI Council.' }))
    act(() => ws.emit({
      type: 'turn_complete', session_id: 's1', usage: { models: [], reported: false }, duration_ms: 100,
    }))
    expect(result.current.streamingText).toBe('It is AI Council.')
    expect(result.current.streamingActivity).toEqual([
      'I will start with the knowledge base.',
    ])
  })

  it('shows a narration note as activity the moment it arrives', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    act(() => { result.current.sendMessage('how is it going?') })
    act(() => ws.emit({ type: 'narration', text: 'Read two of six files, moving on.' }))

    expect(result.current.streamingText).toBe('')
    expect(result.current.streamingActivity).toEqual(['Read two of six files, moving on.'])
  })

  it('finalizeLocalStream drops the live stream once the poll has settled', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    act(() => { result.current.sendMessage('hi') })
    act(() => ws.emit({ type: 'text_delta', text: 'done' }))
    act(() => ws.emit({
      type: 'turn_complete', session_id: 's1', usage: { models: [], reported: false }, duration_ms: 1,
    }))
    expect(result.current.isStreaming).toBe(true)  // held

    // ChatPage calls this when the in-flight oracle (poll) flips off — the
    // persisted answer is now authoritative, so the local stream is cleared.
    act(() => { result.current.finalizeLocalStream() })
    expect(result.current.isStreaming).toBe(false)
    expect(result.current.streamCompletedLocally).toBe(false)
    expect(result.current.streamingText).toBe('')
  })
})


// --------------------------------------------------------------------------- #
// Phase B — control-protocol AskUserQuestion seam                             #
// --------------------------------------------------------------------------- #


const QUESTION_FRAME = {
  type: 'question_raised',
  question_id: 'q1',
  question: JSON.stringify({
    kind: 'question',
    questions: [{ question: 'Which service?', options: [{ label: 'gateway' }] }],
  }),
}


describe('useClaudeWebSocket — AskUserQuestion seam', () => {
  it('surfaces a pendingQuestion for the active conversation', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    act(() => { result.current.sendMessage('which service handles auth?') })

    act(() => ws.emit(QUESTION_FRAME))

    expect(result.current.pendingQuestion).toEqual({
      conversationId: CONVERSATION,
      questionId: 'q1',
      questions: [{ question: 'Which service?', options: [{ label: 'gateway' }] }],
    })
  })

  it('answerQuestion sends the answer_question envelope and clears the card', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    act(() => { result.current.sendMessage('hi') })
    act(() => ws.emit(QUESTION_FRAME))

    const answer = JSON.stringify({ answers: { 'Which service?': 'gateway' } })
    await act(async () => {
      result.current.answerQuestion('q1', answer)
      await Promise.resolve()  // flush the async refresh-then-send
    })

    const frame = JSON.parse(ws.sent[ws.sent.length - 1])
    expect(frame).toMatchObject({ type: 'answer_question', question_id: 'q1', answer })
    // No token on the frame: the bridge persists the post-answer turn with a
    // token it mints itself, so frames carry no credential.
    expect(frame.token).toBeUndefined()
    expect(result.current.pendingQuestion).toBeNull()
  })

  it('clears a still-pending question when the turn completes', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    act(() => { result.current.sendMessage('hi') })
    act(() => ws.emit(QUESTION_FRAME))
    expect(result.current.pendingQuestion).not.toBeNull()

    act(() => ws.emit({
      type: 'turn_complete', session_id: 's', usage: { models: [], reported: false }, duration_ms: 1,
    }))
    expect(result.current.pendingQuestion).toBeNull()
  })

  it('ignores a non-structured (legacy free-text) question', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    act(() => { result.current.sendMessage('hi') })

    act(() => ws.emit({ type: 'question_raised', question_id: 'q2', question: 'just text?' }))
    expect(result.current.pendingQuestion).toBeNull()
  })
})


describe('useClaudeWebSocket — an unconfirmed stop must not read as stopped', () => {
  it('keeps the turn shown and surfaces the reason when the stop is unconfirmed', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))

    act(() => { result.current.sendMessage('hi') })
    act(() => ws.emit({ type: 'text_delta', text: 'working' }))
    act(() => { result.current.cancel() })

    // The bridge could not prove the turn ended — the CLI was mid-tool and
    // never read the interrupt off its stdin.
    act(() => ws.emit({
      type: 'cancel_ack',
      outcome: 'unconfirmed',
      message: 'Stop was requested but could not be confirmed.',
    }))

    // It is still running, so the screen must still say so.
    expect(result.current.isStreaming).toBe(true)
    expect(result.current.error).toContain('could not be confirmed')

    // And output must flow again: dropping frames here would show a frozen
    // screen for a turn that is demonstrably alive.
    act(() => ws.emit({ type: 'text_delta', text: ' on' }))
    expect(result.current.streamingText).toBe('working on')
  })

  it('clears the streaming state when there was nothing to stop', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))

    act(() => { result.current.sendMessage('hi') })
    act(() => { result.current.cancel() })
    act(() => ws.emit({
      type: 'cancel_ack',
      outcome: 'nothing_to_stop',
      message: 'There was no running response to stop.',
    }))

    expect(result.current.isStreaming).toBe(false)
  })
})


// --------------------------------------------------------------------------- #
// Honest indicator — "working" must mean the runner is working                #
// --------------------------------------------------------------------------- #


/**
 * The workspace learned this as ADR-069 I3 after a person watched moving dots
 * for half an hour with nothing behind them: `startedTurns` separates ACCEPTED
 * from RUNNING. It was never carried to the chat, so the chat kept saying
 * "working" for a turn that had not begun — and, on 2026-08-26/27, for a turn
 * that had ended two minutes earlier while sub-agents ran unseen.
 */
describe('useClaudeWebSocket — accepted is not the same as running', () => {
  it('turnStarted stays false while the turn has only been accepted', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))

    act(() => { result.current.sendMessage('hello') })

    // Both are true of the same moment, and only the second may be called
    // "working". Collapsing them is the lie ADR-069 removed upstairs.
    expect(result.current.isStreaming).toBe(true)
    expect(result.current.turnStarted).toBe(false)
  })

  it.each(['session_started', 'text_delta', 'thinking_delta', 'tool_start', 'tool_result'])(
    'turnStarted flips true on %s — output only a started runner can produce',
    async (type) => {
      const { result } = renderChat()
      await flushMicrotasks()
      const ws = openSocket()
      act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
      act(() => { result.current.sendMessage('hello') })

      act(() => ws.emit({
        type, text: 'x', session_id: 's', model: 'm', tool: 't', content: 'c',
      }))

      expect(result.current.turnStarted).toBe(true)
    },
  )

  it.each(['warning', 'question_raised'])(
    'turnStarted does NOT flip on %s — that is what a turn emits when it is NOT working',
    async (type) => {
      const { result } = renderChat()
      await flushMicrotasks()
      const ws = openSocket()
      act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
      act(() => { result.current.sendMessage('hello') })

      act(() => ws.emit({
        type,
        message: 'someone else is signing in',
        code: 'reauth_in_progress',
        question_id: 'q1',
        question: '{"questions":[]}',
      }))

      expect(result.current.turnStarted).toBe(false)
    },
  )

  it('turnStarted resets between turns so a new turn is not born started', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    act(() => { result.current.sendMessage('one') })
    act(() => ws.emit({ type: 'text_delta', text: 'hi' }))
    expect(result.current.turnStarted).toBe(true)

    act(() => ws.emit({
      type: 'turn_complete', session_id: 's', usage: { models: [], reported: false }, duration_ms: 1,
    }))
    act(() => { result.current.finalizeLocalStream() })
    act(() => { result.current.sendMessage('two') })

    expect(result.current.turnStarted).toBe(false)
  })
})


// --------------------------------------------------------------------------- #
// A message counts as sent only when the bridge says so                       #
// --------------------------------------------------------------------------- #


// Convention: text a person typed is not discarded until the server has taken it. The bridge
// answers every accepted turn with `prompt_request_id` (after it has queued the user message
// for persistence) and every refused one with `error` — for ADR-120 that includes a member who
// may read the chat but not write in it (`chat:edit`, code `forbidden`).
describe('useClaudeWebSocket — sent means the bridge took it', () => {
  async function connected() {
    const hook = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    return { ...hook, ws }
  }

  it('is not sent until the bridge acknowledges the turn', async () => {
    const { result, ws } = await connected()
    let sent!: Promise<SendResult>
    let settled = false
    act(() => { sent = result.current.sendMessage('hi') })
    void sent.then(() => { settled = true })
    await flushMicrotasks()
    expect(settled).toBe(false) // the frame left; nobody has said it arrived

    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'prid-1' }))
    await expect(sent).resolves.toEqual({ ok: true })
    expect(messagesFor(CONVERSATION)).toEqual([expect.objectContaining({ content: 'hi' })])
  })

  it('carries the refusal, and takes the echo back, when the bridge refuses the turn', async () => {
    const { result, ws } = await connected()
    let sent!: Promise<SendResult>
    act(() => { sent = result.current.sendMessage('may I write?') })
    const reason = "You can read this project's AI Chat but not write in it."
    act(() => ws.emit({ type: 'error', message: reason, code: 'forbidden' }))

    await expect(sent).resolves.toEqual({ ok: false, reason })
    expect(messagesFor(CONVERSATION)).toEqual([]) // no bubble claiming a message the bridge never took
    expect(result.current.isStreaming).toBe(false)
  })

  it('treats a warning that refuses the message as not sent', async () => {
    const { result, ws } = await connected()
    let sent!: Promise<SendResult>
    act(() => { sent = result.current.sendMessage('x'.repeat(10)) })
    act(() => ws.emit({ type: 'warning', message: 'Message too long (10 > 5)', code: 'message_too_long' }))
    await expect(sent).resolves.toEqual({ ok: false, reason: 'Message too long (10 > 5)' })
    expect(messagesFor(CONVERSATION)).toEqual([])
  })

  it('leaves an error that comes after the ack to the turn', async () => {
    const { result, ws } = await connected()
    let sent!: Promise<SendResult>
    act(() => { sent = result.current.sendMessage('hi') })
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'prid-1' }))
    act(() => ws.emit({ type: 'error', message: 'claude failed', code: 'claude_error' }))
    await expect(sent).resolves.toEqual({ ok: true })
    // The message itself was taken: its bubble stays for the transcript to confirm.
    expect(messagesFor(CONVERSATION)).toEqual([expect.objectContaining({ content: 'hi' })])
  })

  it('says it was not confirmed when the connection drops before the ack', async () => {
    const { result, ws } = await connected()
    let sent!: Promise<SendResult>
    act(() => { sent = result.current.sendMessage('hi') })
    act(() => ws.close())
    await expect(sent).resolves.toMatchObject({ ok: false })
  })

  it('gives up after the ack timeout, and never sends the queued text later', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const { result } = renderChat()
      await flushMicrotasks()
      const ws = getSocket() // still connecting: the message waits in the queue
      let sent!: Promise<SendResult>
      act(() => { sent = result.current.sendMessage('queued') })
      act(() => { vi.advanceTimersByTime(SEND_ACK_TIMEOUT_MS + 1) })
      await expect(sent).resolves.toMatchObject({ ok: false })
      expect(messagesFor(CONVERSATION)).toEqual([])

      ws.readyState = MockWebSocket.OPEN
      act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
      // The person still has the text; sending it now as well would make it twice.
      expect(ws.sent.filter((f) => JSON.parse(f).type === 'user_message')).toEqual([])
    } finally {
      vi.useRealTimers()
    }
  })
})


// ADR-120. The bridge refuses a SESSION to a caller without `chat:view` (code `forbidden`,
// with no message waiting for an answer) and closes the socket. Reconnecting would only be
// refused again, forever; the refusal is the page's answer until someone changes the grant.
describe('useClaudeWebSocket — a session the bridge refuses', () => {
  it('stops reconnecting and says why', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    const reason = "Your role does not include this project's AI Chat."
    act(() => ws.emit({ type: 'error', message: reason, code: 'forbidden' }))
    expect(result.current.fatalError).toEqual({ message: reason, code: 'forbidden' })

    const sockets = MockWebSocket.instances.length
    act(() => ws.close())
    await new Promise<void>((resolve) => setTimeout(resolve, 1200))
    expect(MockWebSocket.instances.length).toBe(sockets)
  })

  it('keeps reconnecting when the permission check itself was unreachable', async () => {
    const { result } = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'error', message: 'Could not check', code: 'permissions_unavailable' }))
    expect(result.current.fatalError).toBeNull()
  })
})


// --------------------------------------------------------------------------- #
// A message sent while the turn runs (claude-bridge `chat_inbox`)              #
// --------------------------------------------------------------------------- #


describe('useClaudeWebSocket — a message sent while the turn runs', () => {
  async function streaming() {
    const hook = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    act(() => { void hook.result.current.sendMessage('question A') })
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'a', conversation_id: CONVERSATION }))
    act(() => ws.emit({ type: 'text_delta', text: 'answer A so far', conversation_id: CONVERSATION }))
    return { ...hook, ws }
  }

  // The page ends the live answer when the transcript closes this turn (ADR-043 I3), so the hook
  // names the turn the answer belongs to: the ack's, then the message the model started reading.
  it('names the turn the live answer belongs to, as it moves', async () => {
    const { result, ws } = await streaming()
    expect(result.current.liveTurnPrid).toBe('a')
    act(() => { void result.current.sendMessage('also B') })
    act(() => ws.emit({
      type: 'prompt_request_id', prompt_request_id: 'b', queued: true, conversation_id: CONVERSATION,
    }))
    expect(result.current.liveTurnPrid).toBe('a')
    act(() => ws.emit({ type: 'command_lifecycle', command_uuid: 'b', state: 'started', conversation_id: CONVERSATION }))
    expect(result.current.liveTurnPrid).toBe('b')
  })

  it('joins the running turn and leaves its live answer as it is', async () => {
    const { result, ws } = await streaming()
    let sent!: Promise<SendResult>

    act(() => { sent = result.current.sendMessage('also B') })
    expect(result.current.streamingText).toBe('answer A so far')
    act(() => ws.emit({
      type: 'prompt_request_id', prompt_request_id: 'b', queued: true, conversation_id: CONVERSATION,
    }))

    await expect(sent).resolves.toEqual({ ok: true })
    expect(result.current.isStreaming).toBe(true)
    expect(result.current.streamingText).toBe('answer A so far')
    expect(messagesFor(CONVERSATION).map((m) => [m.content, m.queued ?? false])).toEqual([
      ['question A', false], ['also B', true],
    ])
  })

  it('when the model reads it, holds what streamed before above it and streams its answer anew', async () => {
    const { result, ws } = await streaming()
    act(() => { void result.current.sendMessage('also B') })
    act(() => ws.emit({
      type: 'prompt_request_id', prompt_request_id: 'b', queued: true, conversation_id: CONVERSATION,
    }))

    act(() => ws.emit({ type: 'command_lifecycle', command_uuid: 'b', state: 'started', conversation_id: CONVERSATION }))
    act(() => ws.emit({ type: 'text_delta', text: 'answer B', conversation_id: CONVERSATION }))

    expect(result.current.streamingText).toBe('answer B')
    expect(messagesFor(CONVERSATION).map((m) => [m.role, m.content, m.queued ?? false, m.heldUntil])).toEqual([
      ['user', 'question A', false, undefined],
      ['assistant', 'answer A so far', false, 'b'],
      ['user', 'also B', false, undefined],
    ])
  })

  it('streams a waiting message as its own turn when the bridge starts it on this socket', async () => {
    const { result, ws } = await streaming()
    act(() => { void result.current.sendMessage('also B') })
    act(() => ws.emit({
      type: 'prompt_request_id', prompt_request_id: 'b', queued: true, conversation_id: CONVERSATION,
    }))
    act(() => ws.emit({
      type: 'turn_complete', session_id: 's', duration_ms: 1, usage: { models: [], reported: false },
      conversation_id: CONVERSATION,
    }))

    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'b', conversation_id: CONVERSATION }))
    act(() => ws.emit({ type: 'text_delta', text: 'answer B', conversation_id: CONVERSATION }))

    expect(result.current.isStreaming).toBe(true)
    expect(result.current.streamCompletedLocally).toBe(false)
    expect(result.current.streamingText).toBe('answer B')
    expect(messagesFor(CONVERSATION).map((m) => m.content)).toEqual(['question A', 'answer A so far', 'also B'])
  })

  it('does not stream a waiting message whose turn runs on another socket over the poll', async () => {
    const hook = renderChat()
    await flushMicrotasks()
    const ws = openSocket()
    act(() => ws.emit({ type: 'session_init', project_name: PROJECT }))
    let sent!: Promise<SendResult>

    act(() => { sent = hook.result.current.sendMessage('while the other tab answers') })
    act(() => ws.emit({
      type: 'prompt_request_id', prompt_request_id: 'b', queued: true, conversation_id: CONVERSATION,
    }))

    await expect(sent).resolves.toEqual({ ok: true })
    expect(hook.result.current.isStreaming).toBe(false) // the other tab's answer renders from the poll
  })

  it('ignores the frames of another conversation of the same socket', async () => {
    const { result, ws } = await streaming()
    act(() => ws.emit({ type: 'text_delta', text: ' — from Y', conversation_id: 'conv-other' }))
    act(() => ws.emit({ type: 'error', message: 'Y failed', code: 'claude_error', conversation_id: 'conv-other' }))

    expect(result.current.streamingText).toBe('answer A so far')
    expect(result.current.isStreaming).toBe(true)
    expect(result.current.error).toBeNull()
  })

  it("leaves the turn's own error to the turn, not to the message sent into it", async () => {
    const { result, ws } = await streaming()
    let sent!: Promise<SendResult>
    let settled = false
    act(() => { sent = result.current.sendMessage('also B') })
    void sent.then(() => { settled = true })

    act(() => ws.emit({ type: 'error', message: 'claude failed', code: 'claude_error', conversation_id: CONVERSATION }))
    await flushMicrotasks()
    expect(settled).toBe(false)

    act(() => ws.emit({ type: 'error', message: 'Not yours.', code: 'forbidden', conversation_id: CONVERSATION }))
    await expect(sent).resolves.toEqual({ ok: false, reason: 'Not yours.' })
  })

  it('stops the conversation on screen by name, and a stop answered late keeps the next turn', async () => {
    const { result, ws } = await streaming()
    act(() => { void result.current.sendMessage('also B') })
    act(() => ws.emit({
      type: 'prompt_request_id', prompt_request_id: 'b', queued: true, conversation_id: CONVERSATION,
    }))

    act(() => { result.current.cancel() })
    expect(JSON.parse(ws.sent[ws.sent.length - 1])).toEqual({ type: 'cancel', conversation_id: CONVERSATION })

    // The unread message started as its own turn before the verdict on the stop arrived.
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'b', conversation_id: CONVERSATION }))
    act(() => ws.emit({ type: 'text_delta', text: 'answer B', conversation_id: CONVERSATION }))
    act(() => ws.emit({ type: 'cancel_ack', outcome: 'stopped', message: 'Stopped.', conversation_id: CONVERSATION }))

    expect(result.current.isStreaming).toBe(true)
    expect(result.current.streamingText).toBe('answer B')
  })
})
