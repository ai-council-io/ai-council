import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { GrantName, PermissionNote } from './PermissionNote'

describe('PermissionNote', () => {
  it('says what the reader may not do, as a note rather than an alert', () => {
    render(
      <PermissionNote>
        Writing needs <GrantName>AI Chat · Edit</GrantName>.
      </PermissionNote>,
    )
    const note = screen.getByRole('note')
    expect(note).toHaveTextContent('Writing needs AI Chat · Edit.')
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('carries a test id a page can point at', () => {
    render(<PermissionNote testId="read-only-notice">x</PermissionNote>)
    expect(screen.getByTestId('read-only-notice')).toBeInTheDocument()
  })
})
