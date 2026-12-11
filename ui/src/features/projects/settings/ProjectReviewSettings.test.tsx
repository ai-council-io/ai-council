import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import type { ReviewSettings } from './api/use-review-settings'
import { ReviewSettingsSection } from './ProjectReviewSettings'

/**
 * The project's reviewer (ADR-165): which model reviews its changes, and the language
 * the findings are written in.
 *
 * What the section must not get wrong is what a settings form usually gets wrong:
 * offering choices of its own (the server decides what may be chosen), losing the
 * person's choice on a refusal, drawing a healthy choice over a stored one that makes
 * every review refuse, and hiding what the change costs until after it is made.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), put: vi.fn() },
}))

let grants = new Set(['review:view', 'review:edit'])
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => (_p: unknown, feature: string, action: string) =>
    grants.has(`${feature}:${action}`),
}))

const mockedGet = vi.mocked(apiClient.get)
const mockedPut = vi.mocked(apiClient.put)

const PROJECT = '11111111-1111-1111-1111-111111111111'

/** What review-service offers today, as the gateway sends it. */
function settings(over: Partial<ReviewSettings> = {}): ReviewSettings {
  return {
    model: 'claude-opus-5-5',
    language: 'de',
    chosen: true,
    models: [
      { id: 'claude-sonnet-5', label: 'Sonnet 5', is_default: true },
      { id: 'claude-opus-5-5', label: 'Opus 5.5', is_default: false },
      { id: 'claude-haiku-4-5-20251001', label: 'Haiku 4.5', is_default: false },
    ],
    languages: [
      { code: 'en', name: 'English', is_default: true },
      { code: 'ru', name: 'Russian', is_default: false },
      { code: 'de', name: 'German', is_default: false },
    ],
    unusable_reason: '',
    ...over,
  }
}

function renderSection() {
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
      mutations: { retry: false },
    },
  })
  return render(
    <QueryClientProvider client={client}>
      <ReviewSettingsSection project={{ id: PROJECT, owner_id: 'someone-else' }} />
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

const modelRadio = (label: string) => screen.getByRole('radio', { name: new RegExp(`^${label}`) })
const languageSelect = () => screen.getByRole('combobox', { name: 'Language' })
const saveButton = () => screen.getByRole('button', { name: /save/i })

beforeEach(() => {
  vi.clearAllMocks()
  grants = new Set(['review:view', 'review:edit'])
})

describe('the choices come from the server', () => {
  it('offers exactly what review-service offers, with the one in force selected', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    const group = screen.getByRole('radiogroup', { name: 'Model' })
    expect(within(group).getAllByRole('radio')).toHaveLength(3)
    expect(modelRadio('Sonnet 5')).not.toBeChecked()
    // The id is what the run is signed with, so the person sees it too.
    expect(within(group).getByText('claude-opus-5-5')).toBeInTheDocument()
    expect(languageSelect()).toHaveValue('de')
    expect(within(languageSelect()).getAllByRole('option').map((o) => o.textContent)).toEqual([
      'English (default)', 'Russian', 'German',
    ])
    expect(mockedGet).toHaveBeenCalledWith(`/projects/${PROJECT}/review-settings`)
  })

  it('marks the default model, and only it', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Sonnet 5')).toBeInTheDocument())
    expect(modelRadio('Sonnet 5').closest('label')).toHaveTextContent('Default')
    expect(modelRadio('Opus 5.5').closest('label')).not.toHaveTextContent('Default')
  })

  it('a project that never chose is told its reviews run with the defaults', async () => {
    mockedGet.mockResolvedValue({
      data: settings({ model: 'claude-sonnet-5', language: 'en', chosen: false }),
    } as never)
    renderSection()

    await waitFor(() =>
      expect(screen.getByText(/has not chosen a reviewer/i)).toBeInTheDocument(),
    )
  })

  it('a project that chose is not told otherwise — the control', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    expect(screen.queryByText(/has not chosen a reviewer/i)).toBeNull()
  })
})

