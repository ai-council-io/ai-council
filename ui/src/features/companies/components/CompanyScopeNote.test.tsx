import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

const { mockUseActiveCompany } = vi.hoisted(() => ({
  mockUseActiveCompany: vi.fn(),
}))

vi.mock('@/features/companies/api/use-companies', () => ({
  useActiveCompany: () => mockUseActiveCompany(),
}))

// The real switcher pulls the companies query; the note's own contract is
// "does the way out appear at all", so stub the control itself.
vi.mock('@/features/companies/components/CompanySwitcher', () => ({
  CompanySwitcher: () => <button>Acme Corp</button>,
}))

import { CompanyScopeNote } from './CompanyScopeNote'

describe('CompanyScopeNote', () => {
  it('offers a way out when the user has more than one company', () => {
    mockUseActiveCompany.mockReturnValue({ name: 'Acme Corp', canSwitch: true })
    render(<CompanyScopeNote what="VMs" />)
    expect(
      screen.getByText('Missing VMs? They may be in another company.'),
    ).toBeInTheDocument()
    // The switcher is the action, not a pointer to where the action lives.
    expect(screen.getByRole('button', { name: 'Acme Corp' })).toBeInTheDocument()
  })

  it('renders nothing when there is nowhere to switch to', () => {
    mockUseActiveCompany.mockReturnValue({ name: 'Acme Corp', canSwitch: false })
    const { container } = render(<CompanyScopeNote what="VMs" />)
    // A line of text with no action behind it is noise on an empty screen.
    expect(container).toBeEmptyDOMElement()
  })

  it('uses the caller’s noun', () => {
    mockUseActiveCompany.mockReturnValue({ name: 'Acme Corp', canSwitch: true })
    render(<CompanyScopeNote what="projects" />)
    expect(
      screen.getByText('Missing projects? They may be in another company.'),
    ).toBeInTheDocument()
  })
})
