import { describe, it, expect, vi } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen } from '@testing-library/react'
import type { FitnessFunctionItem } from '@/types/api'

vi.mock('react-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router')>()),
  useNavigate: () => vi.fn(),
  Link: ({ to, children }: { to: string; children: ReactNode }) => <a href={to}>{children}</a>,
}))

import { FitnessFunctionCard } from './FitnessFunctionCard'

// The complexity check of a real analysis: it counted functions over cc 15 and named them.
// It used to borrow the `long_method` smells through a map keyed by its display name, and
// showed long, simple methods under a count of complex ones.
const COMPLEXITY: FitnessFunctionItem = {
  name: 'Max cyclomatic complexity < 15',
  quality_attribute: 'maintainability.testability',
  threshold: '< 15',
  current_value: '7',
  status: 'fail',
  severity: 'high',
  offenders: [
    { fqn: 'p::python_function/pkg.work.branchy', name: 'branchy', file_path: 'pkg/work.py', start_line: 4, detail: 'cc=17' },
    { fqn: 'p::python_function/pkg.work.route', name: 'route', file_path: 'pkg/work.py', start_line: 40, detail: 'cc=16' },
  ],
  offender_kind: null,
}

describe('FitnessFunctionCard offenders', () => {
  it('names the offenders the check itself counted', () => {
    render(<FitnessFunctionCard item={COMPLEXITY} projectId="p1" />)
    expect(screen.getByText('branchy')).toBeInTheDocument()
    expect(screen.getByText('route')).toBeInTheDocument()
  })

  it('counts what is left unnamed from the check, not from the list', () => {
    render(<FitnessFunctionCard item={COMPLEXITY} projectId="p1" />)
    expect(screen.getByText('+5 more')).toBeInTheDocument()
  })

  it('links the rest to the issues list only when the offenders are smells', () => {
    const { unmount } = render(<FitnessFunctionCard item={COMPLEXITY} projectId="p1" />)
    expect(screen.getByText('+5 more').closest('a')).toBeNull()
    unmount()

    render(
      <FitnessFunctionCard
        item={{ ...COMPLEXITY, name: 'No long methods', offender_kind: 'long_method' }}
        projectId="p1"
      />,
    )
    expect(screen.getByText('+5 more').closest('a')).toHaveAttribute(
      'href', '/projects/p1/quality?type=long_method',
    )
  })

  it('names nobody under a passing check', () => {
    render(<FitnessFunctionCard item={{ ...COMPLEXITY, status: 'pass', current_value: '0', offenders: [] }} projectId="p1" />)
    expect(screen.queryByText('branchy')).not.toBeInTheDocument()
  })

  it('renders a check an older analysis wrote, with no offenders recorded', () => {
    render(<FitnessFunctionCard item={{ ...COMPLEXITY, offenders: null }} projectId="p1" />)
    expect(screen.getByText('Max cyclomatic complexity < 15')).toBeInTheDocument()
    expect(screen.queryByText(/more$/)).not.toBeInTheDocument()
  })
})
