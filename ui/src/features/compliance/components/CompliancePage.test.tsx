import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { CompliancePage } from './CompliancePage'

vi.mock('react-router', () => ({
  useParams: () => ({ id: 'proj-123' }),
  useNavigate: () => vi.fn(),
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => <a href={to}>{children}</a>,
}))

vi.mock('../api/use-architecture', () => ({
  useArchitecture: () => ({
    data: { groups: [], patterns: [], violations: [], architecture_style: null },
    isLoading: false,
    error: null,
  }),
}))

vi.mock('../api/use-drift', () => ({
  useDrift: () => ({
    data: {
      stats: { compliance_percentage: 92.5, total_groups: 3, total_allowed: 2, total_violations: 1 },
      violations: [],
      allowed: [],
    },
    isLoading: false,
    error: null,
  }),
}))

describe('CompliancePage', () => {
  it('renders the page title', () => {
    render(<CompliancePage />)
    expect(screen.getByText('Compliance')).toBeInTheDocument()
  })

  it('renders both tab triggers', () => {
    render(<CompliancePage />)
    expect(screen.getByTestId('tab-architecture')).toBeInTheDocument()
    expect(screen.getByTestId('tab-drift')).toBeInTheDocument()
  })

  it('renders architecture tab content by default', () => {
    render(<CompliancePage />)
    expect(screen.getByTestId('tab-content-architecture')).toBeInTheDocument()
  })

  it('shows drift compliance badge', () => {
    render(<CompliancePage />)
    expect(screen.getByText('93%')).toBeInTheDocument()
  })
})
