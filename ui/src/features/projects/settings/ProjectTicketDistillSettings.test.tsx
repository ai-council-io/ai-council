import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import type { TicketDistillSettings } from './api/use-ticket-distill-settings'
import { TicketDistillSettingsSection } from './ProjectTicketDistillSettings'

/**
 * How the project's tickets are distilled (KC-2.18). What the section must not get wrong: offering a
 * model of its own, turning an unread queue into zero, sending a setting the person did not change,
 * losing what the person set on a refusal, and asking the wrong grant — this is the tickets'.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), put: vi.fn() },
}))

let grants = new Set(['tickets:view', 'tickets:edit'])
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => (_p: unknown, feature: string, action: string) =>
    grants.has(`${feature}:${action}`),
}))

const mockedGet = vi.mocked(apiClient.get)
const mockedPut = vi.mocked(apiClient.put)
const PROJECT = '11111111-1111-1111-1111-111111111111'

function settings(over: Partial<TicketDistillSettings> = {}): TicketDistillSettings {
  return {
    model: 'claude-sonnet-5',
    chosen: false,
    models: [
      { id: 'claude-sonnet-5', label: 'Sonnet 5', is_default: true },
      { id: 'claude-opus-5-5', label: 'Opus 5.5', is_default: false },
    ],
    enabled: true,
    daily_budget: null,
    unusable_reason: '',
    queue: {
      waiting: 40, probes_waiting: null, spent_today: 6, probes_today: null, budget_left: null,
      resets_at: '00:00 UTC',
      unknown_reason: '', requested: null, read_waiting: null, read_window_days: 0,
    },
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
      <TicketDistillSettingsSection project={{ id: PROJECT, owner_id: 'someone-else' }} />
    </QueryClientProvider>,
  )
}

function refused(detail: string) {
  return new AxiosError('Bad Request', '400', undefined, undefined, {
    status: 400, statusText: 'Bad Request', data: { detail }, headers: {},
    config: { headers: new AxiosHeaders() },
  })
}

const modelRadio = (label: string) => screen.getByRole('radio', { name: new RegExp(`^${label}`) })
const saveButton = () => screen.getByRole('button', { name: /save ticket distillation/i })
const enabledSwitch = () => screen.getByTestId('ticket-distill-enabled')
const budgetInput = () => screen.getByTestId('ticket-distill-daily-budget') as HTMLInputElement
const queueLine = () => screen.getByTestId('work-queue')

beforeEach(() => {
  vi.clearAllMocks()
  grants = new Set(['tickets:view', 'tickets:edit'])
})

describe('what the page shows', () => {
  it('reads the project’s settings and says which model a project that chose none gets', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Sonnet 5')).toBeChecked())
    expect(mockedGet).toHaveBeenCalledWith(`/projects/${PROJECT}/ticket-distill-settings`)
    expect(screen.getByTestId('ticket-distill-default')).toHaveTextContent(
      'Its tickets are distilled by Sonnet 5, the first this installation offers.',
    )
  })

  it('says what waits and how much went to the agent today', async () => {
    mockedGet.mockResolvedValue({
      data: settings({ daily_budget: 10, queue: { ...settings().queue, budget_left: 4 } }),
    } as never)
    renderSection()

    await waitFor(() => expect(queueLine()).toHaveTextContent('40 tickets wait for distillation.'))
    expect(queueLine()).toHaveTextContent('6 went to the agent today, 4 of 10 left until 00:00 UTC.')
  })

  it('a queue that could not be read is said, never a zero', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        queue: {
          waiting: null, probes_waiting: null, spent_today: null, probes_today: null, budget_left: null,
          resets_at: '00:00 UTC', unknown_reason: 'the queue could not be read: state-service is down',
          requested: null, read_waiting: null, read_window_days: 0,
        },
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(queueLine()).toHaveTextContent(/state-service is down/))
    expect(queueLine()).not.toHaveTextContent(/\b0\b/)
  })

  it('a stored model nobody offers is shown as stored, with the server’s reason', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        model: 'claude-opus-4', chosen: true,
        unusable_reason: "the ticket distillation model 'claude-opus-4' is not offered",
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(screen.getByText(/No ticket of this project is distilled/)).toBeInTheDocument())
    expect(screen.getByText('No longer offered — choose another')).toBeInTheDocument()
    expect(screen.queryAllByRole('radio', { checked: true })).toHaveLength(0)
  })
})

describe('saving', () => {
  it('switching off sends exactly that', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    mockedPut.mockResolvedValue({ data: settings({ enabled: false }) } as never)
    renderSection()

    await waitFor(() => expect(enabledSwitch()).toHaveAttribute('aria-checked', 'true'))
    expect(saveButton()).toBeDisabled()
    fireEvent.click(enabledSwitch())
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPut).toHaveBeenCalledOnce())
    expect(mockedPut).toHaveBeenCalledWith(`/projects/${PROJECT}/ticket-distill-settings`, { enabled: false })
  })

  it('a model and a budget are sent as named; emptying the budget sends 0', async () => {
    mockedGet.mockResolvedValue({ data: settings({ daily_budget: 25 }) } as never)
    mockedPut.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(budgetInput()).toHaveValue('25'))
    fireEvent.click(modelRadio('Opus 5.5'))
    fireEvent.change(budgetInput(), { target: { value: '' } })
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPut).toHaveBeenCalledOnce())
    expect(mockedPut).toHaveBeenCalledWith(`/projects/${PROJECT}/ticket-distill-settings`, {
      model: 'claude-opus-5-5', daily_budget: 0,
    })
  })

  it('a budget that is not a whole number of 1 or more is refused here', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(budgetInput()).toBeEnabled())
    fireEvent.change(budgetInput(), { target: { value: '0' } })

    expect(screen.getByText(/whole number of tickets, 1 or more/)).toBeInTheDocument()
    expect(saveButton()).toBeDisabled()
  })

  it('a refusal keeps what the person set and says why', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    mockedPut.mockRejectedValue(refused('the ticket distillation daily budget: too large'))
    renderSection()

    await waitFor(() => expect(budgetInput()).toBeEnabled())
    fireEvent.change(budgetInput(), { target: { value: '30' } })
    fireEvent.click(saveButton())

    await waitFor(() => expect(screen.getByText(/daily budget: too large/)).toBeVisible())
    expect(budgetInput()).toHaveValue('30')
    expect(saveButton()).toBeEnabled()
  })

  it('a reader sees the settings and which tickets grant changes them, not a Save', async () => {
    grants = new Set(['tickets:view', 'review:edit'])
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Sonnet 5')).toBeChecked())
    expect(screen.queryByRole('button', { name: /save ticket distillation/i })).toBeNull()
    expect(screen.getByText(/Changing it needs/)).toBeInTheDocument()
    expect(enabledSwitch()).toBeDisabled()
  })
})
