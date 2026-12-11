import { renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'


// Hoisted mock — `vi.hoisted` makes the toast stubs available to the
// `vi.mock` factory which is itself hoisted to the top of the file.
// Without this, `mockToast` reads as `Cannot access before initialization`.
const { mockToast } = vi.hoisted(() => ({
  mockToast: {
    success: vi.fn(),
    warning: vi.fn(),
  },
}))

vi.mock('sonner', () => ({
  toast: mockToast,
}))


import { useConnectionToast } from './use-connection-toast'


beforeEach(() => {
  mockToast.success.mockClear()
  mockToast.warning.mockClear()
})


describe('useConnectionToast — first-ever connect is silent', () => {
  it('does not toast on initial false → true transition', () => {
    const { rerender } = renderHook(
      ({ c }: { c: boolean }) => useConnectionToast(c),
      { initialProps: { c: false } },
    )
    rerender({ c: true })
    expect(mockToast.success).not.toHaveBeenCalled()
  })

  it('does not toast when mounting already-connected', () => {
    renderHook(() => useConnectionToast(true))
    expect(mockToast.success).not.toHaveBeenCalled()
  })
})


describe('useConnectionToast — genuine reconnect', () => {
  it('fires success toast on second false → true (after prior true → false)', () => {
    const { rerender } = renderHook(
      ({ c }: { c: boolean }) => useConnectionToast(c),
      { initialProps: { c: true } }, // initial connect, silent
    )
    // prior connect is already tracked; now drop + recover
    rerender({ c: false })
    rerender({ c: true })
    expect(mockToast.success).toHaveBeenCalledTimes(1)
    expect(mockToast.success).toHaveBeenCalledWith('Reconnected', undefined)
  })

  it('uses label in toast scope when provided', () => {
    const { rerender } = renderHook(
      ({ c }: { c: boolean }) =>
        useConnectionToast(c, { label: 'Claude chat' }),
      { initialProps: { c: true } },
    )
    rerender({ c: false })
    rerender({ c: true })
    expect(mockToast.success).toHaveBeenCalledWith('Claude chat reconnected', undefined)
  })

  it('appends replayed-events description when provided', () => {
    const { rerender } = renderHook(
      ({ c, r }: { c: boolean; r?: number }) =>
        useConnectionToast(c, { replayedEvents: r }),
      { initialProps: { c: true, r: undefined as number | undefined } },
    )
    rerender({ c: false, r: undefined })
    rerender({ c: true, r: 12 })
    expect(mockToast.success).toHaveBeenCalledWith('Reconnected', {
      description: 'Replayed 12 events',
    })
  })

  it('uses singular "event" for count of 1', () => {
    const { rerender } = renderHook(
      ({ c, r }: { c: boolean; r?: number }) =>
        useConnectionToast(c, { replayedEvents: r }),
      { initialProps: { c: true, r: undefined as number | undefined } },
    )
    rerender({ c: false, r: undefined })
    rerender({ c: true, r: 1 })
    expect(mockToast.success).toHaveBeenCalledWith('Reconnected', {
      description: 'Replayed 1 event',
    })
  })

  it('handles replayed=0 as a valid value (not "no data")', () => {
    const { rerender } = renderHook(
      ({ c, r }: { c: boolean; r?: number }) =>
        useConnectionToast(c, { replayedEvents: r }),
      { initialProps: { c: true, r: undefined as number | undefined } },
    )
    rerender({ c: false, r: undefined })
    rerender({ c: true, r: 0 })
    expect(mockToast.success).toHaveBeenCalledWith('Reconnected', {
      description: 'Replayed 0 events',
    })
  })

  it('fires again on a second reconnect cycle', () => {
    const { rerender } = renderHook(
      ({ c }: { c: boolean }) => useConnectionToast(c),
      { initialProps: { c: true } },
    )
    // First cycle
    rerender({ c: false })
    rerender({ c: true })
    // Second cycle
    rerender({ c: false })
    rerender({ c: true })
    expect(mockToast.success).toHaveBeenCalledTimes(2)
  })
})


describe('useConnectionToast — disconnect warning opt-in', () => {
  it('does not warn on disconnect by default', () => {
    const { rerender } = renderHook(
      ({ c }: { c: boolean }) => useConnectionToast(c),
      { initialProps: { c: true } },
    )
    rerender({ c: false })
    expect(mockToast.warning).not.toHaveBeenCalled()
  })

  it('warns on disconnect when disconnectWarn=true', () => {
    const { rerender } = renderHook(
      ({ c }: { c: boolean }) =>
        useConnectionToast(c, { disconnectWarn: true }),
      { initialProps: { c: true } },
    )
    rerender({ c: false })
    expect(mockToast.warning).toHaveBeenCalledWith('Disconnected', {
      description: 'Trying to reconnect…',
    })
  })

  it('uses label in the disconnect warning too', () => {
    const { rerender } = renderHook(
      ({ c }: { c: boolean }) =>
        useConnectionToast(c, { disconnectWarn: true, label: 'Claude chat' }),
      { initialProps: { c: true } },
    )
    rerender({ c: false })
    expect(mockToast.warning).toHaveBeenCalledWith('Claude chat disconnected', {
      description: 'Trying to reconnect…',
    })
  })
})


describe('useConnectionToast — no-op paths', () => {
  it('is a no-op when isConnected stays the same (repeated renders)', () => {
    const { rerender } = renderHook(
      ({ c }: { c: boolean }) => useConnectionToast(c),
      { initialProps: { c: true } },
    )
    rerender({ c: true })
    rerender({ c: true })
    rerender({ c: true })
    expect(mockToast.success).not.toHaveBeenCalled()
    expect(mockToast.warning).not.toHaveBeenCalled()
  })
})
