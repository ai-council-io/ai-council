import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import type { ArchSmellItem } from '@/types/api'

const searchState = { params: '' }
const setSearchParams = vi.fn()
const smellsState: { smells: ArchSmellItem[] } = { smells: [] }

vi.mock('react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <span>{children}</span>,
  useParams: () => ({ id: 'p1' }),
  useSearchParams: () => [new URLSearchParams(searchState.params), setSearchParams],
}))
vi.mock('../api/use-smells', () => ({
  useSmells: () => ({
    data: {
      smells: smellsState.smells,
      total: smellsState.smells.length,
      by_severity: {},
    },
    isLoading: false,
  }),
}))
vi.mock('@/components/common/ExplainPanel', () => ({ ExplainPanel: () => null }))

import { NativeSmells } from './NativeSmells'

const smell = (over: Partial<ArchSmellItem>): ArchSmellItem => ({
  type: 'long_method',
  severity: 'medium',
  category: 'code',
  description: 'Long method',
  affected_entities: [],
  detected_in: null,
  file_path: null,
  start_line: null,
  entity_fqn: null,
  ...over,
})

beforeEach(() => {
  searchState.params = ''
  setSearchParams.mockReset()
  smellsState.smells = [
    smell({ type: 'god_class', severity: 'high', description: 'God class' }),
    smell({ type: 'long_method', severity: 'medium', description: 'Long method' }),
    smell({ type: 'data_class', severity: 'low', description: 'Data class' }),
  ]
})

describe('NativeSmells severity filter (no external source)', () => {
  it('filters the grouped smells by the selected severity', () => {
    searchState.params = 'severity=high'
    render(<NativeSmells projectId="p1" />)
    expect(screen.getByText('God Classes')).toBeInTheDocument()
    expect(screen.queryByText('Long Methods')).not.toBeInTheDocument()
    expect(screen.queryByText('Data Classes')).not.toBeInTheDocument()
  })

  it('writes the severity to the same URL param the unified list uses', () => {
    render(<NativeSmells projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: /high/ }))
    const next = setSearchParams.mock.calls[0][0] as URLSearchParams
    expect(next.get('severity')).toBe('high')
  })

  it('cross-filters type chips and severity tiles', () => {
    searchState.params = 'severity=medium'
    const { unmount } = render(<NativeSmells projectId="p1" />)
    // Type chips count within the severity selection; the rest stay, reading 0.
    expect(screen.getByRole('button', { name: 'Long Methods (1)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'God Classes (0)' })).toBeInTheDocument()
    unmount()

    searchState.params = 'type=god_class'
    render(<NativeSmells projectId="p1" />)
    // Severity tiles describe the selected type only.
    expect(screen.getByRole('button', { name: 'high (1)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'medium (0)' })).toBeInTheDocument()
  })

  it('offers a way out when type and severity exclude each other', () => {
    searchState.params = 'type=god_class&severity=low'
    render(<NativeSmells projectId="p1" />)
    expect(screen.getByTestId('no-matching-issues')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'God Classes (0)' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Clear filters/ }))
    const next = setSearchParams.mock.calls[0][0] as URLSearchParams
    expect(next.get('severity')).toBeNull()
    expect(next.get('type')).toBeNull()
  })

  it('slices rows across groups and keeps each card badge on the full count', () => {
    smellsState.smells = [
      ...Array.from({ length: 80 }, (_, i) =>
        smell({ type: 'god_class', severity: 'high', description: `god ${i}` }),
      ),
      ...Array.from({ length: 80 }, (_, i) =>
        smell({ type: 'long_method', severity: 'medium', description: `long ${i}` }),
      ),
    ]
    render(<NativeSmells projectId="p1" />)
    // 80 from the first group + 20 from the second fill the 100-row budget.
    expect(screen.getByText('god 79')).toBeInTheDocument()
    expect(screen.getByText('long 19')).toBeInTheDocument()
    expect(screen.queryByText('long 20')).not.toBeInTheDocument()
    expect(screen.getByText('Showing 100 of 160')).toBeInTheDocument()
    // The card badge reports the whole group, not the rendered slice.
    expect(screen.getByRole('button', { name: 'Long Methods (80)' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Show 60 more/ }))
    expect(screen.getByText('long 79')).toBeInTheDocument()
    expect(screen.queryByTestId('show-more-rows')).not.toBeInTheDocument()
  })

  it('shows the empty state (not the filter UI) when the project has no smells', () => {
    smellsState.smells = []
    render(<NativeSmells projectId="p1" />)
    expect(screen.getByText('No quality issues')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /All severities/ })).not.toBeInTheDocument()
  })
})