describe('saving', () => {
  it('stays off until something changes, then sends exactly the choice', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    mockedPut.mockResolvedValue({
      data: settings({ model: 'claude-sonnet-5', language: 'ru' }),
    } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    expect(saveButton()).toBeDisabled()

    fireEvent.click(modelRadio('Sonnet 5'))
    fireEvent.change(languageSelect(), { target: { value: 'ru' } })
    expect(saveButton()).toBeEnabled()
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPut).toHaveBeenCalledOnce())
    expect(mockedPut).toHaveBeenCalledWith(`/projects/${PROJECT}/review-settings`, {
      model: 'claude-sonnet-5',
      language: 'ru',
    })
    // The saved answer is what the form now shows — and there is nothing left to save.
    await waitFor(() => expect(saveButton()).toBeDisabled())
    expect(modelRadio('Sonnet 5')).toBeChecked()
    expect(languageSelect()).toHaveValue('ru')
  })

  it('going back to what is stored is not a change', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    fireEvent.click(modelRadio('Sonnet 5'))
    fireEvent.click(modelRadio('Opus 5.5'))
    expect(saveButton()).toBeDisabled()
  })

  it('a refusal keeps the choice on screen and says why, in the server’s words', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    mockedPut.mockRejectedValue(
      refused("the review language 'ru' is not offered; choose one of de, en"),
    )
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    fireEvent.click(modelRadio('Sonnet 5'))
    fireEvent.change(languageSelect(), { target: { value: 'ru' } })
    fireEvent.click(saveButton())

    await waitFor(() =>
      expect(screen.getByText(/the review language 'ru' is not offered/)).toBeVisible(),
    )
    expect(modelRadio('Sonnet 5')).toBeChecked()
    expect(languageSelect()).toHaveValue('ru')
    expect(saveButton()).toBeEnabled()
  })

  it('says what a change costs before it is made', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    expect(screen.getByText(/reviews every file again on the next run/i)).toBeInTheDocument()
    expect(screen.getByText(/second pass/i)).toBeInTheDocument()
  })
})

describe('a stored choice nobody offers any more', () => {
  it('is named, with the reason every review is refused, and is not drawn as healthy', async () => {
    const reason =
      "the review model 'claude-opus-4' is not offered; choose one of claude-sonnet-5. " +
      'Every review of this project is refused until another is chosen'
    mockedGet.mockResolvedValue({
      data: settings({ model: 'claude-opus-4', language: 'en', unusable_reason: reason }),
    } as never)
    renderSection()

    await waitFor(() => expect(screen.getByText(reason)).toBeVisible())
    expect(screen.getByText(/reviews of this project are refused/i)).toBeVisible()
    // The stored value is shown as what it is — not silently replaced by the default.
    expect(screen.getByText('claude-opus-4')).toBeInTheDocument()
    expect(screen.getByText(/no longer offered/i)).toBeInTheDocument()
    expect(modelRadio('Sonnet 5')).not.toBeChecked()
    expect(saveButton()).toBeDisabled()

    fireEvent.click(modelRadio('Sonnet 5'))
    expect(saveButton()).toBeEnabled()
  })
})

describe('who may change it', () => {
  it('a member without Code Review · Edit sees the choice and which grant changes it', async () => {
    grants = new Set(['review:view'])
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    expect(modelRadio('Sonnet 5')).toBeDisabled()
    expect(languageSelect()).toBeDisabled()
    expect(screen.queryByRole('button', { name: /save/i })).toBeNull()
    expect(screen.getByText(/Changing it needs/)).toHaveTextContent('Code Review · Edit')
  })
})

describe('a read that failed', () => {
  it('says so, rather than drawing an empty form', async () => {
    mockedGet.mockRejectedValue(refused('review-service is not reachable'))
    renderSection()

    await waitFor(() =>
      expect(screen.getByText(/review-service is not reachable/)).toBeVisible(),
    )
    expect(screen.queryByRole('radio')).toBeNull()
    expect(screen.queryByRole('button', { name: /save/i })).toBeNull()
  })
})
