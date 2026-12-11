import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

let mayChange = true
const mutate = vi.fn()
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => (_p: unknown, feature: string, action: string) =>
    mayChange && feature === 'review' && action === 'edit',
}))
vi.mock('../api/use-mr-watch', () => ({
  useSetMrWatch: () => ({ mutate, isPending: false }),
}))
// The sweep's last look has its own tests (`MrSweepStatus.test.tsx`); here only WHEN it shows.
vi.mock('./MrSweepStatus', () => ({
  MrSweepStatus: ({ watchingSince }: { watchingSince: string }) => (
    <p>sweep status for the watch that began {watchingSince}</p>
  ),
}))

import { AutoReviewButton, MrWatchControl } from './MrWatchControl'

const OFF = { id: 'p-1', owner_id: 'u-9', mr_watch_enabled_at: null }
const ON = { id: 'p-1', owner_id: 'u-9', mr_watch_enabled_at: '2026-09-20T08:30:00+00:00' }

// ADR-120: `PUT /projects/{id}/mr-watch` answers to `Code Review · Edit` (the owner's by owning).
// Turning it on spends model time, so viewing the findings is not enough to flip it. It publishes
// NOTHING: design B7 — a run never writes into a merge request on its own.
describe('MrWatchControl', () => {
  beforeEach(() => {
    mayChange = true
    mutate.mockReset()
  })

  it('turns watching on through the server', () => {
    render(<MrWatchControl project={OFF} />)
    fireEvent.click(screen.getByRole('switch', { name: /Review new merge requests/ }))
    expect(mutate).toHaveBeenCalledWith(true, expect.anything())
  })

  it('never promises to publish — publishing stays a person\u2019s act', () => {
    // Until 2026-09-23 both states said "the findings published to it", for a sweep that has
    // never published (design B7: a run never writes out on its own). A switch describing a
    // capability it does not have is read as that capability by everyone who flips it.
    for (const project of [ON, OFF]) {
      const { unmount } = render(<MrWatchControl project={project} />)
      const text = document.body.textContent ?? ''
      expect(text).not.toMatch(/published to it/i)
      expect(text).toMatch(/publishing( to it)? stays your decision/i)
      unmount()
    }
  })

  it('says since when it is on, by the server stamp', () => {
    render(<MrWatchControl project={ON} />)
    expect(screen.getByRole('switch')).toBeChecked()
    expect(screen.getByText(/since/i)).toHaveTextContent('2026')
  })

  it('shows the sweep’s last look while watching is on, and nothing about it while off', () => {
    const { rerender } = render(<MrWatchControl project={ON} />)
    expect(screen.getByText(/sweep status for the watch that began 2026-09-20T08:30:00\+00:00/)).toBeInTheDocument()
    rerender(<MrWatchControl project={OFF} />)
    expect(screen.queryByText(/sweep status/)).not.toBeInTheDocument()
  })

  it('shows a member without the grant the state, not a switch that answers 403', () => {
    mayChange = false
    render(<MrWatchControl project={ON} />)
    expect(screen.getByRole('switch')).toBeDisabled()
    expect(screen.getByText(/Code Review · Edit/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('switch'))
    expect(mutate).not.toHaveBeenCalled()
  })
})

describe('AutoReviewButton — the header door to the switch', () => {
  beforeEach(() => {
    mayChange = true
    mutate.mockReset()
  })

  it('says which way the switch is set without being opened', () => {
    const { unmount } = render(<AutoReviewButton project={ON} />)
    expect(screen.getByRole('button', { name: 'Auto-review on' })).toBeInTheDocument()
    unmount()
    render(<AutoReviewButton project={OFF} />)
    expect(screen.getByRole('button', { name: 'Auto-review off' })).toBeInTheDocument()
  })

  it('opens the switch, its explanation and the sweep in a dialog', () => {
    render(<AutoReviewButton project={ON} />)
    expect(screen.queryByRole('switch')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Auto-review on' }))

    const dialog = screen.getByRole('dialog', { name: 'Automatic review' })
    expect(dialog).toContainElement(screen.getByRole('switch'))
    expect(dialog.textContent).toMatch(/sweep status for the watch/)
  })
})
