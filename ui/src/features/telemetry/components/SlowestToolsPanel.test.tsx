/**
 * The coverage figure on this panel qualifies an ABSENCE, not a number (AF-371).
 *
 * Tools are listed only from five calls up, so a tool that lost four calls falls
 * under the floor and DISAPPEARS from the answer: the reader sees "these are the
 * slowest" with the slow one simply gone. A vanished row cannot carry its own
 * marker, which is why the figure belongs to the panel — and why an empty list
 * under a known gap must not stay silent, since silence there reports inability
 * as "no slow tools".
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { SlowestToolsPanel } from './SlowestToolsPanel'

vi.mock('../api/telemetryApi', () => ({
  getSlowestTools: vi.fn(),
}))

const { getSlowestTools } = await import('../api/telemetryApi')

function wrap(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

const ONE_TOOL = [{ tool_name: 'search_code', latency_p95_ms: 2400, call_count: 42 }]

function respond(over: Record<string, unknown> = {}) {
  vi.mocked(getSlowestTools).mockResolvedValue({
    tools: ONE_TOOL,
    window_hours: 24,
    dropped_events: 0,
    ...over,
  } as Awaited<ReturnType<typeof getSlowestTools>>)
}

describe('SlowestToolsPanel coverage figure', () => {
  beforeEach(() => vi.clearAllMocks())

  it('shows how many events were lost, and says what that costs the list', async () => {
    respond({ dropped_events: 146 })
    wrap(<SlowestToolsPanel />)

    expect(await screen.findByTestId('slowest-dropped-badge')).toHaveTextContent('146 lost')
    expect(screen.getByTestId('slowest-dropped-hint')).toHaveTextContent(
      /missing from this list entirely/i,
    )
  })

  it('CONTROL: a clean window carries neither badge nor hint', async () => {
    // Without this the panel could simply always warn, which would be the same
    // defect pointing the other way — a permanent notice is one the eye skips.
    respond({ dropped_events: 0 })
    wrap(<SlowestToolsPanel />)

    expect(await screen.findByText('search_code')).toBeInTheDocument()
    expect(screen.queryByTestId('slowest-dropped-badge')).not.toBeInTheDocument()
    expect(screen.queryByTestId('slowest-dropped-hint')).not.toBeInTheDocument()
  })

  it('an EMPTY list under a gap still speaks — silence would report inability as health', async () => {
    respond({ tools: [], dropped_events: 9 })
    wrap(<SlowestToolsPanel />)

    expect(await screen.findByTestId('slowest-dropped-badge')).toHaveTextContent('9 lost')
  })

  it('CONTROL: an empty list with nothing lost stays silent, as before', async () => {
    respond({ tools: [], dropped_events: 0 })
    const { container } = wrap(<SlowestToolsPanel />)

    await waitFor(() => expect(getSlowestTools).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })
})
