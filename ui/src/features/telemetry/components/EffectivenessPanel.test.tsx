/**
 * The funnel's coverage figure, and why its EMPTY state has to be conditional (AF-371).
 *
 * Every step is a count of sessions that reached it, so a lost event removes a session
 * from a step it did reach and every conversion is under-reported — in the direction
 * that reads as health. And the empty branch is worse than a wrong percentage: "No
 * telemetry yet" under a known ingest gap reports inability as an observation about the
 * project.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { EffectivenessPanel } from './EffectivenessPanel'

vi.mock('../api/telemetryApi', () => ({
  getWorkflowFunnel: vi.fn(),
}))

const { getWorkflowFunnel } = await import('../api/telemetryApi')

function wrap(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

const STEPS = [
  { name: 'sessions', reached_count: 100, conversion_from_previous: 1 },
  { name: 'first_search', reached_count: 80, conversion_from_previous: 0.8 },
]

function respond(over: Record<string, unknown> = {}) {
  vi.mocked(getWorkflowFunnel).mockResolvedValue({
    total_sessions: 100,
    steps: STEPS,
    dropped_events: 0,
    ...over,
  } as Awaited<ReturnType<typeof getWorkflowFunnel>>)
}

describe('EffectivenessPanel coverage figure', () => {
  beforeEach(() => vi.clearAllMocks())

  it('names the lost events beside the funnel', async () => {
    respond({ dropped_events: 41 })
    wrap(<EffectivenessPanel />)

    expect(await screen.findByTestId('funnel-dropped-badge')).toHaveTextContent('41 lost')
    expect(screen.getByTestId('funnel-dropped-hint')).toHaveTextContent(/under-report/i)
  })

  it('control: a clean range says nothing about loss', async () => {
    respond({ dropped_events: 0 })
    wrap(<EffectivenessPanel />)

    // Wait for the funnel itself before asserting an absence, or the assertion
    // passes on a panel that has simply not rendered yet.
    expect(await screen.findByText(/sessions · % reaching each stage/)).toBeInTheDocument()
    expect(screen.queryByTestId('funnel-dropped-badge')).not.toBeInTheDocument()
    expect(screen.queryByTestId('funnel-dropped-hint')).not.toBeInTheDocument()
  })

  it('an empty funnel under a known gap does not claim there is no telemetry', async () => {
    respond({ total_sessions: 0, steps: [], dropped_events: 12 })
    wrap(<EffectivenessPanel />)

    expect(await screen.findByTestId('funnel-dropped-hint')).toBeInTheDocument()
    expect(screen.queryByText('No telemetry yet')).not.toBeInTheDocument()
  })

  it('control: an empty funnel with nothing lost keeps the empty state', async () => {
    respond({ total_sessions: 0, steps: [], dropped_events: 0 })
    wrap(<EffectivenessPanel />)

    expect(await screen.findByText('No telemetry yet')).toBeInTheDocument()
  })
})

/**
 * The period switch. It replaced the weekly telemetry report (removed 2026-09-22), whose entries
 * were written under an empty project id and read by nobody; the week it froze is a window here.
 */
describe('EffectivenessPanel period', () => {
  beforeEach(() => vi.clearAllMocks())

  it('asks for every recorded session until a window is chosen', async () => {
    respond()
    wrap(<EffectivenessPanel />)

    expect(await screen.findByText(/sessions · % reaching each stage/)).toBeInTheDocument()
    expect(vi.mocked(getWorkflowFunnel)).toHaveBeenLastCalledWith({})
    expect(screen.getByRole('button', { name: 'All time' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('asks for the chosen window, measured back from now', async () => {
    respond()
    wrap(<EffectivenessPanel />)
    await screen.findByText(/sessions · % reaching each stage/)

    const before = Math.floor(Date.now() / 1000)
    fireEvent.click(screen.getByRole('button', { name: 'Last 7 days' }))

    await waitFor(() => expect(vi.mocked(getWorkflowFunnel)).toHaveBeenCalledTimes(2))
    const params = vi.mocked(getWorkflowFunnel).mock.lastCall?.[0] ?? {}
    const week = 7 * 86_400
    expect(params.to).toBeUndefined()
    expect(params.from).toBeGreaterThanOrEqual(before - week - 5)
    expect(params.from).toBeLessThanOrEqual(Math.floor(Date.now() / 1000) - week + 5)
    expect(screen.getByRole('button', { name: 'Last 7 days' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
  })

  it('an empty window keeps the switch and names the window, so there is a way back', async () => {
    respond()
    wrap(<EffectivenessPanel />)
    await screen.findByText(/sessions · % reaching each stage/)

    respond({ total_sessions: 0, steps: [], dropped_events: 0 })
    fireEvent.click(screen.getByRole('button', { name: 'Last 7 days' }))

    expect(await screen.findByText('No agent sessions in the last 7 days.')).toBeInTheDocument()
    expect(screen.queryByText('No telemetry yet')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'All time' })).toBeInTheDocument()
  })
})
