import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { parseCmdDigitEvent, useCmdDigit } from './use-cmd-digit'


describe('parseCmdDigitEvent', () => {
  it('returns 1..9 for Cmd+1..Cmd+9', () => {
    for (let i = 1; i <= 9; i++) {
      const e = new KeyboardEvent('keydown', { key: String(i), metaKey: true })
      expect(parseCmdDigitEvent(e)).toBe(i)
    }
  })

  it('returns 1..9 for Ctrl+1..Ctrl+9', () => {
    for (let i = 1; i <= 9; i++) {
      const e = new KeyboardEvent('keydown', { key: String(i), ctrlKey: true })
      expect(parseCmdDigitEvent(e)).toBe(i)
    }
  })

  it('returns null for Cmd+0 (reserved for browser zoom reset)', () => {
    const e = new KeyboardEvent('keydown', { key: '0', metaKey: true })
    expect(parseCmdDigitEvent(e)).toBe(null)
  })

  it('returns null for plain digit without modifier', () => {
    const e = new KeyboardEvent('keydown', { key: '5' })
    expect(parseCmdDigitEvent(e)).toBe(null)
  })

  it('returns null for non-digit with modifier', () => {
    const e = new KeyboardEvent('keydown', { key: 'a', metaKey: true })
    expect(parseCmdDigitEvent(e)).toBe(null)
  })

  it('returns null for multi-char keys with modifier (e.g. F1)', () => {
    const e = new KeyboardEvent('keydown', { key: 'F1', metaKey: true })
    expect(parseCmdDigitEvent(e)).toBe(null)
  })
})


describe('useCmdDigit', () => {
  it('fires callback with the pressed digit', () => {
    const cb = vi.fn()
    renderHook(() => useCmdDigit(cb))
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: '3', metaKey: true }))
    })
    expect(cb).toHaveBeenCalledWith(3)
    expect(cb).toHaveBeenCalledTimes(1)
  })

  it('does not fire for Cmd+0', () => {
    const cb = vi.fn()
    renderHook(() => useCmdDigit(cb))
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: '0', metaKey: true }))
    })
    expect(cb).not.toHaveBeenCalled()
  })

  it('does not fire for plain digit', () => {
    const cb = vi.fn()
    renderHook(() => useCmdDigit(cb))
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: '5' }))
    })
    expect(cb).not.toHaveBeenCalled()
  })

  it('does not fire for non-digit keys with modifier', () => {
    const cb = vi.fn()
    renderHook(() => useCmdDigit(cb))
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', metaKey: true }))
    })
    expect(cb).not.toHaveBeenCalled()
  })

  it('updates the callback when the hook re-renders with a new one', () => {
    const cb1 = vi.fn()
    const cb2 = vi.fn()
    const { rerender } = renderHook(({ cb }) => useCmdDigit(cb), {
      initialProps: { cb: cb1 },
    })
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: '1', metaKey: true }))
    })
    expect(cb1).toHaveBeenCalledWith(1)

    rerender({ cb: cb2 })
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: '2', metaKey: true }))
    })
    expect(cb2).toHaveBeenCalledWith(2)
    // cb1 should NOT fire again after rerender — the hook re-bound
    // against cb2.
    expect(cb1).toHaveBeenCalledTimes(1)
  })

  it('removes listener on unmount', () => {
    const cb = vi.fn()
    const { unmount } = renderHook(() => useCmdDigit(cb))
    unmount()
    expect(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: '4', metaKey: true }))
    }).not.toThrow()
    expect(cb).not.toHaveBeenCalled()
  })
})
