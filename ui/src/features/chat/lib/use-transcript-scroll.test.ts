/**
 * The transcript's scrolling, pinned where jsdom cannot help: it gives every
 * element zero geometry, so the test supplies the geometry itself — the shape
 * `ChatStream.test.tsx` already uses for the workspace transcript.
 *
 * The case that matters most is the one a browser found and no unit test had:
 * when a page of OLDER rows lands, the list grows at the top, and the
 * auto-scroll must not read that as a new message at the bottom. React runs
 * the anchor's layout effect before the passive auto-scroll effect in the same
 * commit, so a guard that only asks "is the anchor set?" is already too late.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createRef } from 'react'
import { useTranscriptScroll } from './use-transcript-scroll'

class FakeResizeObserver {
  observe() { /* the tests drive growth explicitly */ }
  unobserve() { /* noop */ }
  disconnect() { /* noop */ }
}

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', FakeResizeObserver)
})

/** An element with the geometry jsdom will not compute. */
function scroller({ height, client = 500, top = 0 }: {
  height: number; client?: number; top?: number
}) {
  const el = document.createElement('div')
  let h = height
  Object.defineProperty(el, 'scrollHeight', { get: () => h, configurable: true })
  Object.defineProperty(el, 'clientHeight', { get: () => client, configurable: true })
  el.scrollTop = top
  return { el, grow: (by: number) => { h += by } }
}

function mount(opts: {
  el: HTMLElement; itemCount: number; hasMoreBefore?: boolean;
  loadEarlier?: () => void
}) {
  const scrollRef = createRef<HTMLElement>() as React.RefObject<HTMLElement | null>
  const contentRef = createRef<HTMLElement>() as React.RefObject<HTMLElement | null>
  scrollRef.current = opts.el
  contentRef.current = document.createElement('div')
  const loadEarlier = opts.loadEarlier ?? vi.fn()
  const view = renderHook(
    ({ itemCount }: { itemCount: number }) => useTranscriptScroll({
      scrollRef, contentRef, itemCount,
      hasMoreBefore: opts.hasMoreBefore ?? true,
      loadEarlier,
    }),
    { initialProps: { itemCount: opts.itemCount } },
  )
  return { view, loadEarlier }
}

describe('walking up to the top', () => {
  it('asks for older rows before the reader reaches the edge', () => {
    const { el } = scroller({ height: 4000, top: 4000 })
    const { loadEarlier } = mount({ el, itemCount: 20 })

    act(() => { el.scrollTop = 60; el.dispatchEvent(new Event('scroll')) })

    expect(loadEarlier).toHaveBeenCalledTimes(1)
  })

  it('does not ask twice while a page is still in flight', () => {
    const { el } = scroller({ height: 4000, top: 4000 })
    const { loadEarlier } = mount({ el, itemCount: 20 })

    act(() => {
      for (const top of [60, 40, 10]) {
        el.scrollTop = top
        el.dispatchEvent(new Event('scroll'))
      }
    })

    expect(loadEarlier).toHaveBeenCalledTimes(1)
  })

  it('stays quiet when the loaded window already reaches the start', () => {
    const { el } = scroller({ height: 4000, top: 4000 })
    const { loadEarlier } = mount({ el, itemCount: 20, hasMoreBefore: false })

    act(() => { el.scrollTop = 0; el.dispatchEvent(new Event('scroll')) })

    expect(loadEarlier).not.toHaveBeenCalled()
  })
})

describe('when the older rows land', () => {
  it('holds the reader exactly where they were', () => {
    const { el, grow } = scroller({ height: 4000, top: 4000 })
    const { view } = mount({ el, itemCount: 20 })

    act(() => { el.scrollTop = 50; el.dispatchEvent(new Event('scroll')) })
    const distanceFromBottom = el.scrollHeight - el.scrollTop   // 3950

    act(() => { grow(2600); view.rerender({ itemCount: 40 }) })

    expect(el.scrollHeight - el.scrollTop).toBe(distanceFromBottom)
    expect(el.scrollTop).toBe(2650)
  })

  it('does NOT jump to the newest message — the defect a browser found', () => {
    // The list grew at the TOP. An auto-scroll that reads only "the list got
    // longer" sends the reader to the bottom, undoing the page they asked for.
    const { el, grow } = scroller({ height: 4000, top: 4000 })
    const { view } = mount({ el, itemCount: 20 })

    act(() => { el.scrollTop = 50; el.dispatchEvent(new Event('scroll')) })
    act(() => { grow(2600); view.rerender({ itemCount: 40 }) })

    expect(el.scrollTop).not.toBe(el.scrollHeight)
  })

  it('keeps waiting while the render has not grown yet', () => {
    const { el, grow } = scroller({ height: 4000, top: 4000 })
    const { view } = mount({ el, itemCount: 20 })

    act(() => { el.scrollTop = 50; el.dispatchEvent(new Event('scroll')) })
    const distanceFromBottom = el.scrollHeight - el.scrollTop   // 3950
    act(() => { view.rerender({ itemCount: 20 }) })   // a re-render, no growth
    expect(el.scrollTop).toBe(50)

    act(() => { grow(1000); view.rerender({ itemCount: 30 }) })
    // The restore happens on the render that GREW, keeping the same distance.
    expect(el.scrollHeight - el.scrollTop).toBe(distanceFromBottom)
  })
})

describe('a new message at the bottom', () => {
  it('still follows the newest message when nothing was prepended', () => {
    const { el, grow } = scroller({ height: 4000, top: 3600 })
    const { view } = mount({ el, itemCount: 20 })

    // The reader is at the bottom; a turn's answer lands.
    act(() => { el.dispatchEvent(new Event('scroll')) })
    act(() => { grow(300); view.rerender({ itemCount: 21 }) })

    expect(el.scrollTop).toBe(el.scrollHeight)
  })

  it('follows it again after a page of history was read', () => {
    // The anchor must not leave the transcript permanently unstuck.
    const { el, grow } = scroller({ height: 4000, top: 4000 })
    const { view } = mount({ el, itemCount: 20 })

    act(() => { el.scrollTop = 50; el.dispatchEvent(new Event('scroll')) })
    act(() => { grow(2600); view.rerender({ itemCount: 40 }) })
    act(() => { grow(400); view.rerender({ itemCount: 41 }) })

    expect(el.scrollTop).toBe(el.scrollHeight)
  })
})
