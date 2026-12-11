/**
 * Tests for `useTaskWs` — now a thin TRANSPORT over the per-task chat store.
 *
 * Pure event normalization is covered in `lib/normalize-event.test.ts`; the
 * store reducers + invariants in `stores/chat-store.test.ts`. Here we drive the
 * hook with a mocked WebSocket and assert the transport wiring: socket URL,
 * auth/ack frames → connection + turn state, stream frames → store → `events`,
 * the send/cancel/answer envelopes, type-ahead, and — the headline fix — that a
 * message SURVIVES a task switch (the store slice persists; no clear+rebuild).
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import React from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { toast } from 'sonner'

import { apiClient } from '@/lib/api-client'
import { useTaskWs } from './use-task-ws'
import type { SendResult } from '@/lib/send-result'
import { taskMessagesQueryKey, type TaskChatMessage } from './use-task-messages'
import { useChatStore } from '../stores/chat-store'

vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

vi.mock('@/lib/api-client', () => ({
  apiClient: {
    get: vi.fn().mockResolvedValue({ data: { messages: [] } }),
    post: vi.fn().mockResolvedValue({ data: { delivered: true } }),
  },
}))

let testQueryClient: QueryClient
function wrapper({ children }: { children: ReactNode }): ReactNode {
  return React.createElement(QueryClientProvider, { client: testQueryClient }, children)
}

type Listener = (e: { data: string }) => void

class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  static CLOSED = 3
  static CLOSING = 2
  static instances: MockWebSocket[] = []
  url: string
  readyState: number = MockWebSocket.CONNECTING
  onmessage: Listener | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  sent: string[] = []
  constructor(url: string) { this.url = url; MockWebSocket.instances.push(this) }
  send(data: string): void { this.sent.push(data) }
  close(): void { this.readyState = MockWebSocket.CLOSED; if (this.onclose) this.onclose() }
  emit(payload: unknown): void { if (this.onmessage) this.onmessage({ data: JSON.stringify(payload) }) }
}

let originalWS: typeof globalThis.WebSocket
let originalLocation: Location

beforeEach(() => {
  testQueryClient = new QueryClient({
    defaultOptions: { mutations: { retry: false }, queries: { retry: false } },
  })
  useChatStore.setState({ byTask: {} })
  // Module mocks survive `restoreAllMocks`, so their call history would leak
  // across tests and make "was NOT called" assertions meaningless.
  vi.mocked(apiClient.post).mockClear()
  MockWebSocket.instances = []
  originalWS = globalThis.WebSocket
  // @ts-expect-error — minimal mock
  globalThis.WebSocket = MockWebSocket
  originalLocation = window.location
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { ...window.location, protocol: 'http:', host: 'localhost:8000', href: 'http://localhost:8000/' },
  })
  const futureExp = Math.floor(Date.now() / 1000) + 3600
  const payload = btoa(JSON.stringify({ exp: futureExp, sub: 'user-1' }))
  localStorage.setItem('ai-council-token', `header.${payload}.signature`)
})

afterEach(() => {
  globalThis.WebSocket = originalWS
  Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
  localStorage.clear()
  vi.restoreAllMocks()
})

function latestSocket(): MockWebSocket {
  return MockWebSocket.instances.at(-1)!
}
function openSocket(): MockWebSocket {
  const ws = latestSocket()
  ws.readyState = MockWebSocket.OPEN
  return ws
}
const sentTypes = (ws: MockWebSocket) => ws.sent.map((s) => JSON.parse(s))

/** Fire a send and hand the promise back unawaited.
 *
 *  The optimistic echo and the wire frame land synchronously; the promise
 *  resolves only when the SERVER acks, which is the whole point — the composer
 *  must not drop the user's text on `send()` merely returning. Tests settle it
 *  by emitting the ack (or by letting the transport fail). */
function send(fn: () => Promise<SendResult>): Promise<SendResult> {
  let pending!: Promise<SendResult>
  act(() => { pending = fn() })
  return pending
}


