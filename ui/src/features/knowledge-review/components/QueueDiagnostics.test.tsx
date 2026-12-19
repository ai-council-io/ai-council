import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { ReviewQueueDiagnostics, ReviewQueueFlow, ReviewQueueStock } from '../lib/queue-diagnostics'
import { QueueDiagnostics } from './QueueDiagnostics'

const emptyFlow: ReviewQueueFlow = {
  created: null, reopened: null, closed_without_model: null, answered: null, other_exits: null,
  recorded_net_change: null, within_budget: null, owner_takes: null, unknown_exit_dates: 0,
}

const emptyStock: ReviewQueueStock = {
  pending: 0, leased: 0, ready: 0, deferred: 0, due_to_close: 0, held: 0, owner_requested: 0,
  waiting_for_worker: 0, waiting_for_retry: 0, unknown_dates: 0, shown_waiting_over_72_h: 0,
  oldest_ready_age_s: null, quiet: 0, earliest_eligible_at: null,
}

function observations(): ReviewQueueDiagnostics {
  return {
    as_of: '2026-12-15T02:00:00+00:00',
    unique_entries: 2,
    today_spent: 100,
    account_hold_until: null,
    worker_unreached_at: null,
    stock: {
      pair: { ...emptyStock, pending: 2863, ready: 2862, quiet: 1, deferred: 1,
        earliest_eligible_at: '2026-12-11T00:00:00+00:00', oldest_ready_age_s: 352800, shown_waiting_over_72_h: 2862 },
      code_change: { ...emptyStock, pending: 879, ready: 879 },
      probe: emptyStock,
    },
    days: [{
      date_utc: '2026-12-14', partial: false, observed_at: null, observed_open: null,
      by_kind: { pair: emptyFlow, code_change: emptyFlow, probe: emptyFlow },
    }, {
      date_utc: '2026-12-15', partial: true, observed_at: '2026-12-15T00:00:00+00:00', observed_open: 3742,
      by_kind: {
        pair: { ...emptyFlow, created: 1, recorded_net_change: 1 },
        code_change: { ...emptyFlow, within_budget: 57 },
        probe: { ...emptyFlow, within_budget: 43, answered: 43 },
      },
    }],
    last_answer_in_window: { probe: '2026-12-15T01:00:00+00:00' },
    last_take_in_window: { probe: '2026-12-15T01:00:00+00:00', code_change: '2026-12-15T01:00:00+00:00' },
    balance: { baseline_at: '2026-12-15T00:00:00+00:00', baseline_open: 3742,
      observed_change: 0, recorded_change: 1, residual: -1 },
  }
}

describe('QueueDiagnostics', () => {
  it('distinguishes requests, entries, a missed exit and the spent budget', () => {
    render(<QueueDiagnostics report={observations()} controls={{ enabled: true, daily_budget: 100 }} />)
    expect(screen.getByText('3,742 requests')).toBeInTheDocument()
    expect(screen.getByText(/2,863 pairs, 879 code requests. 2 unique knowledge entries/)).toBeInTheDocument()
    expect(screen.getByText(/Daily limit 100. 57 code, 0 pairs, 43 probes/)).toBeInTheDocument()
    expect(screen.getByTestId('review-queue-balance')).toHaveTextContent('Unexplained difference -1')
    expect(screen.getByText(/No ordinary pair take recorded for 1 d 2 h/)).toBeInTheDocument()
    expect(screen.getByText(/1 request is still in the quiet window/)).toBeInTheDocument()
    expect(screen.getByText(/Daily budget spent/)).toBeInTheDocument()
    expect(screen.queryByText(/could not reach a worker/)).toBeNull()
  })

  it('shows the age and one chosen UTC day, keeping an empty event window unknown', () => {
    render(<QueueDiagnostics report={observations()} />)
    fireEvent.click(screen.getByText('Queue details'))
    const pair = screen.getByRole('heading', { name: 'Ordinary pairs' }).closest('section')!
    expect(within(pair).getByText('4 d 2 h')).toBeInTheDocument()
    expect(within(pair).getByText('Shown and waiting over 72 h').nextElementSibling).toHaveTextContent('2,862')
    fireEvent.change(screen.getByLabelText('UTC day'), { target: { value: '2026-12-14' } })
    expect(screen.getByTitle('No independent count was recorded on this UTC day.')).toHaveTextContent('—')
    expect(within(pair).getAllByTitle('No dated event was recorded in this window.').length).toBeGreaterThan(0)
    expect(screen.getByText('Project settings were unavailable.', { exact: false })).toBeInTheDocument()
  })

  it('distinguishes the review switch from a recorded attempt and an active account hold', () => {
    const report = { ...observations(), worker_unreached_at: '2026-12-15T01:15:00+00:00' }
    const { rerender } = render(<QueueDiagnostics report={report} controls={{ enabled: false, daily_budget: 100 }} />)
    expect(screen.getByText(/switched off in project settings/)).toBeInTheDocument()
    expect(screen.queryByText(/could not reach a worker/)).toBeNull()
    rerender(<QueueDiagnostics report={report} controls={{ enabled: true, daily_budget: 150 }} />)
    expect(screen.getByText(/could not reach a worker/)).toBeInTheDocument()
    rerender(<QueueDiagnostics report={{ ...report, account_hold_until: '2026-12-15T03:00:00+00:00' }} />)
    expect(screen.getByText(/Reviewer account on hold until/)).toBeInTheDocument()
    expect(screen.queryByText(/could not reach a worker/)).toBeNull()
  })

  it('shows the reason ready calibration is waiting while the daily budget still has room', () => {
    const report = { ...observations(), today_spent: 80,
      probe_share: { daily_budget: 100, allowance: 20, exhausted_while_competing: true } }
    const { rerender } = render(<QueueDiagnostics report={report} controls={{ enabled: true, daily_budget: 100 }} />)
    expect(screen.getByText(/Calibration allowance during competition is 20/i)).toBeInTheDocument()
    rerender(<QueueDiagnostics report={report} controls={{ enabled: true, daily_budget: 150 }} />)
    expect(screen.queryByText(/calibration allowance during competition/i)).toBeNull()
  })
})
