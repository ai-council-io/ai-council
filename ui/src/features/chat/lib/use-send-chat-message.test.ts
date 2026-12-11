import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { SendResult } from '@/lib/send-result'
import { useChatStore } from '../store/chat-store'

const navigate = vi.fn()
const createConversation = vi.fn()
const rename = vi.fn()
let conversations: { id: string; title: string }[] = []

vi.mock('react-router', () => ({ useNavigate: () => navigate }))
vi.mock('../api/use-conversations', () => ({
  useCreateConversation: () => ({ mutateAsync: createConversation }),
  useRenameConversation: () => ({ mutate: rename }),
  useConversations: () => ({ data: { conversations } }),
}))

import { useSendChatMessage } from './use-send-chat-message'

const taken: SendResult = { ok: true }
const refused: SendResult = { ok: false, reason: 'no chat:edit' }

function setup(conversationId: string | undefined, answer: SendResult) {
  const sendMessage = vi.fn(async () => answer)
  const { result } = renderHook(() =>
    useSendChatMessage({ projectId: 'p-1', conversationId, sendMessage }),
  )
  return { send: result.current, sendMessage }
}

describe('useSendChatMessage', () => {
  beforeEach(() => {
    navigate.mockClear()
    rename.mockClear()
    createConversation.mockReset()
    createConversation.mockImplementation(async (title: string) => ({ id: `conv-${createConversation.mock.calls.length}`, title }))
    conversations = []
    useChatStore.setState({ messagesByConversation: {} })
  })

  it("answers with the bridge's word in an open conversation", async () => {
    const { send, sendMessage } = setup('conv-a', refused)
    await expect(send('hello')).resolves.toEqual(refused)
    expect(sendMessage).toHaveBeenCalledWith('hello', '', undefined, 'conv-a')
  })

  it('names an untitled chat from its first message only once the message is taken', async () => {
    conversations = [{ id: 'conv-a', title: 'New chat' }]
    const refusedSetup = setup('conv-a', refused)
    await refusedSetup.send('Why is the build red?')
    expect(rename).not.toHaveBeenCalled() // a title from a message that was never sent would lie

    const takenSetup = setup('conv-a', taken)
    await takenSetup.send('Why is the build red?')
    expect(rename).toHaveBeenCalledWith({ id: 'conv-a', title: 'Why is the build red?' })
  })

  it('opens the new conversation once its first message is taken', async () => {
    const { send, sendMessage } = setup(undefined, taken)
    await expect(send('first')).resolves.toEqual(taken)
    expect(sendMessage).toHaveBeenCalledWith('first', '', undefined, 'conv-1')
    expect(navigate).toHaveBeenCalledWith('/projects/p-1/chat/conv-1', { replace: true })
  })

  // The text stays on the "New chat" screen where it was typed, with the reason; the retry goes
  // to the conversation already created instead of leaving a trail of empty ones.
  it('stays on the new-chat screen when the first message is refused, and retries into the same conversation', async () => {
    const sendMessage = vi.fn(async (): Promise<SendResult> => refused)
    const { result } = renderHook(() =>
      useSendChatMessage({ projectId: 'p-1', conversationId: undefined, sendMessage }),
    )
    await act(async () => { await result.current('first') })
    expect(navigate).not.toHaveBeenCalled()

    sendMessage.mockImplementation(async () => taken)
    await act(async () => { await result.current('first, again') })
    expect(createConversation).toHaveBeenCalledTimes(1)
    expect(sendMessage).toHaveBeenLastCalledWith('first, again', '', undefined, 'conv-1')
    expect(navigate).toHaveBeenCalledWith('/projects/p-1/chat/conv-1', { replace: true })
  })

  it('carries the reason when the conversation cannot even be created', async () => {
    createConversation.mockRejectedValue(new Error('boom'))
    const { send, sendMessage } = setup(undefined, taken)
    await expect(send('first')).resolves.toMatchObject({ ok: false })
    expect(sendMessage).not.toHaveBeenCalled()
  })
})