describe('useTaskWs transport', () => {
  it('opens a WebSocket to the workspace endpoint with token in query', () => {
    renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = latestSocket()
    expect(ws.url).toContain('/api/v1/ws/tasks/task-1?token=')
    expect(ws.url.startsWith('ws://localhost:8000')).toBe(true)
  })

  it('flips isConnected on auth_ok', () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    expect(result.current.isConnected).toBe(true)
  })

  it('prompt_request_id ack bootstraps a running turn', () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'turn-1' }))
    expect(result.current.turnPhase).toBe('running')
    expect(result.current.isStreaming).toBe(true)
  })

  it('appends a streamed event to events', () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    act(() => ws.emit({ type: 'text_delta', prompt_request_id: 'p1', text: 'hi' }))
    expect(result.current.events).toHaveLength(1)
    expect(result.current.events[0]).toMatchObject({ type: 'text_delta', text: 'hi' })
  })

  it('turn_complete returns to idle', () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p1' }))
    act(() => ws.emit({ type: 'turn_complete', prompt_request_id: 'p1', session_id: 's', duration_ms: 1 }))
    expect(result.current.turnPhase).toBe('idle')
    expect(result.current.isStreaming).toBe(false)
  })

  it('error re-hydrates persisted messages so the error row surfaces without a reload', () => {
    const invalidateSpy = vi.spyOn(testQueryClient, 'invalidateQueries')
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p1' }))
    act(() => ws.emit({
      type: 'error', prompt_request_id: 'p1',
      message: 'success — Failed to authenticate. API Error: 401', code: 'claude_error',
    }))
    expect(result.current.error).toBe('success — Failed to authenticate. API Error: 401')
    // Persisted error row is pulled live (mirrors turn_complete) — no manual F5.
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: taskMessagesQueryKey('task-1') })
  })

  it('sets fatalError on error_auth and does not reconnect', () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'error_auth', message: 'bad token' }))
    expect(result.current.fatalError).toEqual({ message: 'bad token', code: 'auth_failed' })
    act(() => ws.close())
    expect(MockWebSocket.instances).toHaveLength(1)
  })

  it('sendMessage emits a user_message envelope + optimistic echo', async () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    const sent = send(() => result.current.sendMessage('hello world'))
    expect(sentTypes(ws).at(-1)).toEqual({
      type: 'user_message', content: 'hello world', attachments: [],
    })
    expect(result.current.events.some(
      (e) => e.type === 'user_message' && e.content === 'hello world',
    )).toBe(true)
    // Resolves on the server's ack, not on `send()` returning.
    await act(async () => {
      ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p1' })
      await expect(sent).resolves.toEqual({ ok: true })
    })
  })

  it('sendMessage drops empty content', async () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    const sent = send(() => result.current.sendMessage('   '))
    expect(ws.sent).toHaveLength(0)
    await expect(sent).resolves.toEqual({ ok: false, reason: 'Nothing to send.' })
  })

  it('type-ahead: a mid-turn send is queued + does not clobber the running turn', async () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    const first = send(() => result.current.sendMessage('first'))
    await act(async () => {
      ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p1' })
      await first
    })
    act(() => ws.emit({ type: 'text_delta', prompt_request_id: 'p1', text: 'working' }))
    const second = send(() => result.current.sendMessage('second'))
    await act(async () => {
      ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p2' })
      await second
    })

    const queued = result.current.events.filter(
      (e) => e.type === 'user_message' && e.queued === true,
    )
    expect(queued).toHaveLength(1)
    expect((queued[0] as { content: string }).content).toBe('second')

    act(() => result.current.cancel())
    expect(sentTypes(ws).at(-1)).toEqual({ type: 'cancel', prompt_request_id: 'p1' })
  })

  it('type-ahead: the queued turn un-queues when its first event arrives', async () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    const first = send(() => result.current.sendMessage('first'))
    await act(async () => {
      ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p1' })
      await first
    })
    const second = send(() => result.current.sendMessage('second'))
    await act(async () => {
      ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p2' })
      await second
    })
    act(() => ws.emit({ type: 'turn_complete', prompt_request_id: 'p1', session_id: 's', duration_ms: 1 }))
    expect(result.current.isStreaming).toBe(true) // queued turn still pending
    act(() => ws.emit({ type: 'text_delta', prompt_request_id: 'p2', text: 'on it' }))
    expect(result.current.events.some(
      (e) => e.type === 'user_message' && e.queued === true,
    )).toBe(false)
    act(() => result.current.cancel())
    expect(sentTypes(ws).at(-1)).toEqual({ type: 'cancel', prompt_request_id: 'p2' })
  })

  it('an idle send is NOT queued', async () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    const sent = send(() => result.current.sendMessage('hello'))
    const um = result.current.events.filter((e) => e.type === 'user_message')
    expect((um[0] as { queued?: boolean }).queued).toBeFalsy()
    await act(async () => {
      ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p1' })
      await sent
    })
  })

  it('cancel is a no-op when no turn is in flight', () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    act(() => result.current.cancel())
    expect(ws.sent).toHaveLength(0)
  })

  it('answerPermission emits envelope + flips resolution', () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p1' }))
    act(() => result.current.answerPermission('perm-42', 'allow'))
    expect(sentTypes(ws).at(-1)).toEqual({
      type: 'answer_permission', prompt_request_id: 'p1', request_id: 'perm-42', decision: 'allow',
    })
    expect(result.current.permissionResolutions['perm-42']).toBe('allow')
  })

  it('answerQuestion POSTs the answer and flips resolution once delivered', async () => {
    // Over REST, not this socket: a question card is raised precisely when the
    // agent is blocked, so answering must not require the session to be intact.
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p1' }))
    await act(async () => { result.current.answerQuestion('q-7', 'user reply') })
    expect(apiClient.post).toHaveBeenCalledWith(
      '/tasks/task-1/answer-question',
      { question_id: 'q-7', answer: 'user reply' },
    )
    // The turn id is NOT sent — the server resolves it from the stored question.
    expect(sentTypes(ws).some((m) => m.type === 'answer_question')).toBe(false)
    // Landed, not judged: the card waits for the runner's verdict rather than
    // declaring success on a delivery receipt.
    await waitFor(() =>
      expect(result.current.questionResolutions['q-7']).toEqual({
        answer: 'user reply', status: 'submitted', message: undefined,
      }))
  })

  it('lets the runner overrule a delivered answer', async () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    await act(async () => { result.current.answerQuestion('q-7', 'a link') })
    await waitFor(() =>
      expect(result.current.questionResolutions['q-7'].status).toBe('submitted'))

    act(() => ws.emit({
      type: 'question_outcome', question_id: 'q-7', status: 'rejected',
      message: 'That is the sign-in link, not the code.',
    }))

    expect(result.current.questionResolutions['q-7']).toEqual({
      answer: 'a link',
      status: 'rejected',
      message: 'That is the sign-in link, not the code.',
    })
  })

  it('says so when the answer had to start a new turn', async () => {
    // `resumed` means nothing was waiting for the answer any more and the
    // server sent it as a fresh message. Silence here would show a resolved
    // card followed by a turn appearing from nowhere.
    vi.mocked(apiClient.post).mockResolvedValueOnce({
      data: { delivered: false, resumed: true, prompt_request_id: 'p-new' },
    })
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    await act(async () => { result.current.answerQuestion('q-7', 'proceed') })

    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(
      'That turn had already ended — your answer was sent as a new message.'))
    expect(result.current.questionResolutions['q-7'].answer).toBe('proceed')
  })

  it('a control frame that reached nobody does not kill the live turn', async () => {
    // `answer_error` / `cancel_error` say the FRAME bounced, not that the turn
    // failed — the worker may still be writing. Terminalizing here blanked a
    // live stream and unlocked the composer under a running worker.
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p1' }))
    act(() => ws.emit({ type: 'session_started', prompt_request_id: 'p1' }))
    const phaseBefore = result.current.turnPhase

    act(() => ws.emit({
      type: 'error', code: 'answer_error',
      message: 'Nothing was waiting for this any more.',
    }))

    expect(toast.error).toHaveBeenCalledWith(
      'Nothing was waiting for this any more.')
    expect(result.current.turnPhase).toBe(phaseBefore)
    expect(result.current.error).toBeNull()
  })

  it('a rejected answer is surfaced, never silently dropped', async () => {
    vi.mocked(apiClient.post).mockRejectedValueOnce({
      response: { data: { detail: 'This question is no longer awaiting an answer' } },
    })
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    await act(async () => { result.current.answerQuestion('q-7', 'late') })
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
      'This question is no longer awaiting an answer'))
    // Not marked answered — it wasn't.
    expect(result.current.questionResolutions['q-7']).toBeUndefined()
  })

  it('reports a turn as started only when its runner really started', () => {
    // The hook's answer to "is the agent working?" — dispatched is not running.
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    act(() => ws.emit({ type: 'prompt_request_id', prompt_request_id: 'p1' }))
    expect(result.current.turnPhase).toBe('running')
    expect(result.current.turnStarted).toBe(false)

    act(() => ws.emit({
      type: 'session_started', prompt_request_id: 'p1',
      session_id: 's1', model: 'claude',
    }))
    expect(result.current.turnStarted).toBe(true)
  })

  it('captures rate_limit_status without polluting events', () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({
      type: 'rate_limit_status', status: 'warning', rate_limit_type: 'five_hour',
      resets_at: 1700000000, is_using_overage: false, overage_disabled_reason: '',
    }))
    expect(result.current.rateLimit?.status).toBe('warning')
    expect(result.current.events).toHaveLength(0)
  })

  it('puts a warning in the chat, where the person reading it is', () => {
    // It used to go ONLY into a state array nobody rendered, so every warning
    // the runner ever sent was invisible — including "Sign-in did not complete"
    // while the card showed a green tick (2026-08-18, task 0b5ef2ec).
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'warning', message: 'truncated', code: 'max_tokens' }))
    expect(result.current.warnings).toEqual([{ message: 'truncated', code: 'max_tokens' }])
    expect(result.current.events).toContainEqual({
      type: 'warning', message: 'truncated', code: 'max_tokens',
    })
  })

  it('surfaces a budget_exceeded gate frame as a warning notice', () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({
      type: 'budget_exceeded',
      message: 'Token cap reached — output 1,250 of 1,000; turn not sent.',
      reached: [{ kind: 'output_tokens', cap: 1000, spent: 1250 }],
      turns_without_tokens: 0,
    }))
    expect(result.current.warnings).toHaveLength(1)
    expect(result.current.warnings[0].code).toBe('budget_exceeded')
    // The gateway's own sentence, which names the kind and the numbers — never a dollar figure.
    expect(result.current.warnings[0].message).toBe('Token cap reached — output 1,250 of 1,000; turn not sent.')
  })

  it('does not connect when taskId is undefined', () => {
    renderHook(() => useTaskWs(undefined), { wrapper })
    expect(MockWebSocket.instances).toHaveLength(0)
  })

  it('closes the socket on unmount', () => {
    const { unmount } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = latestSocket()
    unmount()
    expect(ws.readyState).toBe(MockWebSocket.CLOSED)
  })
})


