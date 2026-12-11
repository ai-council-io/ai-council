import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { DriftTab } from './DriftTab'
import type { DriftResponse } from '@/types/api'

const mockDriftData: DriftResponse = {
  stats: {
    compliance_percentage: 85.5,
    total_groups: 4,
    total_allowed: 3,
    total_violations: 2,
  },
  violations: [
    {
      source_group: 'Services',
      target_group: 'Controllers',
      source_layer: 2,
      target_layer: 1,
      evidence: ['Direct import at line 15', 'Function call at line 42'],
    },
    {
      source_group: 'Models',
      target_group: 'Services',
      source_layer: 3,
      target_layer: 2,
      evidence: [],
    },
  ],
  allowed: [
    { source_group: 'Controllers', target_group: 'Services' },
    { source_group: 'Controllers', target_group: 'Models' },
    { source_group: 'Services', target_group: 'Models' },
  ],
}

let mockUseDriftReturn = {
  data: mockDriftData as DriftResponse | undefined,
  isLoading: false,
  error: null as Error | null,
}

vi.mock('react-router', () => ({
  useParams: () => ({ id: 'proj-123' }),
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => <a href={to}>{children}</a>,
}))

vi.mock('../api/use-drift', () => ({
  useDrift: () => mockUseDriftReturn,
}))

describe('DriftTab', () => {
  beforeEach(() => {
    mockUseDriftReturn = {
      data: mockDriftData,
      isLoading: false,
      error: null,
    }
  })

  it('renders summary bar with compliance, groups, and violations', () => {
    render(<DriftTab />)
    expect(screen.getByText('85.5%')).toBeInTheDocument()
    expect(screen.getByText('4')).toBeInTheDocument()
    expect(screen.getByText('2')).toBeInTheDocument()
  })

  it('renders violations with source and target groups', () => {
    render(<DriftTab />)
    expect(screen.getAllByText(/Services/).length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText(/Controllers/).length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText(/Models/).length).toBeGreaterThanOrEqual(1)
  })

  it('expands violation to show evidence on click', () => {
    render(<DriftTab />)
    const violationButtons = screen.getAllByRole('button').filter(
      (b) => b.closest('[class*="border-b"]'),
    )
    fireEvent.click(violationButtons[0])
    expect(screen.getByText('Direct import at line 15')).toBeInTheDocument()
    expect(screen.getByText('Function call at line 42')).toBeInTheDocument()
  })

  it('shows loading spinner when loading', () => {
    mockUseDriftReturn = { data: undefined, isLoading: true, error: null }
    render(<DriftTab />)
    expect(screen.queryByText('85.5%')).not.toBeInTheDocument()
  })

  it('shows error state on error', () => {
    mockUseDriftReturn = { data: undefined, isLoading: false, error: new Error('fail') }
    render(<DriftTab />)
    expect(screen.getByText('Failed to load drift data')).toBeInTheDocument()
  })

  it('renders no violations message when violations array is empty', () => {
    mockUseDriftReturn = {
      data: {
        ...mockDriftData,
        violations: [],
        stats: { ...mockDriftData.stats, total_violations: 0 },
      },
      isLoading: false,
      error: null,
    }
    render(<DriftTab />)
    expect(screen.getByText('No violations detected')).toBeInTheDocument()
  })

  it('renders empty state when data is undefined', () => {
    mockUseDriftReturn = { data: undefined, isLoading: false, error: null }
    render(<DriftTab />)
    expect(screen.getByText('No drift data')).toBeInTheDocument()
  })

  it('shows allowed dependencies section', () => {
    render(<DriftTab />)
    expect(screen.getByText('Allowed Dependencies')).toBeInTheDocument()
  })
})
