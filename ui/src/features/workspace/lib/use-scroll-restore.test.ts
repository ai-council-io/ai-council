import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useWorkspaceStore } from '@/stores/workspace-store'
import { useScrollRestore } from './use-scroll-restore'


// ---------------------------------------------------------------------------
// Fake scroll container — a plain object with mutable scrollTop + a tiny
// listener registry. Behaves enough like a DOM element for the hook to
// attach a scroll listener and read / write scrollTop synchronously.
// ---------------------------------------------------------------------------


function makeContainer() {
  const listeners = new Map<string, Set<(e: Event) => void>>()
  const el = {
    scrollTop: 0,
    addEventListener(type: string, fn: (e: Event) => void) {
      if (!listeners.has(type)) listeners.set(type, new Set())
      listeners.get(type)!.add(fn)
    },
    removeEventListener(type: string, fn: (e: Event) => void) {
      listeners.get(type)?.delete(fn)
    },
    fire(type: string) {
      listeners.get(type)?.forEach((fn) => fn(new Event(type)))
    },
  }
  return el as unknown as HTMLElement & { fire(type: string): void }
}


function wrapRef<T>(current: T) {
  return { current }
}


beforeEach(() => {
  useWorkspaceStore.getState().resetTabs()
  vi.useFakeTimers()
})


afterEach(() => {
  vi.useRealTimers()
})


// ---------------------------------------------------------------------------
// Restore path
// ---------------------------------------------------------------------------


describe('useScrollRestore — restore', () => {
  it('restores persisted scrollTop synchronously on mount', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', 420)
    const container = makeContainer()
    const ref = wrapRef<HTMLElement | null>(container)
    renderHook(() => useScrollRestore({ containerRef: ref, key: 'tid-a' }))
    expect(container.scrollTop).toBe(420)
  })

  it('does not restore when key is undefined', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', 420)
    const container = makeContainer()
    const ref = wrapRef<HTMLElement | null>(container)
    renderHook(() => useScrollRestore({ containerRef: ref, key: undefined }))
    expect(container.scrollTop).toBe(0)
  })

  it('no-ops when the store has no persisted value', () => {
    const container = makeContainer()
    container.scrollTop = 50 // simulate mid-scroll mount
    const ref = wrapRef<HTMLElement | null>(container)
    renderHook(() => useScrollRestore({ containerRef: ref, key: 'tid-missing' }))
    // Hook MUST NOT clobber a fresh container with a "restore to 0" call —
    // no persisted value means "we don't know, leave it alone".
    expect(container.scrollTop).toBe(50)
  })

  it('re-applies persisted value at the follow-up pass (content shifted)', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', 420)
    const container = makeContainer()
    const ref = wrapRef<HTMLElement | null>(container)
    renderHook(() => useScrollRestore({ containerRef: ref, key: 'tid-a' }))

    // Simulate late-loading content shifting scrollTop away from the
    // restored position (tanstack-query poll resolves, layout reflows,
    // scrollTop changes without user scroll).
    container.scrollTop = 0

    act(() => {
      vi.advanceTimersByTime(210)
    })

    // Follow-up pass reasserts the persisted value.
    expect(container.scrollTop).toBe(420)
  })

  it('restore fires again when key changes', () => {
    useWorkspaceStore.getState().setScrollForTask('tid-a', 100)
    useWorkspaceStore.getState().setScrollForTask('tid-b', 300)
    const container = makeContainer()
    const ref = wrapRef<HTMLElement | null>(container)
    const { rerender } = renderHook(
      ({ k }: { k: string }) => useScrollRestore({ containerRef: ref, key: k }),
      { initialProps: { k: 'tid-a' } },
    )
    expect(container.scrollTop).toBe(100)
    rerender({ k: 'tid-b' })
    expect(container.scrollTop).toBe(300)
  })
})


// ---------------------------------------------------------------------------
// Capture path
// ---------------------------------------------------------------------------


describe('useScrollRestore — capture', () => {
  it('writes scrollTop to the store on first scroll event (throttle allows it)', () => {
    const container = makeContainer()
    const ref = wrapRef<HTMLElement | null>(container)
    renderHook(() => useScrollRestore({ containerRef: ref, key: 'tid-a' }))

    container.scrollTop = 150
    act(() => {
      container.fire('scroll')
    })

    expect(useWorkspaceStore.getState().getScrollForTask('tid-a')).toBe(150)
  })

  it('throttles rapid scroll events to one write per 250ms window', () => {
    const container = makeContainer()
    const ref = wrapRef<HTMLElement | null>(container)
    renderHook(() => useScrollRestore({ containerRef: ref, key: 'tid-a' }))

    container.scrollTop = 100
    act(() => {
      container.fire('scroll')
    })
    expect(useWorkspaceStore.getState().getScrollForTask('tid-a')).toBe(100)

    // Fire a burst while still inside the throttle window — store should
    // NOT update immediately to the intermediate values.
    container.scrollTop = 110
    act(() => {
      container.fire('scroll')
    })
    container.scrollTop = 120
    act(() => {
      container.fire('scroll')
    })
    // Still the initial value — trailing flush hasn't run yet.
    expect(useWorkspaceStore.getState().getScrollForTask('tid-a')).toBe(100)

    // Advance past the throttle window — trailing flush writes the last
    // observed value.
    act(() => {
      vi.advanceTimersByTime(260)
    })
    expect(useWorkspaceStore.getState().getScrollForTask('tid-a')).toBe(120)
  })

  it('does not attach listener when key is undefined', () => {
    const container = makeContainer()
    const ref = wrapRef<HTMLElement | null>(container)
    renderHook(() => useScrollRestore({ containerRef: ref, key: undefined }))
    container.scrollTop = 99
    act(() => {
      container.fire('scroll')
    })
    // No key → hook is a no-op, store stays empty.
    expect(useWorkspaceStore.getState().scrollPositionsByTaskId).toEqual({})
  })

  it('cleanup flushes pending throttled value', () => {
    const container = makeContainer()
    const ref = wrapRef<HTMLElement | null>(container)
    const { unmount } = renderHook(() =>
      useScrollRestore({ containerRef: ref, key: 'tid-a' }),
    )

    container.scrollTop = 50
    act(() => {
      container.fire('scroll')
    })
    container.scrollTop = 75
    act(() => {
      container.fire('scroll')
    })
    // Mid-throttle unmount should still persist the last observed value
    // — otherwise we'd lose the user's position when they navigate away
    // within the 250ms window.
    unmount()
    expect(useWorkspaceStore.getState().getScrollForTask('tid-a')).toBe(75)
  })
})