describe('useTaskWs — message survives a task switch (the fix)', () => {
  it('a streamed message in task A is still there after switching to B and back', () => {
    const { result, rerender } = renderHook(({ taskId }) => useTaskWs(taskId), {
      wrapper, initialProps: { taskId: 'task-A' },
    })
    const wsA = openSocket()
    act(() => wsA.emit({ type: 'auth_ok' }))
    act(() => wsA.emit({ type: 'text_delta', prompt_request_id: 'p1', text: 'hi from A' }))
    expect(result.current.events).toHaveLength(1)

    // Switch to B — B's slice is independent (empty).
    act(() => rerender({ taskId: 'task-B' }))
    expect(result.current.events).toHaveLength(0)

    // Switch back to A — the slice PERSISTED; the message is still there (no F5).
    act(() => rerender({ taskId: 'task-A' }))
    expect(result.current.events.some(
      (e) => e.type === 'text_delta' && e.text === 'hi from A',
    )).toBe(true)
  })
})


describe('useTaskWs — answering a parked question after reload', () => {
  it('answers a parked question with no live turn at all', async () => {
    // The case the old design could not serve: no active prid in this tab. It
    // used to be worked around by rehydrating the turn id from history — a
    // patch on the symptom. The dependency itself is gone now.
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    await act(async () => { result.current.answerQuestion('q-1', 'option A') })
    expect(apiClient.post).toHaveBeenCalledWith(
      '/tasks/task-1/answer-question',
      { question_id: 'q-1', answer: 'option A' },
    )
  })

  it('asks the gateway to resume the in-flight turn on connect', () => {
    testQueryClient.setQueryData(taskMessagesQueryKey('task-1'), {
      messages: [
        { id: 1, task_id: 't', user_id: 'u', project_id: 'p', session_id: '', prompt_request_id: 'turn-1', role: 'user', kind: 'user_message', content: 'go', payload: null, attachments: null, seq: 0, turn_seq: 0, created_at: 0 },
        { id: 2, task_id: 't', user_id: 'u', project_id: 'p', session_id: '', prompt_request_id: 'turn-1', role: 'assistant', kind: 'question_raised', content: '?', payload: { question_id: 'q-1' }, attachments: null, seq: 1, turn_seq: 1, created_at: 0 },
      ] as TaskChatMessage[],
    })
    renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    expect(sentTypes(ws).filter((m) => m.type === 'resume_stream')).toEqual([
      { type: 'resume_stream', prompt_request_id: 'turn-1' },
    ])
  })
})


