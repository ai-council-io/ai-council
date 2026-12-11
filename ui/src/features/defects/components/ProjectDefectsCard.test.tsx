import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { ProjectDefectsCard } from './ProjectDefectsCard'
import type { DefectCounts } from '../lib/defect-register'

const counts = { data: undefined as DefectCounts | undefined, isError: false }
vi.mock('../api/use-defects', () => ({ useDefectCounts: () => counts }))

/** graph-service's counts (`defect_tags.register_counts`): the tile prints them, it does not count rows. */
function served(byStatus: Partial<DefectCounts['by_status']>, openBySeverity: Partial<DefectCounts['open_by_severity']>) {
  return {
    total: 0,
    by_status: { open: 0, 'in-progress': 0, fixed: 0, wontfix: 0, duplicate: 0, none: 0, several: 0, ...byStatus },
    open_by_severity: { blocker: 0, major: 0, minor: 0, none: 0, several: 0, ...openBySeverity },
  }
}

function renderCard() {
  return render(
    <MemoryRouter>
      <ProjectDefectsCard projectId="p" />
    </MemoryRouter>,
  )
}

describe('ProjectDefectsCard', () => {
  it('counts open and in-progress defects by severity and links to the register', () => {
    counts.data = served({ open: 1, 'in-progress': 1, fixed: 1 }, { blocker: 1, major: 1 })
    renderCard()
    expect(screen.getByRole('link')).toHaveAttribute('href', '/projects/p/defects')
    expect(screen.getByRole('link')).toHaveTextContent('2open defects')
    expect(screen.queryByText(/without a status/)).toBeNull()
  })

  it('says when entries are in no status count', () => {
    counts.data = served({ open: 1, none: 1 }, { minor: 1 })
    renderCard()
    expect(screen.getByText(/1 without a status/)).toBeInTheDocument()
  })

  it('counts an entry with several statuses as without a status too', () => {
    counts.data = served({ several: 2 }, {})
    renderCard()
    expect(screen.getByText(/2 without a status/)).toBeInTheDocument()
  })

  it('says the register could not be read rather than drawing a zero', () => {
    counts.data = undefined
    counts.isError = true
    renderCard()
    expect(screen.getByTestId('defects-card')).toHaveTextContent('could not be read')
  })
})
