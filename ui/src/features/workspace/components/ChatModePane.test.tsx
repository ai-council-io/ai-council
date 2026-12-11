import { beforeEach, describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ChatEvent } from '../types/chat-events'
import { useDraftStore } from '@/stores/draft-store'
import { ChatModePane } from './ChatModePane'

beforeEach(() => {
  useDraftStore.getState().reset()
  localStorage.clear()
})

const user: ChatEvent = { type: 'user_message', id: 'p1', content: 'go', attachments: [] }

describe('ChatModePane — the composer says who is working', () => {
  it('names the mentor while it prepares, as the transcript does', () => {
    render(
      <ChatModePane
        taskId="t1" isStreaming turnPhase="running" turnStarted
        events={[user, { type: 'mentor_message', id: 'm', variant: 'preparing', content: 'x', at: 1 }]}
      />,
    )
    expect(screen.getByTestId('chat-input-status'))
      .toHaveTextContent("Mentor is reading the project's knowledge for your request")
  })

  it('names the agent once it works', () => {
    render(
      <ChatModePane
        taskId="t1" isStreaming turnPhase="running" turnStarted
        events={[user, { type: 'text_delta', id: 't', text: 'on it' }]}
      />,
    )
    expect(screen.getByTestId('chat-input-status')).toHaveTextContent(/^Agent is working$/)
  })
})
