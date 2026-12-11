import { describe, expect, it, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'

const router = vi.hoisted(() => ({
  params: {} as { id?: string; conversationId?: string },
  navigate: vi.fn(),
}))

vi.mock('react-router', () => ({
  useParams: () => router.params,
  useNavigate: () => router.navigate,
  NavLink: ({ children }: { children: ReactNode }) => <a>{children}</a>,
}))

// What the socket hook and the poll report, set per test (the defaults are an idle page).
const live = vi.hoisted(() => ({
  isStreaming: false,
  streamingConversationId: undefined as string | undefined,
  liveTurnPrid: null as string | null,
  finalizeLocalStream: vi.fn(),
  history: undefined as unknown,
}))

vi.mock('../api/use-claude-ws', () => ({
  useClaudeWebSocket: () => ({
    sendMessage: vi.fn(),
    isConnected: true,
    isStreaming: live.isStreaming,
    streamingConversationId: live.streamingConversationId,
    liveTurnPrid: live.liveTurnPrid,
    streamingText: '',
    streamingActivity: [],
    streamingToolCalls: [],
    streamCompletedLocally: false,
    finalizeLocalStream: live.finalizeLocalStream,
    turnStarted: false,
    pendingQuestion: null,
    answerQuestion: vi.fn(),
    error: null,
    fatalError: null,
    warnings: [],
    rateLimit: null,
    dismissWarning: vi.fn(),
    dismissRateLimit: vi.fn(),
    cancel: vi.fn(),
    retry: vi.fn(),
  }),
}))

vi.mock('../store/chat-store', () => {
  const state = { messagesByConversation: {}, setMessages: vi.fn() }
  const useChatStore = (selector: (s: typeof state) => unknown) => selector(state)
  useChatStore.getState = () => state
  return { useChatStore }
})

vi.mock('../api/use-conversation-messages', () => ({
  useConversationMessages: () => ({
    data: live.history,
    hasMoreBefore: false,
    totalCount: 0,
    loadedCount: 0,
    loadEarlier: vi.fn(),
  }),
}))

vi.mock('../api/use-conversations', () => ({
  useConversations: () => ({ data: { conversations: [] } }),
}))

vi.mock('../lib/use-send-chat-message', () => ({
  useSendChatMessage: () => vi.fn().mockResolvedValue({ ok: true }),
}))

vi.mock('../lib/use-transcript-scroll', () => ({
  useTranscriptScroll: () => ({ requestEarlier: vi.fn() }),
}))

vi.mock('@/lib/use-connection-toast', () => ({ useConnectionToast: () => {} }))
vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => ({ data: { id: 'p-1', owner_id: null }, isLoading: false }),
}))
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => () => true,
}))

// The shell is what this file is about; the panes are measured by their own tests.
vi.mock('./ConversationSidebar', () => ({
  ConversationSidebar: () => <div data-testid="conversation-sidebar" />,
}))
vi.mock('./ChatInput', () => ({ ChatInput: () => <div data-testid="chat-input" /> }))
vi.mock('./MessageBubble', () => ({ MessageBubble: () => null }))
vi.mock('./RateLimitBanner', () => ({ RateLimitBanner: () => null }))
vi.mock('./ShareDialog', () => ({ ShareDialog: () => null }))
vi.mock('./StreamingBubble', () => ({ StreamingBubble: () => null }))
vi.mock('./SuggestedQuestions', () => ({ SuggestedQuestions: () => null }))
vi.mock('@/components/common/AskUserQuestionCard', () => ({ AskUserQuestionCard: () => null }))

import ChatPage from './ChatPage'

function renderAt(conversationId?: string) {
  router.params = { id: 'p-1', conversationId }
  return render(<ChatPage />)
}

// A phone (below md) has room for ONE pane. The chat history is a pane like any other, and a
// phone that cannot show it has no route to the conversations already stored — the defect this
// pins. jsdom applies no media queries, so these assertions hold the breakpoint classes the
// container build actually ships; the geometry at 375 px is measured by e2e/mobile-pages.spec.ts.
describe('ChatPage layering: one pane on a phone, two from md up', () => {
  beforeEach(() => {
    router.navigate.mockReset()
  })

  it('opens on the conversation history when no conversation is chosen', () => {
    renderAt(undefined)
    const history = screen.getByTestId('chat-history-pane')
    // `hidden` would take the whole list off the phone screen.
    expect(history.className.split(/\s+/)).not.toContain('hidden')
  })

  it('still shows the transcript beside the history from md up', () => {
    renderAt(undefined)
    expect(screen.getByTestId('chat-thread-pane').className.split(/\s+/)).toContain('md:flex')
  })

  it('gives an open conversation a phone-only way back to the history', () => {
    renderAt('c-1')
    const back = screen.getByRole('button', { name: /back to chats/i })
    expect(back.className.split(/\s+/)).toContain('md:hidden')
    fireEvent.click(back)
    expect(router.navigate).toHaveBeenCalledWith('/projects/p-1/chat')
  })

  it('puts the open conversation across the phone and keeps the history for md up', () => {
    renderAt('c-1')
    const history = screen.getByTestId('chat-history-pane').className.split(/\s+/)
    expect(history).toContain('hidden')
    expect(history).toContain('md:flex')
    expect(screen.getByTestId('chat-thread-pane').className.split(/\s+/)).toContain('flex')
  })
})

// The persisted terminal row is the completion oracle (ADR-043 I3); the socket's `turn_complete` and
// `cancel_ack` only make the handoff quicker. Seen 2026-11-10: both frames missed, the transcript closed
// the turn within a second, and the page stayed on "Working" for good.
describe('ChatPage: the live answer ends when the transcript closes its turn', () => {
  const closed = (prid: string) => ({
    messages: [], inFlight: false, inFlightAssistant: null, pendingQuestion: null, queued: [],
    endedTurns: new Set([prid]),
  })

  beforeEach(() => {
    live.finalizeLocalStream.mockReset()
    Object.assign(live, { isStreaming: true, streamingConversationId: 'c-1', liveTurnPrid: 'p-live' })
  })

  it('lets go of the live answer once its own turn has a terminal row, no frame needed', () => {
    live.history = closed('p-live')
    renderAt('c-1')
    expect(live.finalizeLocalStream).toHaveBeenCalled()
  })

  it('keeps the live answer while only an earlier turn is closed', () => {
    live.history = closed('p-earlier')
    renderAt('c-1')
    expect(live.finalizeLocalStream).not.toHaveBeenCalled()
  })

  it('keeps the live answer before the bridge has named its turn', () => {
    live.liveTurnPrid = null
    live.history = closed('p-live')
    renderAt('c-1')
    expect(live.finalizeLocalStream).not.toHaveBeenCalled()
  })
})