// --------------------------------------------------------------------------- #
// The lost-message incident (2026-08-17). Three independent silent failures    #
// in a row destroyed a user's message; each one is pinned below.               #
// --------------------------------------------------------------------------- #

describe('useTaskWs — a socket keeps its identity across a task switch', () => {
  it('a dying socket does not orphan the one that replaced it', async () => {
    // TaskDetailPage is not keyed by task id, so both sockets share `wsRef`.
    // The close of the socket the switch tore down used to null that ref
    // unconditionally — the LIVE socket became invisible, every send failed
    // silently, and the pill still read "connected".
    const { result, rerender } = renderHook(({ taskId }) => useTaskWs(taskId), {
      wrapper, initialProps: { taskId: 'task-A' },
    })
    const wsA = MockWebSocket.instances[0]
    wsA.readyState = MockWebSocket.OPEN

    act(() => rerender({ taskId: 'task-B' }))
    const wsB = MockWebSocket.instances[1]
    wsB.readyState = MockWebSocket.OPEN
    act(() => wsB.emit({ type: 'auth_ok' }))

    // A's close lands a beat AFTER B is installed. It must change nothing.
    act(() => { wsA.onclose?.() })
    expect(result.current.isConnected).toBe(true)

    const sent = send(() => result.current.sendMessage('goes to B'))
    expect(sentTypes(wsB).at(-1)).toEqual({
      type: 'user_message', content: 'goes to B', attachments: [],
    })
    expect(apiClient.post).not.toHaveBeenCalled()
    await act(async () => {
      wsB.emit({ type: 'prompt_request_id', prompt_request_id: 'p-b' })
      await sent
    })
  })

  it('detaches handlers before closing, so a torn-down socket stays quiet', () => {
    const { rerender } = renderHook(({ taskId }) => useTaskWs(taskId), {
      wrapper, initialProps: { taskId: 'task-A' },
    })
    const wsA = MockWebSocket.instances[0]
    act(() => rerender({ taskId: 'task-B' }))
    expect(wsA.readyState).toBe(MockWebSocket.CLOSED)
    expect(wsA.onclose).toBeNull()
    expect(wsA.onmessage).toBeNull()
  })
})


