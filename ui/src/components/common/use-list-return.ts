import { useLayoutEffect, useRef } from 'react'

function showTitle(viewport: HTMLDivElement, title: HTMLElement) {
  const bounds = viewport.getBoundingClientRect()
  const row = title.getBoundingClientRect()
  const inset = 2
  const top = bounds.top + viewport.clientTop + inset
  const bottom = top + viewport.clientHeight - 2 * inset
  if (row.top < top || row.height > bottom - top) {
    viewport.scrollTop += row.top - top
  } else if (row.bottom > bottom) {
    viewport.scrollTop += row.bottom - bottom
  }
}

function findTitle(viewport: HTMLDivElement | null, id: string) {
  if (!viewport) return
  const title = Array.from(viewport.querySelectorAll<HTMLElement>('[data-list-entry]'))
    .find((button) => button.dataset.listEntry === id)
  if (title) showTitle(viewport, title)
  return title
}

function keepTitleVisible(viewport: HTMLDivElement | null, id: string) {
  if (!viewport) return
  findTitle(viewport, id)
  if (typeof ResizeObserver === 'undefined') return

  // The pane can reflow within the same media query, including when a filter or the report opens.
  const observer = new ResizeObserver(() => {
    if (viewport.clientHeight > 0) findTitle(viewport, id)
  })
  observer.observe(viewport)
  const content = viewport.firstElementChild
  if (content) observer.observe(content)
  return () => observer.disconnect()
}

export function useListReturn(id: string | null, wide: boolean, busy: boolean) {
  const viewportRef = useRef<HTMLDivElement>(null)
  const headingRef = useRef<HTMLHeadingElement>(null)
  const detailRef = useRef<HTMLDivElement>(null)
  const previous = useRef<string | null>(null)
  const pending = useRef<string | null>(null)

  useLayoutEffect(() => {
    const closed = !id && previous.current
    previous.current = id
    if (id) {
      pending.current = null
      if (wide) return keepTitleVisible(viewportRef.current, id)
      focusPhoneDetail(detailRef.current, viewportRef.current)
      return
    }

    if (closed) {
      pending.current = closed
      headingRef.current?.focus({ preventScroll: true })
    }
    if (busy || !pending.current) return
    const target = pending.current
    pending.current = null
    if (document.activeElement === headingRef.current) {
      findTitle(viewportRef.current, target)?.focus({ preventScroll: true })
    }
  }, [id, wide, busy])

  return { viewportRef, headingRef, detailRef }
}

function focusPhoneDetail(detail: HTMLDivElement | null, viewport: HTMLDivElement | null) {
  if (!detail) return
  const active = document.activeElement
  if (active !== document.body && !viewport?.contains(active) && active?.getClientRects().length) return
  const target = detail.querySelector<HTMLElement>('[data-list-back]') ?? detail
  target.focus({ preventScroll: true })
}
