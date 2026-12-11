import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'

vi.mock('react-router', () => ({
  NavLink: ({ children }: { children: ReactNode }) => <a>{children}</a>,
  useNavigate: () => vi.fn(),
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))
vi.mock('../api/use-conversations', () => ({
  useConversations: () => ({
    data: { conversations: [{ id: 'c-1', title: 'Why is CI red', updated_at: 0, shared_by_email: '' }] },
    isLoading: false,
    isError: false,
  }),
  useCreateConversation: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteConversation: () => ({ mutate: vi.fn(), isPending: false }),
  useRenameConversation: () => ({ mutate: vi.fn(), isPending: false }),
}))
vi.mock('./ShareDialog', () => ({ ShareDialog: () => null }))

import { ConversationSidebar } from './ConversationSidebar'

// ADR-120: starting, renaming, sharing and deleting a conversation is `chat:edit` on the gateway.
describe('ConversationSidebar', () => {
  it('lets a writer start and manage conversations', () => {
    render(<ConversationSidebar projectId="p-1" activeConversationId={undefined} canWrite />)
    expect(screen.getByRole('button', { name: /New chat/ })).toBeInTheDocument()
    expect(screen.getByLabelText('Conversation actions')).toBeInTheDocument()
  })

  it('gives a reader the list and nothing that writes', () => {
    render(<ConversationSidebar projectId="p-1" activeConversationId={undefined} canWrite={false} />)
    expect(screen.getByText('Why is CI red')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /New chat/ })).toBeNull()
    expect(screen.queryByLabelText('Conversation actions')).toBeNull()
  })
})
