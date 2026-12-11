import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useMediaQuery } from './use-media-query'


/** A MediaQueryList double whose answer the test can flip, firing `change`
 *  the way a browser does when the window crosses the breakpoint. */
function stubMatchMedia(initial: boolean) {
  let matches = initial
  const listeners = new Set<() => void>()
  const mql = {
    get matches() { return matches },
    addEventListener: (_: string, cb: () => void) => { listeners.add(cb) },
    removeEventListener: (_: string, cb: () => void) => { listeners.delete(cb) },
  }
  vi.stubGlobal('matchMedia', vi.fn(() => mql))
  return {
    flip(next: boolean) {
      matches = next
      for (const cb of listeners) cb()
    },
    listenerCount: () => listeners.size,
  }
}


describe('useMediaQuery', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('reads the current answer', () => {
    stubMatchMedia(true)
    const { result } = renderHook(() => useMediaQuery('(max-width: 767px)'))
    expect(result.current).toBe(true)
  })

  it('follows the window across the breakpoint', () => {
    const mm = stubMatchMedia(false)
    const { result } = renderHook(() => useMediaQuery('(max-width: 767px)'))
    expect(result.current).toBe(false)
    act(() => mm.flip(true))
    expect(result.current).toBe(true)
  })

  it('stops listening on unmount', () => {
    const mm = stubMatchMedia(false)
    const { unmount } = renderHook(() => useMediaQuery('(max-width: 767px)'))
    expect(mm.listenerCount()).toBe(1)
    unmount()
    expect(mm.listenerCount()).toBe(0)
  })

  it('answers the fallback where matchMedia does not exist', () => {
    vi.stubGlobal('matchMedia', undefined)
    expect(renderHook(() => useMediaQuery('(max-width: 767px)')).result.current).toBe(false)
    expect(renderHook(() => useMediaQuery('(max-width: 767px)', true)).result.current).toBe(true)
  })
})
