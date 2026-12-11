import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Stub api-client + sonner so the component exercises real hook code but
// hits an in-test fake transport. Same hoist trick the workspace tests use.
const { mockedPost, toastError, toastSuccess } = vi.hoisted(() => ({
  mockedPost: vi.fn(),
  toastError: vi.fn(),
  toastSuccess: vi.fn(),
}))

vi.mock('@/lib/api-client', () => ({
  apiClient: { post: mockedPost },
}))

vi.mock('sonner', () => ({
  toast: { error: toastError, success: toastSuccess },
}))

import { ShareDialog } from './ShareDialog'

function makeWrapper() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  }
}

function setup(overrides: Partial<React.ComponentProps<typeof ShareDialog>> = {}) {
  const onOpenChange = vi.fn()
  const props: React.ComponentProps<typeof ShareDialog> = {
    conversationId: 'conv-1',
    conversationTitle: 'My chat',
    open: true,
    onOpenChange,
    ...overrides,
  }
  const Wrapper = makeWrapper()
  const utils = render(
    <Wrapper>
      <ShareDialog {...props} />
    </Wrapper>,
  )
  return { onOpenChange, ...utils }
}

// Radix Tabs activates on mouseDown (button=0), not click — see
// node_modules/@radix-ui/react-tabs/dist/index.mjs:121. Without it the
// inactive TabsContent never mounts and the Generate-link button never
// reaches the DOM.
function activateLinkTab(): void {
  fireEvent.mouseDown(
    screen.getByRole('tab', { name: /by link/i }),
    { button: 0 },
  )
}

async function generateLinkButton(): Promise<HTMLButtonElement> {
  return (await screen.findByRole('button', {
    name: /generate link/i,
  })) as HTMLButtonElement
}

describe('ShareDialog — link tab', () => {
  beforeEach(() => {
    mockedPost.mockReset()
    toastError.mockReset()
    toastSuccess.mockReset()
  })
  afterEach(() => {
    mockedPost.mockReset()
  })

  it('disables Generate link while the assistant is streaming', async () => {
    setup({ isStreaming: true })
    activateLinkTab()
    expect(await generateLinkButton()).toBeDisabled()
    expect(mockedPost).not.toHaveBeenCalled()
  })

  it('shows the server-supplied 409 detail INLINE (not an obscured toast)', async () => {
    const detail =
      'Wait for the AI response to finish before sharing this conversation.'
    mockedPost.mockRejectedValueOnce({
      response: { status: 409, data: { detail } },
    })
    setup()
    activateLinkTab()
    fireEvent.click(await generateLinkButton())
    // Surfaced inside the dialog (role=alert), where the user is looking —
    // NOT a bottom-right toast that hides behind the chat-input bar.
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(detail)
    expect(toastError).not.toHaveBeenCalled()
  })

  it('shows a generic inline error for non-409 failures', async () => {
    mockedPost.mockRejectedValueOnce({
      response: { status: 500, data: { detail: 'boom' } },
    })
    setup()
    activateLinkTab()
    fireEvent.click(await generateLinkButton())
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/could not generate a share link/i)
    expect(toastError).not.toHaveBeenCalled()
  })

  it('renders the returned URL on success', async () => {
    mockedPost.mockResolvedValueOnce({
      data: { token: 'tok', url: '/shared/tok', conversation_id: 'snap' },
    })
    setup()
    activateLinkTab()
    fireEvent.click(await generateLinkButton())
    const expectedUrl = `${window.location.origin}/shared/tok`
    await waitFor(() =>
      expect(screen.getByDisplayValue(expectedUrl)).toBeInTheDocument(),
    )
  })

  it('wraps a long title instead of nowrap-truncating (which blew the modal out)', () => {
    const longTitle =
      'С учетом всех знаний о проекте, подготовь подробную постановку задачи с edge-кейсами'
    setup({ conversationTitle: longTitle })
    const desc = screen.getByText(longTitle, { exact: false })
    // wrapping (line-clamp) keeps the modal at its max width; nowrap `truncate`
    // forced the grid min-content past max-w-md (the reported blow-out).
    expect(desc.className).toMatch(/line-clamp-2/)
    expect(desc.className).not.toMatch(/\btruncate\b/)
  })
})
