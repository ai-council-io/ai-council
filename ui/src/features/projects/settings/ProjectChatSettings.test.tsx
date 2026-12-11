import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import type { ChatSettings } from './api/use-chat-settings'
import { ChatSettingsSection } from './ProjectChatSettings'

/**
 * Settings → AI chat (ADR-207): which model answers this project's chat.
 *
 * The list comes from the HOST's own Claude Code configuration through the bridge;
 * the page draws it and holds no list of its own. The choice is written through the
 * ordinary project-settings merge, and a stored value this installation no longer
 * offers refuses the chat — so the page must say that instead of drawing the stale
 * value as a healthy choice.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), patch: vi.fn() },
}))

const mockedGet = vi.mocked(apiClient.get)
const mockedPatch = vi.mocked(apiClient.patch)

const PROJECT = '11111111-1111-1111-1111-111111111111'

/** What the bridge answers today, once the project chose model-b. */
function settings(over: Partial<ChatSettings> = {}): ChatSettings {
  return {
    model: 'model-b',
    chosen: true,
    models: [
      { id: 'model-a', label: 'model-a', is_default: true },
      { id: 'model-b', label: 'model-b', is_default: false },
    ],
    unusable_reason: '',
    source: '/home/council/.claude/settings.json',
    ...over,
  }
}

function renderSection({ mayChange = true }: Readonly<{ mayChange?: boolean }> = {}) {
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
      mutations: { retry: false },
    },
  })
  return render(
    <QueryClientProvider client={client}>
      <ChatSettingsSection
        project={{ id: PROJECT, owner_id: 'someone-else' }}
        mayChange={mayChange}
      />
    </QueryClientProvider>,
  )
}

function refused(detail: string) {
  return new AxiosError('Bad Request', '400', undefined, undefined, {
    status: 400,
    statusText: 'Bad Request',
    data: { detail },
    headers: {},
    config: { headers: new AxiosHeaders() },
  })
}

const modelRadio = (id: string) => screen.getByRole('radio', { name: new RegExp(`^${id}`) })
const saveButton = () => screen.getByRole('button', { name: /save/i })

beforeEach(() => {
  vi.clearAllMocks()
})

describe('the choices come from the server', () => {
  it('offers exactly what the bridge offers, with the stored one selected', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('model-b')).toBeChecked())
    const group = screen.getByRole('radiogroup', { name: 'Model' })
    expect(within(group).getAllByRole('radio')).toHaveLength(2)
    expect(modelRadio('model-a')).not.toBeChecked()
    expect(mockedGet).toHaveBeenCalledWith(`/chat/settings/${PROJECT}`)
    // The page names where the list came from, so an operator knows which file to edit.
    expect(screen.getByText('/home/council/.claude/settings.json')).toBeInTheDocument()
  })

  it('marks the default model, and only it', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('model-a')).toBeInTheDocument())
    expect(modelRadio('model-a').closest('label')).toHaveTextContent('Default')
    expect(modelRadio('model-b').closest('label')).not.toHaveTextContent('Default')
  })

  it('a project that never chose runs the default and is told so', async () => {
    mockedGet.mockResolvedValue({
      data: settings({ model: 'model-a', chosen: false }),
    } as never)
    renderSection()

    await waitFor(() =>
      expect(screen.getByText(/has not chosen a model yet/i)).toBeInTheDocument(),
    )
    expect(modelRadio('model-a')).toBeChecked()
  })

  it('a project that chose is not told otherwise — the control', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('model-b')).toBeChecked())
    expect(screen.queryByText(/has not chosen a model yet/i)).toBeNull()
  })
})

describe('saving', () => {
  it('stays off until something changes, then writes only the chat section', async () => {
    mockedGet
      .mockResolvedValueOnce({ data: settings() } as never)
      .mockResolvedValueOnce({ data: settings({ model: 'model-a' }) } as never)
    mockedPatch.mockResolvedValue({ data: { id: PROJECT } } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('model-b')).toBeChecked())
    expect(saveButton()).toBeDisabled()

    fireEvent.click(modelRadio('model-a'))
    expect(saveButton()).toBeEnabled()
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPatch).toHaveBeenCalledOnce())
    expect(mockedPatch).toHaveBeenCalledWith(`/projects/${PROJECT}/settings`, {
      settings: { chat: { model: 'model-a' } },
    })
    await waitFor(() => expect(saveButton()).toBeDisabled())
    expect(modelRadio('model-a')).toBeChecked()
  })

  it('going back to what is stored is not a change', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('model-b')).toBeChecked())
    fireEvent.click(modelRadio('model-a'))
    fireEvent.click(modelRadio('model-b'))
    expect(saveButton()).toBeDisabled()
  })

  it('a refusal keeps the choice on screen and says why, in the server’s words', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    mockedPatch.mockRejectedValue(refused('this project is not yours to change'))
    renderSection()

    await waitFor(() => expect(modelRadio('model-b')).toBeChecked())
    fireEvent.click(modelRadio('model-a'))
    fireEvent.click(saveButton())

    await waitFor(() =>
      expect(screen.getByText(/this project is not yours to change/)).toBeVisible(),
    )
    expect(modelRadio('model-a')).toBeChecked()
    expect(saveButton()).toBeEnabled()
  })
})

describe('a stored choice nobody offers any more', () => {
  it('is named with the reason the chat is refused, and is not drawn as healthy', async () => {
    const reason =
      "the chat model 'gone' is not offered on this installation; choose one of "
      + 'model-a, model-b in Settings > AI chat'
    mockedGet.mockResolvedValue({
      data: settings({ model: 'gone', unusable_reason: reason }),
    } as never)
    renderSection()

    await waitFor(() => expect(screen.getByText(reason)).toBeVisible())
    expect(screen.getByText(/AI chat of this project is refused/i)).toBeVisible()
    expect(screen.getByText('gone')).toBeInTheDocument()
    expect(screen.getByText(/no longer offered/i)).toBeInTheDocument()
    expect(modelRadio('model-a')).not.toBeChecked()
    expect(saveButton()).toBeDisabled()

    fireEvent.click(modelRadio('model-a'))
    expect(saveButton()).toBeEnabled()
  })
})

describe('who may change it', () => {
  it('a member without Settings · Edit sees the choice and which grant changes it', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection({ mayChange: false })

    await waitFor(() => expect(modelRadio('model-b')).toBeChecked())
    expect(modelRadio('model-a')).toBeDisabled()
    expect(screen.queryByRole('button', { name: /save/i })).toBeNull()
    expect(screen.getByText(/Changing it needs/)).toHaveTextContent('Settings · Edit')
  })
})

describe('a read that failed', () => {
  it('says so, rather than drawing an empty form', async () => {
    mockedGet.mockRejectedValue(refused('the AI chat bridge is not running on this host'))
    renderSection()

    await waitFor(() =>
      expect(screen.getByText(/AI chat bridge is not running on this host/)).toBeVisible(),
    )
    expect(screen.queryByRole('radio')).toBeNull()
    expect(screen.queryByRole('button', { name: /save/i })).toBeNull()
  })
})