describe('useTaskWs — a composed message is never destroyed', () => {
  it('falls back to REST when the socket is not open, and binds the returned prid', async () => {
    vi.mocked(apiClient.post).mockResolvedValueOnce({
      data: { prompt_request_id: 'prid-rest' },
    })
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = latestSocket()          // never opened — readyState CONNECTING
    const sent = send(() => result.current.sendMessage('still gets through'))

    await act(async () => {
      await expect(sent).resolves.toEqual({ ok: true })
    })
    expect(apiClient.post).toHaveBeenCalledWith(
      '/tasks/task-1/messages',
      { content: 'still gets through', attachments: [] },
    )
    expect(ws.sent).toHaveLength(0)
    // The echo is aliased to the server's id, so the turn is addressable and
    // the history poll will merge onto the same row rather than duplicating it.
    expect(
      Object.values(useChatStore.getState().byTask['task-1']?.aliases ?? {}),
    ).toContain('prid-rest')
    expect(result.current.events.some(
      (e) => e.type === 'user_message' && e.id === 'prid-rest',
    )).toBe(true)
  })

  it('resumes the live stream for a REST-submitted turn once a socket is up', async () => {
    vi.mocked(apiClient.post).mockResolvedValueOnce({
      data: { prompt_request_id: 'prid-rest' },
    })
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = latestSocket()
    const sent = send(() => result.current.sendMessage('over rest'))
    await act(async () => { await sent })

    ws.readyState = MockWebSocket.OPEN
    act(() => ws.emit({ type: 'auth_ok' }))
    expect(sentTypes(ws).filter((m) => m.type === 'resume_stream')).toEqual([
      { type: 'resume_stream', prompt_request_id: 'prid-rest' },
    ])
  })

  it('reports the failure and takes the echo back when both roads are shut', async () => {
    vi.mocked(apiClient.post).mockRejectedValueOnce(new Error('gateway down'))
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const sent = send(() => result.current.sendMessage('do not lose me'))

    await act(async () => {
      await expect(sent).resolves.toEqual({ ok: false, reason: 'gateway down' })
    })
    // No bubble claiming a message the backend never saw…
    expect(result.current.events.some((e) => e.type === 'user_message')).toBe(false)
    // …and the reason reaches a screen, twice over: banner state + toast.
    expect(result.current.error).toBe('gateway down')
    expect(toast.error).toHaveBeenCalledWith('gateway down')
  })

  it('declares failure when the server never acks a frame it accepted', async () => {
    vi.useFakeTimers()
    try {
      const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
      const ws = openSocket()
      act(() => ws.emit({ type: 'auth_ok' }))
      const sent = send(() => result.current.sendMessage('into the void'))
      // `send()` returned without throwing — a half-open socket buffers
      // forever and never reports. Only the missing ack reveals it.
      expect(ws.sent).toHaveLength(1)

      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000)
        const outcome = await sent
        expect(outcome.ok).toBe(false)
      })
      expect(result.current.events.some((e) => e.type === 'user_message')).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('refuses an attachment-only send instead of dropping it', async () => {
    const { result } = renderHook(() => useTaskWs('task-1'), { wrapper })
    const ws = openSocket()
    act(() => ws.emit({ type: 'auth_ok' }))
    const sent = send(() => result.current.sendMessage('  ', ['/abs/a.png']))
    await expect(sent).resolves.toEqual({
      ok: false, reason: 'Add a message to send with the attachment.',
    })
    expect(ws.sent).toHaveLength(0)
  })
})
