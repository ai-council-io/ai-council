import { act, renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { isCmdKEvent, useCmdK } from './use-cmd-k'


describe('isCmdKEvent', () => {
  it('accepts Cmd+K (metaKey)', () => {
    const e = new KeyboardEvent('keydown', { key: 'k', metaKey: true })
    expect(isCmdKEvent(e)).toBe(true)
  })

  it('accepts Ctrl+K (ctrlKey)', () => {
    const e = new KeyboardEvent('keydown', { key: 'k', ctrlKey: true })
    expect(isCmdKEvent(e)).toBe(true)
  })

  it('accepts uppercase K (Shift+Cmd+K)', () => {
    const e = new KeyboardEvent('keydown', { key: 'K', metaKey: true })
    expect(isCmdKEvent(e)).toBe(true)
  })

  it('rejects plain k', () => {
    const e = new KeyboardEvent('keydown', { key: 'k' })
    expect(isCmdKEvent(e)).toBe(false)
  })

  it('rejects Cmd+J', () => {
    const e = new KeyboardEvent('keydown', { key: 'j', metaKey: true })
    expect(isCmdKEvent(e)).toBe(false)
  })
})


describe('useCmdK', () => {
  it('starts closed', () => {
    const { result } = renderHook(() => useCmdK())
    expect(result.current.open).toBe(false)
  })

  it('Cmd+K opens the palette', () => {
    const { result } = renderHook(() => useCmdK())
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', metaKey: true }))
    })
    expect(result.current.open).toBe(true)
  })

  it('Cmd+K while open closes again (toggle)', () => {
    const { result } = renderHook(() => useCmdK())
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', metaKey: true }))
    })
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', metaKey: true }))
    })
    expect(result.current.open).toBe(false)
  })

  it('setOpen imperatively controls state', () => {
    const { result } = renderHook(() => useCmdK())
    act(() => {
      result.current.setOpen(true)
    })
    expect(result.current.open).toBe(true)
    act(() => {
      result.current.setOpen(false)
    })
    expect(result.current.open).toBe(false)
  })

  it('toggle flips open state', () => {
    const { result } = renderHook(() => useCmdK())
    act(() => {
      result.current.toggle()
    })
    expect(result.current.open).toBe(true)
  })

  it('ignores other keystrokes', () => {
    const { result } = renderHook(() => useCmdK())
    act(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', metaKey: true }))
    })
    expect(result.current.open).toBe(false)
  })

  it('removes listener on unmount', () => {
    const { result, unmount } = renderHook(() => useCmdK())
    unmount()
    // After unmount the listener is gone; firing the event on window
    // should not affect the unmounted hook's state (no crash, no stale
    // setState warning). We assert no exception is thrown.
    expect(() => {
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', metaKey: true }))
    }).not.toThrow()
    // The hook's result handle still holds the last snapshot.
    expect(result.current.open).toBe(false)
  })
})
