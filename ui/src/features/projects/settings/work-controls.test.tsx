import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { AgentWorkQueue } from './api/use-knowledge-review-settings'
import { DailyBudgetField, WorkQueueLine } from './work-controls'
import type { WorkUnit } from './work-budget'

/**
 * The two pieces every agent-work setting shares (KC-2.18), read on their own rather than through a
 * page: the line that says what waits and what today's budget went on, and the field that sets it.
 *
 * What they must not get wrong, and what each assertion below is the input for: a budget nobody
 * chose drawn as though somebody had (KR-6 — the whole point of the third state is that a reader
 * deciding whether to raise the number can tell); "no limit" and "the installation's default" drawn
 * the same way, which is the state the two were in until KR-6; and ticket distillation, which has
 * no default of its own, growing a control it has no producer for.
 */

const ENTRIES: WorkUnit = { one: 'entry', many: 'entries' }

function queue(over: Partial<AgentWorkQueue> = {}): AgentWorkQueue {
  return {
    waiting: 12,
    probes_waiting: 0,
    spent_today: 7,
    probes_today: null,
    budget_left: 143,
    resets_at: '00:00 UTC',
    unknown_reason: '',
    requested: 0,
    read_waiting: 0,
    read_window_days: 14,
    ...over,
  }
}

function line(over: Partial<Parameters<typeof WorkQueueLine>[0]> = {}) {
  render(
    <WorkQueueLine
      queue={queue()}
      enabled
      dailyBudget={150}
      unit={ENTRIES}
      waitsFor="review"
      handedTo="the reviewer"
      {...over}
    />,
  )
  return screen.getByTestId('work-queue')
}

function field(over: Partial<Parameters<typeof DailyBudgetField>[0]> = {}) {
  render(
    <DailyBudgetField
      id="budget"
      label="Entries a day"
      testId="budget"
      value=""
      problem=""
      resetsAt="00:00 UTC"
      unit={ENTRIES}
      disabled={false}
      onChange={() => undefined}
      {...over}
    />,
  )
  return screen.getByTestId('budget') as HTMLInputElement
}

describe('the queue line says whose budget it is', () => {
  it('names the installation’s number as the default', () => {
    expect(line({ isDefault: true })).toHaveTextContent('143 of 150 (the default) left until 00:00 UTC')
  })

  it('says nothing extra about a budget the project chose', () => {
    const drawn = line()

    expect(drawn).toHaveTextContent('143 of 150 left until 00:00 UTC')
    expect(drawn).not.toHaveTextContent('default')
  })

  it('names the default on a budget that is spent, where the number is all a reader has', () => {
    expect(line({ isDefault: true, queue: queue({ budget_left: 0 }) })).toHaveTextContent(
      'today’s 150 (the default) are spent, and the work starts again at 00:00 UTC',
    )
  })

  it('says what share of today went to the measurement (KR-18)', () => {
    expect(line({ queue: queue({ spent_today: 12, probes_today: 5 }) })).toHaveTextContent(
      '12 went to the reviewer today, 5 of them measurement probes',
    )
  })

  it('says nothing about a budget when there is none', () => {
    const drawn = line({ dailyBudget: null, queue: queue({ budget_left: null }) })

    expect(drawn).toHaveTextContent('7 went to the reviewer today')
    expect(drawn).not.toHaveTextContent(/left until/)
  })
})

describe('the queue line says what goes first because agents read it (KR-9)', () => {
  it('counts what agents were shown lately, over the days the server named', () => {
    expect(line({ queue: queue({ read_waiting: 4, read_window_days: 14 }) })).toHaveTextContent(
      '4 of them were shown to agents in full in the last 14 days — reviewed first.',
    )
  })

  it('puts them after what a person asked for', () => {
    expect(line({ queue: queue({ requested: 2, read_waiting: 1, read_window_days: 7 }) })).toHaveTextContent(
      'reviewed first, outside the daily budget. 1 of them was shown to agents in full in the last 7 days — reviewed next.',
    )
  })

  it('claims nothing read while no sweep has said over which days', () => {
    // Weights an older sweep wrote were lifetime counts of every delivery, not what was shown whole.
    const drawn = line({ queue: queue({ read_waiting: 167, read_window_days: 0 }) })

    expect(drawn).not.toHaveTextContent('shown to agents')
    expect(drawn).toHaveTextContent('12 entries wait for review.')
  })

  it('says what the count cannot see where it is read', () => {
    line({ queue: queue({ read_waiting: 3 }) })

    expect(screen.getByText(/shown to agents in full/).closest('[title]')).toHaveAttribute(
      'title', expect.stringMatching(/through MCP tools only are not counted/),
    )
  })

  it('says nothing when nothing waiting was read, or the queue weighs nothing', () => {
    expect(line({ queue: queue({ read_waiting: 0 }) })).not.toHaveTextContent('shown to agents')
    cleanup()
    expect(line({ queue: queue({ read_waiting: null }) })).not.toHaveTextContent('shown to agents')
  })
})

