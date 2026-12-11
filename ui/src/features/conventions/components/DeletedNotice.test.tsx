import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TooltipProvider } from '@/components/ui/tooltip'
import { DeletedBadge, DeletedNotice } from './DeletedNotice'

/** The app mounts one TooltipProvider at the root; a unit render needs its own. */
const withTooltips = (ui: React.ReactNode) => render(<TooltipProvider>{ui}</TooltipProvider>)

/**
 * A deleted convention used to render as "disabled" — the same label a plain
 * toggle produces. That mattered: the three inactive states need different
 * actions from the reader, and only one of them can be undone for good.
 */
describe('DeletedNotice', () => {
  it('labels the state as deleted, not disabled', () => {
    withTooltips(<DeletedBadge />)
    expect(screen.getByText('deleted')).toBeInTheDocument()
  })

  it('says restoring sticks — the opposite of what a retired rule promises', () => {
    render(<DeletedNotice deletedAt="2026-08-13T05:45:05Z" />)
    expect(screen.getByText(/stays restored/i)).toBeInTheDocument()
    expect(screen.getByText(/reaches nobody/i)).toBeInTheDocument()
  })

  it('names who deleted it and when, when both are known', () => {
    render(<DeletedNotice deletedAt="2026-08-13T05:45:05Z" deletedByName="Ada" />)
    expect(screen.getByText(/by Ada/)).toBeInTheDocument()
    expect(screen.getByText(/Aug/)).toBeInTheDocument()
  })

  it('degrades to a plain label when the timestamp is unusable', () => {
    render(<DeletedNotice deletedAt="not-a-date" />)
    // No "on Invalid Date" — an unparseable stamp shows nothing rather than junk.
    expect(screen.getByText('Deleted')).toBeInTheDocument()
    expect(screen.queryByText(/Invalid/)).not.toBeInTheDocument()
  })
})
