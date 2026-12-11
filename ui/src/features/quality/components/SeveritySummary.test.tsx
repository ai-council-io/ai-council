import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { SeveritySummary } from './SeveritySummary'

const FACETS = [
  { severity: 'critical', count: 2 },
  { severity: 'high', count: 8 },
  { severity: 'medium', count: 20 },
]

describe('SeveritySummary', () => {
  it('renders an All tile plus one tile per severity present', () => {
    render(
      <SeveritySummary
        total={30}
        facets={FACETS}
        selected={[]}
        onToggle={vi.fn()}
        onClear={vi.fn()}
      />,
    )
    expect(screen.getByRole('button', { name: 'All severities (30)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'critical (2)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'high (8)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'medium (20)' })).toBeInTheDocument()
    // severities absent from the data get no tile
    expect(screen.queryByText('low')).not.toBeInTheDocument()
  })

  it('shows only All when there are no severities', () => {
    render(
      <SeveritySummary total={0} facets={[]} selected={[]} onToggle={vi.fn()} onClear={vi.fn()} />,
    )
    expect(screen.getByRole('button', { name: 'All severities (0)' })).toBeInTheDocument()
    expect(screen.queryByText('high')).not.toBeInTheDocument()
  })

  it('marks All pressed with no filter, and the selected severities otherwise', () => {
    const { rerender } = render(
      <SeveritySummary
        total={30}
        facets={FACETS}
        selected={[]}
        onToggle={vi.fn()}
        onClear={vi.fn()}
      />,
    )
    expect(screen.getByRole('button', { name: /All severities/ })).toHaveAttribute('aria-pressed', 'true')

    rerender(
      <SeveritySummary
        total={30}
        facets={FACETS}
        selected={['critical', 'high']}
        onToggle={vi.fn()}
        onClear={vi.fn()}
      />,
    )
    expect(screen.getByRole('button', { name: /All severities/ })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('button', { name: /critical/ })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: /high/ })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: /medium/ })).toHaveAttribute('aria-pressed', 'false')
  })

  it('toggles the clicked severity and clears from the All tile', () => {
    const onToggle = vi.fn()
    const onClear = vi.fn()
    render(
      <SeveritySummary
        total={30}
        facets={FACETS}
        selected={['critical']}
        onToggle={onToggle}
        onClear={onClear}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: /high/ }))
    expect(onToggle).toHaveBeenCalledWith('high')
    fireEvent.click(screen.getByRole('button', { name: /All severities/ }))
    expect(onClear).toHaveBeenCalled()
  })

  it('renders an emptied-out selection as a pressed zero tile, not a missing one', () => {
    render(
      <SeveritySummary
        total={20}
        facets={[
          { severity: 'critical', count: 0 },
          { severity: 'medium', count: 20 },
        ]}
        selected={['critical']}
        onToggle={vi.fn()}
        onClear={vi.fn()}
      />,
    )
    const critical = screen.getByRole('button', { name: 'critical (0)' })
    expect(critical).toHaveAttribute('aria-pressed', 'true')
    expect(critical).toHaveTextContent('0')
  })
})
