import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactElement } from 'react'
import { ToolStatsTab } from './ToolStatsTab'

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn() },
}))

const { apiClient } = await import('@/lib/api-client')

function wrap(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

/** The kinds a tool-usage request asked for, read off the URL the panel built. */
function kindsAsked(url: string): string[] {
  return new URL(url, 'http://x').searchParams.getAll('run_kinds')
}

// The per-kind counts are the server's, NOT narrowed by the selection — so they are the same in
// every answer below, whatever was asked.
const RUN_KIND_COUNTS = [
  { run_kind: 'job', calls: 23_110 },
  { run_kind: 'interactive', calls: 900 },
  { run_kind: 'chat', calls: 40 },
  { run_kind: 'not_recorded', calls: 15_000 },
]

function serve() {
  vi.mocked(apiClient.get).mockImplementation(async (url: string) => {
    if (url.startsWith('/telemetry/tool-usage')) {
      const kinds = kindsAsked(url)
      const people = kinds.includes('interactive')
      return {
        data: {
          tools: [
            {
              tool_name: 'list_knowledge',
              call_count: people ? 940 : 39_050,
              last_called_at: '2026-10-21T10:00:00Z',
              measured_count: 0,
            },
          ],
          window_days: 30,
          followup_pairs: [],
          followups_included: kinds.length === 0,
          followups_withheld_because: kinds.length === 0 ? '' : 'run_kind',
          unattributed_calls: people ? 3 : 3_080,
          total_calls: people ? 940 : 39_050,
          dropped_events: 0,
          run_kind_counts: RUN_KIND_COUNTS,
          unattributed_by_cause: people
            ? [
                { session_source: 'none', run_kind: 'interactive', calls: 2 },
                { session_source: 'absent', run_kind: 'chat', calls: 1 },
              ]
            : [{ session_source: 'not_recorded', run_kind: 'not_recorded', calls: 3_080 }],
        },
      } as never
    }
    if (url.startsWith('/telemetry/sessions')) {
      return { data: { sessions: [], pagination: { total: 0, page: 1, page_size: 50 } } } as never
    }
    return { data: { delivered: 0, missed: 0, window_days: 30, measured: true } } as never
  })
}

function toolUsageUrls(): string[] {
  return vi
    .mocked(apiClient.get)
    .mock.calls.map((call) => String(call[0]))
    .filter((url) => url.startsWith('/telemetry/tool-usage'))
}

describe('Tool Stats — who ran the calls', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    serve()
  })

  it('asks for every call first, and for the group\'s kinds once a chip is picked', async () => {
    wrap(<ToolStatsTab />)
    await waitFor(() => expect(screen.getByTestId('run-kind-people')).toHaveTextContent('940'))
    expect(toolUsageUrls().every((url) => kindsAsked(url).length === 0)).toBe(true)

    fireEvent.click(screen.getByTestId('run-kind-people'))

    await waitFor(() =>
      expect(toolUsageUrls().some((url) => kindsAsked(url).join() === 'interactive,chat,task')).toBe(true),
    )
    expect(screen.getByTestId('run-kind-people')).toHaveAttribute('aria-pressed', 'true')
  })

  it('keeps every chip\'s own number while another is selected', async () => {
    wrap(<ToolStatsTab />)
    await waitFor(() => expect(screen.getByTestId('run-kind-jobs')).toHaveTextContent('23,110'))

    fireEvent.click(screen.getByTestId('run-kind-people'))
    await waitFor(() =>
      expect(screen.getByTestId('unattributed-causes')).toHaveTextContent(/SessionStart marker/),
    )

    expect(screen.getByTestId('run-kind-jobs')).toHaveTextContent('23,110')
    expect(screen.getByTestId('run-kind-all')).toHaveTextContent('39,050')
  })

  it('keeps a selected group on screen at zero, with a way back', async () => {
    wrap(<ToolStatsTab />)
    await waitFor(() => expect(screen.getByTestId('run-kind-smoke')).toHaveTextContent('0'))
    // Smoke holds nothing in this window: the panel says so and offers all calls.
    vi.mocked(apiClient.get).mockImplementation(async (url: string) => {
      if (url.startsWith('/telemetry/tool-usage')) {
        return {
          data: {
            tools: [{ tool_name: 'list_knowledge', call_count: 0, last_called_at: '' }],
            window_days: 30,
            followup_pairs: [],
            followups_included: false,
            followups_withheld_because: 'run_kind',
            unattributed_calls: 0,
            total_calls: 0,
            dropped_events: 0,
            run_kind_counts: RUN_KIND_COUNTS,
            unattributed_by_cause: [],
          },
        } as never
      }
      return { data: { sessions: [], delivered: 0, missed: 0, window_days: 30 } } as never
    })

    fireEvent.click(screen.getByTestId('run-kind-smoke'))

    await waitFor(() => expect(screen.getByTestId('run-filter-empty')).toBeInTheDocument())
    expect(screen.getByTestId('run-kind-smoke')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('followups-withheld')).toHaveTextContent(/under All only/)
    // The empty table says why it is empty: no calls of this kind — not "fingerprints start later".
    expect(screen.getByTestId('no-measured-answers')).toHaveTextContent('No measured answers from smoke')

    fireEvent.click(within(screen.getByTestId('run-filter-empty')).getByRole('button'))
    await waitFor(() =>
      expect(screen.getByTestId('run-kind-all')).toHaveAttribute('aria-pressed', 'true'),
    )
  })

  it('draws its rule around exactly the two panels it filters', async () => {
    wrap(<ToolStatsTab />)
    await waitFor(() => expect(screen.getByTestId('run-kind-filter')).toBeInTheDocument())

    const governed = screen.getByRole('region', { name: 'Calls by who ran them' })
    expect(within(governed).getByTestId('tool-usage-panel')).toBeInTheDocument()
    expect(within(governed).getByTestId('response-quality-panel')).toBeInTheDocument()
    // Active sessions and checkpoint delivery come from reads with no kind of run.
    expect(within(governed).queryByTestId('checkpoint-delivery-panel')).toBeNull()
    expect(screen.getByTestId('checkpoint-delivery-panel')).toBeInTheDocument()
  })
})
