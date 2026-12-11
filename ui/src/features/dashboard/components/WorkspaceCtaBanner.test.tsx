import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { WorkspaceCtaBanner } from './WorkspaceCtaBanner'

const DISMISS_KEY = 'ai-council-workspace-cta-dismissed'

function withRouter(node: ReactNode) {
  return <MemoryRouter>{node}</MemoryRouter>
}

describe('WorkspaceCtaBanner', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('renders the CTA linking to /workspace', () => {
    render(withRouter(<WorkspaceCtaBanner />))
    expect(screen.getByText('Try the new Workspace')).toBeInTheDocument()
    const cta = screen.getByRole('link', { name: /open workspace/i })
    expect(cta).toHaveAttribute('href', '/workspace')
  })

  it('dismisses, hides the banner, and persists the dismissal', () => {
    render(withRouter(<WorkspaceCtaBanner />))
    expect(screen.getByRole('region', { name: /try the new workspace/i })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))

    expect(
      screen.queryByRole('region', { name: /try the new workspace/i }),
    ).not.toBeInTheDocument()
    expect(localStorage.getItem(DISMISS_KEY)).toBe('1')
  })

  it('renders nothing when previously dismissed', () => {
    localStorage.setItem(DISMISS_KEY, '1')
    render(withRouter(<WorkspaceCtaBanner />))
    expect(
      screen.queryByRole('region', { name: /try the new workspace/i }),
    ).not.toBeInTheDocument()
  })
})
