import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import type {
  KnowledgeReviewModelOption,
  KnowledgeReviewSettings,
} from './api/use-knowledge-review-settings'
import { KnowledgeReviewSettingsSection } from './ProjectKnowledgeReviewSettings'

/**
 * How the project's knowledge is reviewed (R-KR-38, KC-2.18), each offered model beside how it
 * measured here (R-KR-39). What the section must not get wrong: offering choices or a default of its
 * own, turning «not measured» or an unread queue into zero, hiding which model a project that chose
 * none gets and why, drawing a healthy choice over a stored one every review waits on, sending a
 * setting the person did not change, and losing what the person set on a refusal.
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

function option(over: Partial<KnowledgeReviewModelOption> & { id: string; label: string }): KnowledgeReviewModelOption {
  return {
    is_default: false,
    measured: false,
    probes: 0,
    measured_at: '',
    second_opinion_needed: null,
    code_task_not_judged: '',
    fixture_holds: 0,
    fixture_wrong: 0,
    fixture_outdated: 0,
    fixture_outdated_marked: 0,
    fixture_control: null,
    ...over,
  }
}

function settings(over: Partial<KnowledgeReviewSettings> = {}): KnowledgeReviewSettings {
  return {
    model: 'claude-opus-5-5',
    chosen: false,
    models: [
      option({ id: 'claude-sonnet-5', label: 'Sonnet 5' }),
      option({
        id: 'claude-opus-5-5', label: 'Opus 5.5', is_default: true, measured: true, probes: 325,
        measured_at: new Date(Date.now() - 2 * 3_600_000).toISOString(),
        second_opinion_needed: false, fixture_holds: 40, fixture_wrong: 0, fixture_outdated: 19,
        fixture_outdated_marked: 19, fixture_control: true,
      }),
      option({ id: 'claude-haiku-4-5-20251001', label: 'Haiku 4.5', measured: true, probes: 40 }),
    ],
    default_because: 'measured',
    default_among: 1,
    unusable_reason: '',
    current_prompt_identity: 'kr-1a2b3c4d5e6f7a8b',
    enabled: true,
    second_opinion: '',
    daily_budget: 150,
    budget_source: 'default',
    budget_default: 150,
    queue: {
      waiting: 12, probes_waiting: 0, spent_today: 7, probes_today: 2, budget_left: 143,
      resets_at: '00:00 UTC',
      unknown_reason: '', requested: 0, read_waiting: 0, read_window_days: 14,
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
      <KnowledgeReviewSettingsSection project={{ id: PROJECT, owner_id: 'someone-else' }} />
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
const saveButton = () => screen.getByRole('button', { name: /save knowledge review/i })
const enabledSwitch = () => screen.getByTestId('knowledge-review-enabled')
const secondOpinion = () => screen.getByTestId('knowledge-review-second-opinion') as HTMLSelectElement
const budgetInput = () => screen.getByTestId('knowledge-review-daily-budget') as HTMLInputElement
const noLimitBox = () => screen.getByTestId('budget-no-limit') as HTMLInputElement
const queueLine = () => screen.getByTestId('work-queue')
const optionRow = (id: string) => screen.getByTestId(`knowledge-reviewer-option-${id}`)

beforeEach(() => {
  vi.clearAllMocks()
  grants = new Set(['review:view', 'review:edit'])
})

describe('the choices and how each measured come from the server', () => {
  it('offers exactly what review-service offers, with the model in force selected', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    expect(within(screen.getByRole('radiogroup', { name: 'Model' })).getAllByRole('radio')).toHaveLength(3)
    expect(mockedGet).toHaveBeenCalledWith(`/projects/${PROJECT}/knowledge-review-settings`)
  })

  it('says how each model was measured, and no share or bound of it (KR-33)', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    expect(optionRow('claude-opus-5-5')).toHaveTextContent(/The only model measured on this prompt \(325 probes, /)
    expect(optionRow('claude-haiku-4-5-20251001')).toHaveTextContent(/^Haiku 4\.5.*Measured on this prompt \(40 probes\)\.$/)
    expect(optionRow('claude-sonnet-5')).toHaveTextContent('Not measured on this project yet.')
    expect(optionRow('claude-sonnet-5')).not.toHaveTextContent(/\b0(\.0+)?\b/)
    const models = screen.getByRole('radiogroup', { name: 'Model' })
    // A share or a bound reads as a fraction or a percent; model names (Opus 5.5) are neither.
    expect(models).not.toHaveTextContent(/%|right at least|\b0\.\d/)
  })

  it('says which model a project that chose none gets, and that it was the only one measured', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(screen.getByTestId('knowledge-reviewer-default')).toBeInTheDocument())
    expect(screen.getByTestId('knowledge-reviewer-default')).toHaveTextContent(
      'It is reviewed by Opus 5.5, the only model measured on this prompt.',
    )
    expect(optionRow('claude-opus-5-5')).toHaveTextContent('Default')
    expect(optionRow('claude-sonnet-5')).not.toHaveTextContent('Default')
  })

  it('says the default measured best of how many the server ranked it among', async () => {
    mockedGet.mockResolvedValue({ data: settings({ default_among: 2 }) } as never)
    renderSection()

    await waitFor(() => expect(screen.getByTestId('knowledge-reviewer-default')).toBeInTheDocument())
    expect(screen.getByTestId('knowledge-reviewer-default')).toHaveTextContent(
      'It is reviewed by Opus 5.5, the best of 2 models measured on this prompt.',
    )
    expect(optionRow('claude-opus-5-5')).toHaveTextContent(/The best of 2 models measured on this prompt \(325 probes, /)
  })

  it('says the default is the first offered when nothing is measured', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        model: 'claude-sonnet-5', default_because: 'offered', default_among: 0,
        models: [
          option({ id: 'claude-sonnet-5', label: 'Sonnet 5', is_default: true }),
          option({ id: 'claude-opus-5-5', label: 'Opus 5.5' }),
        ],
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(screen.getByTestId('knowledge-reviewer-default')).toBeInTheDocument())
    expect(screen.getByTestId('knowledge-reviewer-default')).toHaveTextContent(
      'the first this installation offers, since no model is measured here yet',
    )
    expect(optionRow('claude-sonnet-5')).toHaveTextContent(
      'Not measured on this project yet, so it is the first this installation offers.',
    )
  })

  it('says the first offered is the default when what was measured ranks nothing', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        model: 'claude-sonnet-5', default_because: 'offered', default_among: 0,
        models: [
          option({ id: 'claude-sonnet-5', label: 'Sonnet 5', is_default: true, measured: true, probes: 12 }),
          option({ id: 'claude-opus-5-5', label: 'Opus 5.5' }),
        ],
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(screen.getByTestId('knowledge-reviewer-default')).toBeInTheDocument())
    expect(screen.getByTestId('knowledge-reviewer-default')).toHaveTextContent(
      'the first this installation offers, since nothing measured here ranks one model above another',
    )
    expect(screen.getByTestId('knowledge-reviewer-default')).not.toHaveTextContent('no model is measured')
    expect(optionRow('claude-sonnet-5')).toHaveTextContent(
      'Measured on this prompt (12 probes), on nothing that ranks it; it is the first this installation offers.',
    )
  })

  it('a project that chose is not told otherwise — the control', async () => {
    mockedGet.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    expect(screen.queryByTestId('knowledge-reviewer-default')).toBeNull()
  })

  it('says the measurement holds no mark back: marks apply on their own (KC-2.19)', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(screen.getByText(/holds no mark back/)).toBeInTheDocument())
    expect(screen.queryByText(/floor|wait as proposals|makes one wait/)).toBeNull()
  })

  it('says what the second opinion is asked, that a disagreement is held, and what happens with none', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(screen.getByText(/Every verdict that marks an entry/)).toBeInTheDocument())
    expect(screen.getByText(/With none, marks apply on their own/)).toBeInTheDocument()
    expect(screen.getByText(/the mark is held: the journal shows it with the reason, and nobody applies it/)).toBeInTheDocument()
    expect(screen.queryByText(/would hide|proposal for a person/)).toBeNull()
  })

  it('draws a stored choice nobody offers as such, with the server’s reason', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        model: 'claude-opus-4', chosen: true,
        unusable_reason: "the knowledge review model 'claude-opus-4' is not offered on this installation",
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(screen.getByText(/wait until this is changed/)).toBeInTheDocument())
    expect(screen.getByText(/'claude-opus-4' is not offered/)).toBeInTheDocument()
    expect(screen.getByText('No longer offered — choose another')).toBeInTheDocument()
    expect(screen.queryAllByRole('radio', { checked: true })).toHaveLength(0)
  })
})

describe('saving', () => {
  it('stays off until something changes, then sends exactly the model', async () => {
    mockedGet.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    mockedPut.mockResolvedValue({ data: settings({ model: 'claude-sonnet-5', chosen: true }) } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    expect(saveButton()).toBeDisabled()
    fireEvent.click(modelRadio('Sonnet 5'))
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPut).toHaveBeenCalledOnce())
    expect(mockedPut).toHaveBeenCalledWith(`/projects/${PROJECT}/knowledge-review-settings`, {
      model: 'claude-sonnet-5',
    })
    await waitFor(() => expect(saveButton()).toBeDisabled())
    expect(modelRadio('Sonnet 5')).toBeChecked()
  })

  it('a refusal keeps the choice on screen and says why, in the server’s words', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    mockedPut.mockRejectedValue(refused("the knowledge review model 'claude-sonnet-5' is not offered"))
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    fireEvent.click(modelRadio('Sonnet 5'))
    fireEvent.click(saveButton())

    await waitFor(() => expect(screen.getByText(/'claude-sonnet-5' is not offered/)).toBeVisible())
    expect(modelRadio('Sonnet 5')).toBeChecked()
    expect(saveButton()).toBeEnabled()
  })

  it('a reader sees the choice and which grant changes it, not a Save', async () => {
    grants = new Set(['review:view'])
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(modelRadio('Opus 5.5')).toBeChecked())
    expect(screen.queryByRole('button', { name: /save knowledge review/i })).toBeNull()
    expect(screen.getByText(/Changing it needs/)).toBeInTheDocument()
    expect(modelRadio('Sonnet 5')).toBeDisabled()
  })

  it('a read that failed is said, never an empty form', async () => {
    mockedGet.mockRejectedValue(refused('how this project’s knowledge reviewers measured could not be read'))
    renderSection()

    await waitFor(() => expect(screen.getByText(/could not be read/)).toBeInTheDocument())
    expect(screen.queryByRole('radio')).toBeNull()
  })
})

describe('whether, how much and with which second opinion (KC-2.18)', () => {
  it('says what waits, what went to the reviewer today, and that the budget is the default', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(queueLine()).toHaveTextContent('12 entries wait for review.'))
    expect(queueLine()).toHaveTextContent('7 went to the reviewer today')
    expect(queueLine()).toHaveTextContent('143 of 150 (the default) left until 00:00 UTC')
    expect(budgetInput()).toHaveValue('')
    expect(budgetInput()).toHaveAttribute('placeholder', '150 (default)')
    expect(budgetInput()).toBeEnabled()
    expect(noLimitBox()).not.toBeChecked()
  })

  it('shows a project that chose no limit as a choice, not as an empty field', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        daily_budget: null, budget_source: 'unlimited',
        queue: { ...settings().queue, budget_left: null },
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(noLimitBox()).toBeChecked())
    expect(budgetInput()).toHaveValue('')
    expect(budgetInput()).toBeDisabled()
    expect(queueLine()).not.toHaveTextContent(/left until/)
  })

  it('shows a chosen budget in the field, with the box clear', async () => {
    mockedGet.mockResolvedValue({
      data: settings({ daily_budget: 40, budget_source: 'chosen' }),
    } as never)
    renderSection()

    await waitFor(() => expect(budgetInput()).toHaveValue('40'))
    expect(noLimitBox()).not.toBeChecked()
    expect(budgetInput()).toBeEnabled()
  })

  it('says what is left of the budget and when the day starts again', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        daily_budget: 10, budget_source: 'chosen',
        queue: { ...settings().queue, probes_waiting: 4, budget_left: 3 },
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(queueLine()).toHaveTextContent('3 of 10 left until 00:00 UTC'))
    expect(queueLine()).toHaveTextContent('and 4 measurement probes')
  })

  it('says a spent budget is spent and when review starts again', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        daily_budget: 7, budget_source: 'chosen',
        queue: { ...settings().queue, budget_left: 0 },
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(queueLine()).toHaveTextContent('today’s 7 are spent, and the work starts again at 00:00 UTC'))
  })

  it('says what a person asked for is reviewed outside a spent budget, and only that', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        daily_budget: 7, budget_source: 'chosen',
        queue: { ...settings().queue, budget_left: 0, requested: 5 },
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(queueLine()).toHaveTextContent('5 of the entries were asked for'))
    expect(queueLine()).toHaveTextContent('reviewed first, outside the daily budget')
    expect(queueLine()).toHaveTextContent('today’s 7 are spent, and the rest starts again at 00:00 UTC')
  })

  it('says nothing of requests when nobody asked, or the server did not say', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        daily_budget: 7, budget_source: 'chosen',
        queue: { ...settings().queue, budget_left: 0, requested: null },
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(queueLine()).toHaveTextContent('today’s 7 are spent'))
    expect(queueLine()).not.toHaveTextContent(/asked for/)
    expect(queueLine()).toHaveTextContent('the work starts again at 00:00 UTC')
  })

  it('a queue that could not be read is said, never a zero', async () => {
    mockedGet.mockResolvedValue({
      data: settings({
        queue: {
          waiting: null, probes_waiting: null, spent_today: null, probes_today: null, budget_left: null,
          resets_at: '00:00 UTC',
          unknown_reason: 'the queue could not be read: graph-service is restarting', requested: null,
          read_waiting: null, read_window_days: 0,
        },
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(queueLine()).toHaveTextContent(/graph-service is restarting/))
    expect(queueLine()).not.toHaveTextContent(/\b0\b/)
  })

  it('a project that switched its review off says so, with what stays waiting', async () => {
    mockedGet.mockResolvedValue({ data: settings({ enabled: false, chosen: true }) } as never)
    renderSection()

    await waitFor(() => expect(enabledSwitch()).toHaveAttribute('aria-checked', 'false'))
    expect(queueLine()).toHaveTextContent('Switched off. 12 entries wait and stay as they are until it is switched on.')
  })

  it('switching it off sends exactly that', async () => {
    mockedGet.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    mockedPut.mockResolvedValue({ data: settings({ chosen: true, enabled: false }) } as never)
    renderSection()

    await waitFor(() => expect(enabledSwitch()).toHaveAttribute('aria-checked', 'true'))
    expect(saveButton()).toBeDisabled()
    fireEvent.click(enabledSwitch())
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPut).toHaveBeenCalledOnce())
    expect(mockedPut).toHaveBeenCalledWith(`/projects/${PROJECT}/knowledge-review-settings`, { enabled: false })
  })

  it('emptying a chosen budget goes back to the installation’s default', async () => {
    mockedGet.mockResolvedValue({
      data: settings({ chosen: true, daily_budget: 40, budget_source: 'chosen' }),
    } as never)
    mockedPut.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    renderSection()

    await waitFor(() => expect(budgetInput()).toHaveValue('40'))
    fireEvent.change(budgetInput(), { target: { value: '' } })
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPut).toHaveBeenCalledOnce())
    expect(mockedPut).toHaveBeenCalledWith(`/projects/${PROJECT}/knowledge-review-settings`, { daily_budget: 0 })
  })

  it('removing the limit is its own choice, and it is what travels', async () => {
    mockedGet.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    mockedPut.mockResolvedValue({
      data: settings({ chosen: true, daily_budget: null, budget_source: 'unlimited' }),
    } as never)
    renderSection()

    await waitFor(() => expect(noLimitBox()).toBeEnabled())
    fireEvent.click(noLimitBox())
    expect(budgetInput()).toBeDisabled()
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPut).toHaveBeenCalledOnce())
    expect(mockedPut).toHaveBeenCalledWith(`/projects/${PROJECT}/knowledge-review-settings`, { no_limit: true })
  })

  it('clearing the box and naming a number sends the number', async () => {
    mockedGet.mockResolvedValue({
      data: settings({ chosen: true, daily_budget: null, budget_source: 'unlimited' }),
    } as never)
    mockedPut.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    renderSection()

    await waitFor(() => expect(noLimitBox()).toBeChecked())
    fireEvent.click(noLimitBox())
    fireEvent.change(budgetInput(), { target: { value: '25' } })
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPut).toHaveBeenCalledOnce())
    expect(mockedPut).toHaveBeenCalledWith(`/projects/${PROJECT}/knowledge-review-settings`, { daily_budget: 25 })
  })

  it('clearing the box and leaving the field empty goes back to the default', async () => {
    mockedGet.mockResolvedValue({
      data: settings({ chosen: true, daily_budget: null, budget_source: 'unlimited' }),
    } as never)
    mockedPut.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    renderSection()

    await waitFor(() => expect(noLimitBox()).toBeChecked())
    fireEvent.click(noLimitBox())
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPut).toHaveBeenCalledOnce())
    expect(mockedPut).toHaveBeenCalledWith(`/projects/${PROJECT}/knowledge-review-settings`, { daily_budget: 0 })
  })

  it('nothing is sent when neither the number nor the box moved', async () => {
    mockedGet.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    renderSection()

    await waitFor(() => expect(noLimitBox()).toBeEnabled())

    expect(saveButton()).toBeDisabled()
  })

  it.each(['0', '-3', '2.5', 'ten'])('a budget of %s is refused here, with how to stop the review instead', async (typed) => {
    mockedGet.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    renderSection()

    await waitFor(() => expect(budgetInput()).toBeEnabled())
    fireEvent.change(budgetInput(), { target: { value: typed } })

    expect(screen.getByText(/To stop the work, switch it off/)).toBeInTheDocument()
    expect(saveButton()).toBeDisabled()
  })

  it('the second opinion is off unless chosen, and never offers the reviewer itself', async () => {
    mockedGet.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    mockedPut.mockResolvedValue({ data: settings({ chosen: true, second_opinion: 'claude-sonnet-5' }) } as never)
    renderSection()

    await waitFor(() => expect(secondOpinion()).toHaveValue(''))
    const offered = Array.from(secondOpinion().options).map((o) => o.value)
    expect(offered).toEqual(['', 'claude-sonnet-5', 'claude-haiku-4-5-20251001'])
    fireEvent.change(secondOpinion(), { target: { value: 'claude-sonnet-5' } })
    fireEvent.click(saveButton())

    await waitFor(() => expect(mockedPut).toHaveBeenCalledOnce())
    expect(mockedPut).toHaveBeenCalledWith(`/projects/${PROJECT}/knowledge-review-settings`, {
      second_opinion: 'claude-sonnet-5',
    })
  })

  it('a refused save keeps everything the person set and says why', async () => {
    mockedGet.mockResolvedValue({ data: settings({ chosen: true }) } as never)
    mockedPut.mockRejectedValue(refused("the second opinion 'claude-sonnet-5' is of the reviewer's own family"))
    renderSection()

    await waitFor(() => expect(budgetInput()).toBeEnabled())
    fireEvent.change(budgetInput(), { target: { value: '25' } })
    fireEvent.change(secondOpinion(), { target: { value: 'claude-sonnet-5' } })
    fireEvent.click(saveButton())

    await waitFor(() => expect(screen.getByText(/of the reviewer's own family/)).toBeVisible())
    expect(budgetInput()).toHaveValue('25')
    expect(secondOpinion()).toHaveValue('claude-sonnet-5')
    expect(saveButton()).toBeEnabled()
  })
})

describe('the second opinion beside its measured answer (R-KR-51, KR-33)', () => {
  const verdict = () => screen.getByTestId('knowledge-review-second-opinion-measured')
  const withOpus = (over: Partial<KnowledgeReviewModelOption>) =>
    settings({
      models: [
        option({ id: 'claude-sonnet-5', label: 'Sonnet 5' }),
        option({
          id: 'claude-opus-5-5', label: 'Opus 5.5', is_default: true, measured: true, probes: 325,
          measured_at: new Date(Date.now() - 2 * 3_600_000).toISOString(), ...over,
        }),
      ],
    })

  it('says the reviewer needs none, with the counts it was judged by', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(verdict()).toHaveAttribute('data-verdict', 'not-needed'))
    expect(verdict()).toHaveTextContent(
      'Measured on this base: Opus 5.5 marked 0 of 40 statements the code proves true, and 19 of 19 it proves false.',
    )
    expect(verdict()).toHaveTextContent('Five or fewer wrong marks in a hundred, so a second opinion is not needed.')
  })

  it('says one is needed when graph-service said so', async () => {
    mockedGet.mockResolvedValue({
      data: withOpus({
        second_opinion_needed: true, fixture_holds: 40, fixture_wrong: 3, fixture_outdated: 19,
        fixture_outdated_marked: 18, fixture_control: true,
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(verdict()).toHaveAttribute('data-verdict', 'needed'))
    expect(verdict()).toHaveTextContent('Opus 5.5 marked 3 of 40 statements the code proves true, and 18 of 19 it proves false.')
    expect(verdict()).toHaveTextContent('More than five wrong marks in a hundred, so a second opinion is needed.')
  })

  it('never reads an unjudged share as a verdict, and says why graph-service did not judge it', async () => {
    const why = 'the reviewer marked 5 of 19 declarations the code disproves — it does not read the statements'
    mockedGet.mockResolvedValue({
      data: withOpus({
        second_opinion_needed: null, code_task_not_judged: why, fixture_holds: 40, fixture_wrong: 3,
        fixture_outdated: 19, fixture_outdated_marked: 5, fixture_control: false,
      }),
    } as never)
    renderSection()

    await waitFor(() => expect(verdict()).toHaveAttribute('data-verdict', 'not-judged'))
    expect(verdict()).toHaveTextContent(`Not judged on this base: ${why}.`)
    expect(verdict()).not.toHaveTextContent(/is needed|not needed/)
  })

  it('says too few answers are not a verdict', async () => {
    mockedGet.mockResolvedValue({
      data: withOpus({ second_opinion_needed: null, fixture_holds: 12, fixture_outdated: 6, fixture_outdated_marked: 6 }),
    } as never)
    renderSection()

    await waitFor(() => expect(verdict()).toHaveAttribute('data-verdict', 'unmeasured'))
    expect(verdict()).toHaveTextContent(
      'Not measured yet: Opus 5.5 answered 12 statements the code proves, fewer than the 30 a verdict needs.',
    )
    expect(verdict()).not.toHaveTextContent(/is needed|not needed/)
  })

  it('follows the model chosen in the form, and says a model nobody measured is not judged', async () => {
    mockedGet.mockResolvedValue({ data: settings() } as never)
    renderSection()

    await waitFor(() => expect(verdict()).toHaveAttribute('data-verdict', 'not-needed'))
    fireEvent.click(modelRadio('Sonnet 5'))

    expect(verdict()).toHaveAttribute('data-verdict', 'unmeasured')
    expect(verdict()).toHaveTextContent('Not measured yet: no finished set judges Sonnet 5 on this prompt.')
  })
})
