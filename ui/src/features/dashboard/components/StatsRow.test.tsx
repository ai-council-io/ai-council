import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { DashboardOverviewResponse } from '@/types/api'


// Hoisted mock state for the dashboard-overview hook. Tests mutate it
// before each render to drive loading / error / populated branches
// without re-mocking the module per test.
const overviewState: {
  data: DashboardOverviewResponse | undefined
  isLoading: boolean
  isError: boolean
} = {
  data: undefined,
  isLoading: false,
  isError: false,
}

vi.mock('../api/use-dashboard-overview', () => ({
  useDashboardOverview: () => overviewState,
}))


import { StatsRow } from './StatsRow'


function withQuery(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return <QueryClientProvider client={qc}>{node}</QueryClientProvider>
}


function reset() {
  overviewState.data = undefined
  overviewState.isLoading = false
  overviewState.isError = false
}


describe('StatsRow', () => {
  it('renders the four expected hero tiles', () => {
    reset()
    overviewState.data = {
      total_projects: 3,
      total_loc: 12345,
      active_analyses: 1,
      major_smells: 0,
    }
    render(withQuery(<StatsRow />))
    expect(screen.getByText('Total Projects')).toBeInTheDocument()
    expect(screen.getByText('Total LOC')).toBeInTheDocument()
    expect(screen.getByText('Active Analyses')).toBeInTheDocument()
    expect(screen.getByText('Major Smells')).toBeInTheDocument()
  })

  it('formats LOC compactly (12345 → 12K)', () => {
    reset()
    overviewState.data = {
      total_projects: 1,
      total_loc: 12345,
      active_analyses: 0,
      major_smells: 0,
    }
    render(withQuery(<StatsRow />))
    expect(screen.getByText('12K')).toBeInTheDocument()
  })

  it('formats LOC with millions suffix (1_500_000 → 1.5M)', () => {
    reset()
    overviewState.data = {
      total_projects: 1,
      total_loc: 1_500_000,
      active_analyses: 0,
      major_smells: 0,
    }
    render(withQuery(<StatsRow />))
    expect(screen.getByText('1.5M')).toBeInTheDocument()
  })

  it('shows the eager totalProjects prop while overview is still loading', () => {
    reset()
    overviewState.isLoading = true
    render(withQuery(<StatsRow totalProjects={6} />))
    // 6 is rendered immediately from the eager prop, no waiting on
    // the aggregate to surface the basic count.
    expect(screen.getByText('6')).toBeInTheDocument()
  })

  it('falls back to em-dash on overview error', () => {
    reset()
    overviewState.isError = true
    render(withQuery(<StatsRow />))
    // Three of the four tiles read em-dash on error (Projects can fall
    // back to the eager prop or 0).
    const dashes = screen.getAllByText('—')
    expect(dashes.length).toBeGreaterThanOrEqual(3)
  })

  it('renders raw integer for LOC under 1000', () => {
    reset()
    overviewState.data = {
      total_projects: 1,
      total_loc: 42,
      active_analyses: 0,
      major_smells: 0,
    }
    render(withQuery(<StatsRow />))
    expect(screen.getByText('42')).toBeInTheDocument()
  })

  it('surfaces major_smells count on the matching tile', () => {
    reset()
    overviewState.data = {
      total_projects: 1,
      total_loc: 0,
      active_analyses: 0,
      major_smells: 7,
    }
    render(withQuery(<StatsRow />))
    expect(screen.getByText('7')).toBeInTheDocument()
  })
})