describe('the queue line says what waits and what went today by kind, as panel 07 does (KR-27)', () => {
  const byKind = {
    waiting: 995,
    waiting_code: 302,
    waiting_pairs: 693,
    probes_waiting: 4,
    spent_today: 500,
    taken_today_code: 1,
    taken_today_pairs: 495,
    probes_today: 4,
  }

  it('says what waits by kind', () => {
    expect(line({ queue: queue(byKind) })).toHaveTextContent(
      '995 entries wait for review: 302 code tasks, 693 pairs, and 4 measurement probes.',
    )
  })

  it('says where today went by kind, with what is left of the budget after it', () => {
    expect(line({ queue: queue(byKind) })).toHaveTextContent(
      "Of today's budget, 500 went to the reviewer: 1 code task, 495 pairs and 4 measurement probes; 143 of 150 left until 00:00 UTC.",
    )
  })

  it('says when the budget is spent the same way', () => {
    expect(line({ queue: queue({ ...byKind, budget_left: 0 }) })).toHaveTextContent(
      "4 measurement probes; today’s 150 are spent, and the work starts again at 00:00 UTC.",
    )
  })

  it('keeps what was asked for and what agents read between the two sentences', () => {
    expect(line({ queue: queue({ ...byKind, requested: 2, read_waiting: 1, read_window_days: 7 }) })).toHaveTextContent(
      "4 measurement probes. 2 of the entries were asked for — reviewed first, outside the daily budget. 1 of them was shown to agents in full in the last 7 days — reviewed next. Of today's budget",
    )
  })

  it('counts one of a kind in the singular', () => {
    expect(
      line({ queue: queue({ waiting: 1, waiting_code: 1, waiting_pairs: 0, probes_waiting: 1 }) }),
    ).toHaveTextContent('1 entry waits for review: 1 code task, 0 pairs, and 1 measurement probe.')
  })

  it('says what the kinds are where they are read', () => {
    line({ queue: queue(byKind) })

    expect(screen.getByText(/wait for review:/).closest('[title]')).toHaveAttribute(
      'title', expect.stringMatching(/A code task asks whether an entry still holds against its code/),
    )
  })

  it('draws no zeros for a server older than the counts', () => {
    // Absent from the answer: a gateway older than the fields does not send the keys at all.
    const drawn = line({ queue: queue({ spent_today: 7, probes_today: 2 }) })

    expect(drawn).toHaveTextContent('12 entries wait for review.')
    expect(drawn).toHaveTextContent('7 went to the reviewer today, 2 of them measurement probes')
    expect(drawn).not.toHaveTextContent('code task')
    expect(drawn).not.toHaveTextContent('pairs')
  })

  it('draws no zeros when the counts are null, as for a queue with no such kinds', () => {
    const drawn = line({
      queue: queue({ waiting_code: null, waiting_pairs: null, taken_today_code: null, taken_today_pairs: null }),
    })

    expect(drawn).toHaveTextContent('12 entries wait for review.')
    expect(drawn).toHaveTextContent('7 went to the reviewer today')
    expect(drawn).not.toHaveTextContent('code task')
  })

  it('does not split on half an answer', () => {
    const drawn = line({ queue: queue({ waiting_code: 12, waiting_pairs: null, taken_today_code: 7 }) })

    expect(drawn).toHaveTextContent('12 entries wait for review.')
    expect(drawn).toHaveTextContent('7 went to the reviewer today')
    expect(drawn).not.toHaveTextContent('code task')
  })

  it('has nothing to split when nothing waits and nothing went', () => {
    const drawn = line({
      queue: queue({
        waiting: 0, waiting_code: 0, waiting_pairs: 0, probes_waiting: 0,
        spent_today: 0, taken_today_code: 0, taken_today_pairs: 0, probes_today: 0,
      }),
    })

    expect(drawn).toHaveTextContent('0 entries wait for review.')
    expect(drawn).toHaveTextContent('0 went to the reviewer today')
    expect(drawn).not.toHaveTextContent('code task')
  })

  it('says probes wait when no request does', () => {
    expect(
      line({ queue: queue({ waiting: 0, waiting_code: 0, waiting_pairs: 0, probes_waiting: 4 }) }),
    ).toHaveTextContent('0 entries wait for review: 0 code tasks, 0 pairs, and 4 measurement probes.')
  })
})

describe('the budget field', () => {
  it('names the installation’s number in the placeholder, so an empty field is not a blank', () => {
    expect(field({ defaultBudget: 150 })).toHaveAttribute('placeholder', '150 (default)')
    expect(screen.getByText(/Empty — the installation’s own 150/)).toBeInTheDocument()
  })

  it('offers no limit as a choice of its own, and the choice empties the field', () => {
    const input = field({
      value: '40', defaultBudget: 150, noLimit: { checked: true, onChange: () => undefined },
    })

    expect(screen.getByTestId('budget-no-limit')).toBeChecked()
    expect(input).toHaveValue('')
    expect(input).toBeDisabled()
    // The placeholder says what an empty field means, and with no limit that is not the default.
    expect(input).toHaveAttribute('placeholder', 'No limit')
  })

  it('hands the choice back when the box is clicked', () => {
    const onChange = vi.fn()
    field({ defaultBudget: 150, noLimit: { checked: false, onChange } })

    fireEvent.click(screen.getByTestId('budget-no-limit'))

    expect(onChange).toHaveBeenCalledWith(true)
  })

  it('keeps the two-state field for work with no default of its own', () => {
    const input = field()

    expect(input).toHaveAttribute('placeholder', 'No limit')
    expect(screen.queryByTestId('budget-no-limit')).toBeNull()
    expect(screen.getByText(/Empty is no limit/)).toBeInTheDocument()
  })

  it('a refused number replaces the help line rather than sitting beside it', () => {
    field({ defaultBudget: 150, problem: 'A daily budget is a whole number of entries, 1 or more.' })

    expect(screen.getByText(/1 or more/)).toBeInTheDocument()
    expect(screen.queryByText(/the installation’s own/)).toBeNull()
  })
})
