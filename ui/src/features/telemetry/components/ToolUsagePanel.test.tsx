/**
 * The unattributed share, which is the panel's guard against its own numbers
 * quietly becoming meaningless.
 *
 * Attribution rests entirely on whoever spawns the MCP client naming the run:
 * protocol revision 2026-07-28 made every request self-contained, so the
 * transport carries no session. When a spawner stops setting the header nothing
 * fails — the page keeps answering, about work that belongs to nobody. That
 * happened on 2026-08-18 (every call unattributed, found a week later by a
 * person looking at a screen), which is why the share is shown even at zero:
 * "none unattributed" and "never measured" must not look the same.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ToolUsagePanel } from './ToolUsagePanel'

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn() },
}))

const { apiClient } = await import('@/lib/api-client')

function wrap(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

function respond(over: Record<string, unknown> = {}) {
  vi.mocked(apiClient.get).mockResolvedValue({
    data: {
      tools: [
        { tool_name: 'search_code', call_count: 8, last_called_at: '2026-08-18T10:00:00Z' },
      ],
      window_days: 30,
      unattributed_calls: 0,
      total_calls: 8,
      dropped_events: 0,
      ...over,
    },
  } as never)
}

describe('ToolUsagePanel — who the calls belong to', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('names the share when calls belong to nobody', async () => {
    respond({ unattributed_calls: 6, total_calls: 8 })
    wrap(<ToolUsagePanel />)

    await waitFor(() =>
      expect(screen.getByTestId('unattributed-calls-badge')).toHaveTextContent('6'))
    expect(screen.getByTestId('unattributed-calls-badge')).toHaveTextContent('75%')
    expect(screen.getByTestId('unattributed-calls-hint')).toHaveTextContent(
      /name no session/i,
    )
  })

  it('still shows the measure when everything is attributed', async () => {
    // Zero must be VISIBLE. A panel that hides the counter at zero cannot be
    // told apart from one where the measurement was never wired.
    respond({ unattributed_calls: 0, total_calls: 8 })
    wrap(<ToolUsagePanel />)

    await waitFor(() =>
      expect(screen.getByTestId('unattributed-calls-badge')).toHaveTextContent('0'))
    expect(screen.queryByTestId('unattributed-calls-hint')).not.toBeInTheDocument()
  })

  it('does not divide by an empty window', async () => {
    respond({ unattributed_calls: 0, total_calls: 0, tools: [] })
    wrap(<ToolUsagePanel />)

    await waitFor(() =>
      expect(screen.getByTestId('unattributed-calls-badge')).toBeInTheDocument())
    expect(screen.getByTestId('unattributed-calls-badge')).not.toHaveTextContent('NaN')
  })
})

describe('ToolUsagePanel — what never arrived (AF-94)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('says how many calls the producer had to throw away', async () => {
    respond({ dropped_events: 41, total_calls: 8 })
    wrap(<ToolUsagePanel />)

    await waitFor(() =>
      expect(screen.getByTestId('dropped-events-badge')).toHaveTextContent('41'))
    expect(screen.getByTestId('dropped-events-hint')).toHaveTextContent(
      /never reached telemetry/i,
    )
  })

  it('stays out of the way when nothing was lost', async () => {
    // The control case, and the reason this is not rendered at zero like the
    // unattributed share: gaps are exceptional, and a permanent "0 lost" badge is
    // one the eye learns to skip — which is how the number would be missed on the
    // day it finally moved.
    respond({ dropped_events: 0 })
    wrap(<ToolUsagePanel />)

    await waitFor(() => expect(screen.getByTestId('tool-usage-panel')).toBeInTheDocument())
    expect(screen.queryByTestId('dropped-events-badge')).toBeNull()
    expect(screen.queryByTestId('dropped-events-hint')).toBeNull()
  })
})

describe('ToolUsagePanel — which clock stamped the hook events (AF-194)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('reports the receipt share over what was ASKED, never over the total', async () => {
    // The live shape the day this shipped: most rows predate the columns. A
    // denominator of client+receipt+unstamped would call a healthy install stale,
    // which is the whole reason the three counts travel separately.
    respond({
      hook_events_client_clock: 5231,
      hook_events_receipt_clock: 1,
      hook_events_unstamped_clock: 9617,
    })
    wrap(<ToolUsagePanel />)

    const hint = await screen.findByTestId('receipt-clock-hint')
    expect(hint).toHaveTextContent('1 of 5232 hook events')
    expect(hint).not.toHaveTextContent('14849')
    expect(hint).not.toHaveTextContent('14850')
    expect(hint).toHaveTextContent(/install-hooks\.sh/)
    // Plural on both halves when more than one hook is stale — the singular branch
    // is exercised by its own case below, and a shared branch would hide either.
    expect(hint).toHaveTextContent('with no clock of its own')
  })

  it('states the unstamped rows as coverage, not as a quieter kind of receipt', async () => {
    respond({
      hook_events_client_clock: 5231,
      hook_events_receipt_clock: 1,
      hook_events_unstamped_clock: 9617,
    })
    wrap(<ToolUsagePanel />)

    const hint = await screen.findByTestId('unstamped-clock-hint')
    expect(hint).toHaveTextContent('9617 hook events in this window predate')
    expect(hint).toHaveTextContent('covers the 5,232 that were asked')
  })

  it('says there is no share to report when nothing in the window was asked', async () => {
    // Absent is not zero: with every row predating the columns there is no
    // measurement to express as a rate, and "0%" would be a claim nobody made.
    respond({
      hook_events_client_clock: 0,
      hook_events_receipt_clock: 0,
      hook_events_unstamped_clock: 400,
    })
    wrap(<ToolUsagePanel />)

    const hint = await screen.findByTestId('unstamped-clock-hint')
    expect(hint).toHaveTextContent('no share to report')
    expect(screen.queryByTestId('receipt-clock-hint')).toBeNull()
  })

  it('stays silent on a fully stamped install, and that is the healthy reading', async () => {
    // The control. `receipt` exists to be zero; a permanent "0 stale hooks" line
    // is one the eye learns to skip, which is how it would be missed the day it
    // finally moved. The `client` count alone renders nothing.
    respond({
      hook_events_client_clock: 5231,
      hook_events_receipt_clock: 0,
      hook_events_unstamped_clock: 0,
    })
    wrap(<ToolUsagePanel />)

    await waitFor(() => expect(screen.getByTestId('tool-usage-panel')).toBeInTheDocument())
    expect(screen.queryByTestId('receipt-clock-hint')).toBeNull()
    expect(screen.queryByTestId('unstamped-clock-hint')).toBeNull()
  })

  it('singularises both lines when there is exactly one event of a kind', async () => {
    respond({
      hook_events_client_clock: 0,
      hook_events_receipt_clock: 1,
      hook_events_unstamped_clock: 1,
    })
    wrap(<ToolUsagePanel />)

    const hint = await screen.findByTestId('receipt-clock-hint')
    expect(hint).toHaveTextContent(
      '1 of 1 hook event arrived with no clock of its own, so its event time is our '
      + 'receipt time.',
    )
    // The cause is named by the senders, not asserted: until 2026-10-21 this line said "That
    // hook predates the change", and every such event of that window was the smoke leg's.
    expect(hint).not.toHaveTextContent(/predates the change/)
    // Grammar is not decoration here: a line about instrument health that reads
    // as broken English invites the reader to discount the number in it.
    expect(screen.getByTestId('unstamped-clock-hint')).toHaveTextContent(
      '1 hook event in this window predates the clock columns, so nobody ever asked '
      + 'which clock stamped it.',
    )
  })
})

describe('ToolUsagePanel — every called tool can be read, not only counted', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('reveals the tools past the first fifteen', async () => {
    respond({
      tools: Array.from({ length: 17 }, (_, i) => ({
        tool_name: `tool_${String(i).padStart(2, '0')}`,
        call_count: 100 - i,
        last_called_at: '2026-09-29T08:00:00Z',
      })),
      total_calls: 1564,
    })
    wrap(<ToolUsagePanel />)

    await waitFor(() => expect(screen.getByText('Showing 15 of 17')).toBeInTheDocument())
    expect(screen.queryByText('tool_16')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Show 2 more/ }))

    expect(screen.getByText('tool_16')).toBeInTheDocument()
  })
})

describe('ToolUsagePanel — who sent hook events with no clock', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('names the sessions instead of asserting that the hooks are old', async () => {
    // 2026-10-21: all 213 receipt-stamped events were the smoke leg's, and the panel told people
    // to reinstall their hooks. The ids say who sent them; both possible causes are named.
    respond({
      hook_events_client_clock: 5231,
      hook_events_receipt_clock: 213,
      receipt_clock_sessions: [
        { session_id: 'smoke-feed-1a2b', events: 14 },
        { session_id: 'smoke-feed-3c4d', events: 14 },
      ],
      receipt_clock_session_count: 16,
    })
    wrap(<ToolUsagePanel />)

    const hint = await screen.findByTestId('receipt-clock-hint')
    expect(hint).toHaveTextContent('Sent by 16 sessions')
    expect(screen.getByTestId('receipt-clock-sessions')).toHaveTextContent('smoke-feed-1a2b')
    expect(screen.getByTestId('receipt-clock-sessions')).toHaveTextContent('and 14 more')
    expect(hint).toHaveTextContent(/install-hooks\.sh/)
    expect(hint).toHaveTextContent(/occurred_at_ms/)
    expect(hint).not.toHaveTextContent(/predate/)
  })
})
