import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TenantLensNotice } from './TenantLensNotice'

describe('TenantLensNotice', () => {
  it('tells a platform admin the page spans the installation', () => {
    render(<TenantLensNotice lens={{ lens: 'installation', company_id: null }} />)
    expect(screen.getByText('Whole installation')).toBeInTheDocument()
    expect(screen.getByText(/does not narrow this page/i)).toBeInTheDocument()
  })

  it('names the company a member is looking at', () => {
    render(<TenantLensNotice lens={{ lens: 'company', company_id: 'co-9' }} />)
    expect(screen.getByText('Active company')).toBeInTheDocument()
    expect(screen.getByText('co-9')).toBeInTheDocument()
  })

  it('explains the empty panels rather than letting them speak for themselves', () => {
    render(<TenantLensNotice lens={{ lens: 'refused', company_id: null }} />)
    expect(screen.getByText('No company selected')).toBeInTheDocument()
    expect(screen.getByText(/not a claim that the installation has none/i)).toBeInTheDocument()
  })

  it('renders three DIFFERENT captions, which is what makes it an instrument', () => {
    const rendered = (['installation', 'company', 'refused'] as const).map((lens) => {
      const { container, unmount } = render(
        <TenantLensNotice lens={{ lens, company_id: lens === 'company' ? 'co-9' : null }} />,
      )
      const text = container.textContent ?? ''
      unmount()
      return text
    })
    expect(new Set(rendered).size).toBe(3)
  })
})
