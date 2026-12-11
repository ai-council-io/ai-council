/**
 * The two decisions in here that a later reader would otherwise "optimise" away.
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { VmSparkline } from './VmSparkline'

function pathOf(container: HTMLElement, which: 'area' | 'line'): string {
  const paths = container.querySelectorAll('path')
  return paths[which === 'area' ? 0 : 1]?.getAttribute('d') ?? ''
}

describe('the domain is fixed at 0..100', () => {
  it('does not auto-scale to the data', () => {
    // Auto-scaling is the tempting default and it lies twice: 2 % of jitter
    // becomes a mountain, and two rows stop being comparable to each other.
    const flatLow = render(<VmSparkline values={[1, 2, 1]} severity="ok" label="cpu" />)
    const lowLine = pathOf(flatLow.container, 'line')

    // With a fixed domain, values near zero sit near the BOTTOM of the box.
    const ys = [...lowLine.matchAll(/[ML](\d+\.?\d*),(\d+\.?\d*)/g)].map((m) =>
      Number(m[2])
    )
    expect(Math.min(...ys)).toBeGreaterThan(10) // near the 12px baseline
  })

  it('puts a full metric at the top of the box', () => {
    const { container } = render(
      <VmSparkline values={[100, 100]} severity="crit" label="dsk" />
    )

    const ys = [...pathOf(container, 'line').matchAll(/[ML](\d+\.?\d*),(\d+\.?\d*)/g)]
      .map((m) => Number(m[2]))
    expect(Math.max(...ys)).toBeLessThan(1)
  })

  it('clamps a value outside the domain instead of drawing outside the box', () => {
    const { container } = render(
      <VmSparkline values={[-5, 140]} severity="ok" label="cpu" />
    )

    const ys = [...pathOf(container, 'line').matchAll(/[ML](\d+\.?\d*),(\d+\.?\d*)/g)]
      .map((m) => Number(m[2]))
    expect(Math.min(...ys)).toBeGreaterThanOrEqual(0)
    expect(Math.max(...ys)).toBeLessThanOrEqual(12)
  })
})

describe('one point is not a trend', () => {
  it('draws nothing for a single sample', () => {
    // A VM whose agent updated a minute ago has exactly one sample. A dot would
    // imply a shape that does not exist yet.
    const { container } = render(
      <VmSparkline values={[42]} severity="ok" label="cpu" />
    )

    expect(container.querySelectorAll('path')).toHaveLength(0)
  })

  it('draws nothing for an empty series but still holds its space', () => {
    // Holding the width stops the row from reflowing the moment history arrives.
    const { container } = render(<VmSparkline values={[]} severity="ok" label="cpu" />)

    expect(container.querySelectorAll('path')).toHaveLength(0)
    expect(container.querySelector('span')).toBeInTheDocument()
  })
})

describe('the shape is readable without colour', () => {
  it('names now, low and high for a screen reader', () => {
    render(<VmSparkline values={[10, 95, 40]} severity="warn" label="dsk" />)

    const svg = screen.getByRole('img')
    expect(svg.getAttribute('aria-label')).toBe(
      'dsk last hour: now 40%, low 10%, high 95%'
    )
  })

  it('closes the area to the baseline so ink is proportional to value', () => {
    const { container } = render(
      <VmSparkline values={[50, 50]} severity="ok" label="mem" />
    )

    // The area must return to y=12 (the baseline) on both sides; an area closed
    // to the series minimum would shade a constant 50 % as if it were empty.
    expect(pathOf(container, 'area')).toContain('L56,12 L0,12 Z')
  })
})
