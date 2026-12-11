import { useCallback, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'

/**
 * Pan and zoom for a drawing shown in a viewport: the drawing is placed at (x, y) and scaled
 * by `scale`, i.e. `transform: translate(x, y) scale(scale)` with the origin top-left.
 *
 * What it does not do: it does not animate (a zoom lands at once, which also honours reduced
 * motion), and it does not inertia-scroll. Touch pinch arrives as a ctrl+wheel from the browser
 * on trackpads; a two-finger touch pinch on a phone is not handled — the page's own zoom works.
 */
export interface View {
  scale: number
  x: number
  y: number
}

export const MIN_SCALE = 0.1
export const MAX_SCALE = 4
const STEP = 1.25
const PAN_STEP = 48

const clampScale = (scale: number) => Math.min(MAX_SCALE, Math.max(MIN_SCALE, scale))

/** Zoom by `factor` keeping the drawing's point under the viewport point (px, py) in place. */
export function zoomAt(view: View, factor: number, px: number, py: number): View {
  const scale = clampScale(view.scale * factor)
  if (scale === view.scale) return view
  const k = scale / view.scale
  return { scale, x: px - (px - view.x) * k, y: py - (py - view.y) * k }
}

export function panBy(view: View, dx: number, dy: number): View {
  return { ...view, x: view.x + dx, y: view.y + dy }
}

interface Size {
  width: number
  height: number
}

/** The whole drawing, centred, no larger than actual size. With nothing measured: actual size at the origin. */
export function fitView(viewport: Size, content: Size, padding = 32): View {
  if (viewport.width <= 0 || viewport.height <= 0 || content.width <= 0 || content.height <= 0) {
    return { scale: 1, x: 0, y: 0 }
  }
  const scale = clampScale(
    Math.min(1, (viewport.width - 2 * padding) / content.width, (viewport.height - 2 * padding) / content.height),
  )
  return { scale, x: (viewport.width - content.width * scale) / 2, y: (viewport.height - content.height * scale) / 2 }
}

/** The viewport's layout size — unlike its bounding box, not changed by a transform on the way in. */
const sizeOf = (element: HTMLElement | null): Size => ({
  width: element?.clientWidth ?? 0,
  height: element?.clientHeight ?? 0,
})

/**
 * The viewer's state and handlers. Attach `viewportRef` to the element the drawing is shown in;
 * `viewport` then holds that element for whoever needs it directly (focus). The view fits the
 * drawing as soon as the viewport has a size, and again whenever `content` changes.
 *
 * `viewportRef` is a callback ref, not an effect over a ref object, and that is load-bearing: the
 * viewer is drawn inside a dialog portal, and a portal mounts its content one render AFTER the
 * component that owns it. An effect reading `ref.current` on mount finds nothing there and never
 * runs again — measured in Chrome 2026-09-28: no initial fit and no wheel zoom, while buttons and
 * keys (plain React handlers) kept working and hid it.
 */
export function usePanZoom(content: Size) {
  const [view, setView] = useState<View>({ scale: 1, x: 0, y: 0 })
  const viewport = useRef<HTMLElement | null>(null)
  const drag = useRef<{ pointer: number; x: number; y: number } | null>(null)

  const viewportRef = useCallback(
    (element: HTMLElement | null) => {
      viewport.current = element
      if (!element) return

      // Fit once the viewport has a size. It usually has one already when it attaches (the
      // dialog is laid out by then), and fitting here, before the first paint, avoids a frame
      // at actual size; the observer covers a viewport that gets its size only later.
      let fitted = false
      const fitOnce = (size: Size) => {
        if (fitted || size.width <= 0 || size.height <= 0) return
        fitted = true
        setView(fitView(size, content))
      }
      fitOnce(sizeOf(element))
      const observer = new ResizeObserver(([entry]) => fitOnce(entry.contentRect))
      observer.observe(element)

      // A native listener: React registers wheel handlers as passive, and a passive handler
      // cannot stop the page (or the dialog behind) from scrolling while the drawing zooms.
      const onWheel = (event: WheelEvent) => {
        event.preventDefault()
        const box = element.getBoundingClientRect()
        // Trackpad pinch arrives as ctrl+wheel with small deltas; a mouse wheel as larger steps.
        const factor = Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.0015))
        setView((v) => zoomAt(v, factor, event.clientX - box.left, event.clientY - box.top))
      }
      element.addEventListener('wheel', onWheel, { passive: false })

      return () => {
        observer.disconnect()
        element.removeEventListener('wheel', onWheel)
        viewport.current = null
      }
    },
    [content],
  )

  const zoomAtCentre = (factor: number) => {
    const { width, height } = sizeOf(viewport.current)
    setView((v) => zoomAt(v, factor, width / 2, height / 2))
  }
  const fit = () => setView(fitView(sizeOf(viewport.current), content))
  const zoomIn = () => zoomAtCentre(STEP)
  const zoomOut = () => zoomAtCentre(1 / STEP)
  const actualSize = () => {
    const { width, height } = sizeOf(viewport.current)
    setView((v) => zoomAt(v, 1 / v.scale, width / 2, height / 2))
  }

  const onPointerDown = (event: PointerEvent<HTMLElement>) => {
    if (event.button !== 0) return
    event.currentTarget.setPointerCapture(event.pointerId)
    drag.current = { pointer: event.pointerId, x: event.clientX, y: event.clientY }
  }
  const onPointerMove = (event: PointerEvent<HTMLElement>) => {
    const from = drag.current
    if (!from || from.pointer !== event.pointerId) return
    const dx = event.clientX - from.x
    const dy = event.clientY - from.y
    drag.current = { ...from, x: event.clientX, y: event.clientY }
    setView((v) => panBy(v, dx, dy))
  }
  const onPointerUp = (event: PointerEvent<HTMLElement>) => {
    if (drag.current?.pointer === event.pointerId) drag.current = null
  }
  const onDoubleClick = (event: { clientX: number; clientY: number; currentTarget: HTMLElement }) => {
    const box = event.currentTarget.getBoundingClientRect()
    setView((v) => zoomAt(v, 2, event.clientX - box.left, event.clientY - box.top))
  }

  /** Keys, for whoever holds focus inside the viewer: + − zoom, 0 fits, 1 is actual size, arrows pan. */
  const onKeyDown = (event: KeyboardEvent) => {
    const actions: Record<string, () => void> = {
      '+': zoomIn,
      '=': zoomIn,
      '-': zoomOut,
      '0': fit,
      '1': actualSize,
      ArrowLeft: () => setView((v) => panBy(v, PAN_STEP, 0)),
      ArrowRight: () => setView((v) => panBy(v, -PAN_STEP, 0)),
      ArrowUp: () => setView((v) => panBy(v, 0, PAN_STEP)),
      ArrowDown: () => setView((v) => panBy(v, 0, -PAN_STEP)),
    }
    const action = actions[event.key]
    if (!action || event.altKey || event.metaKey || event.ctrlKey) return
    event.preventDefault()
    action()
  }

  return {
    view,
    viewportRef,
    viewport,
    zoomIn,
    zoomOut,
    actualSize,
    fit,
    onKeyDown,
    viewportHandlers: { onPointerDown, onPointerMove, onPointerUp, onPointerCancel: onPointerUp, onDoubleClick },
  }
}
