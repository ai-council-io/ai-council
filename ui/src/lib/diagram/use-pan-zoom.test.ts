import { describe, expect, it } from 'vitest'
import { MAX_SCALE, MIN_SCALE, fitView, panBy, zoomAt, type View } from './use-pan-zoom'

/** The content point shown under a viewport point. */
const contentAt = (view: View, px: number, py: number) => [(px - view.x) / view.scale, (py - view.y) / view.scale]

describe('zoomAt', () => {
  it('keeps the point under the cursor where it is', () => {
    const view: View = { scale: 0.8, x: 40, y: -12 }
    const before = contentAt(view, 300, 200)
    for (const factor of [1.25, 0.8, 2, 0.5]) {
      const after = contentAt(zoomAt(view, factor, 300, 200), 300, 200)
      expect(after[0]).toBeCloseTo(before[0], 6)
      expect(after[1]).toBeCloseTo(before[1], 6)
    }
  })

  it('stops at the limits instead of zooming the drawing away', () => {
    expect(zoomAt({ scale: 3.9, x: 0, y: 0 }, 2, 0, 0).scale).toBe(MAX_SCALE)
    expect(zoomAt({ scale: 0.12, x: 0, y: 0 }, 0.5, 0, 0).scale).toBe(MIN_SCALE)
  })

  it('does not move anything when the scale cannot change', () => {
    const view: View = { scale: MAX_SCALE, x: 10, y: 20 }
    expect(zoomAt(view, 1.5, 300, 200)).toEqual(view)
  })
})

describe('fitView', () => {
  it('shows a small diagram at actual size, centred — never blown up', () => {
    const view = fitView({ width: 1000, height: 800 }, { width: 400, height: 200 })
    expect(view).toEqual({ scale: 1, x: 300, y: 300 })
  })

  it('shrinks a large diagram to fit inside the padding, centred', () => {
    const view = fitView({ width: 1000, height: 800 }, { width: 2000, height: 600 }, 50)
    expect(view.scale).toBeCloseTo(0.45, 6)
    expect(view.x).toBeCloseTo(50, 6)
    expect(view.y).toBeCloseTo((800 - 600 * 0.45) / 2, 6)
  })

  it('leaves the view alone when there is nothing measured to fit into', () => {
    expect(fitView({ width: 0, height: 0 }, { width: 400, height: 200 })).toEqual({ scale: 1, x: 0, y: 0 })
    expect(fitView({ width: 800, height: 600 }, { width: 0, height: 0 })).toEqual({ scale: 1, x: 0, y: 0 })
  })
})

describe('panBy', () => {
  it('moves the drawing with the pointer', () => {
    expect(panBy({ scale: 2, x: 5, y: 5 }, 10, -20)).toEqual({ scale: 2, x: 15, y: -15 })
  })
})
