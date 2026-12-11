import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { ScrollArea } from './scroll-area'

describe('ScrollArea bounds its content to its own width', () => {
  // Radix lays the viewport's inner box out as `display: table; min-width: 100%`, which serves a
  // horizontal scrollbar — and this component draws only the vertical one. The table grew to its
  // widest row, so every row in the list came out as wide as the longest one, `truncate` never
  // fired, and whatever stood at a row's right edge sat past the visible box: the header search's
  // `loc` counts and its `test` tag (2026-10-13, 552 px rows in a 446 px menu), the Code tree's
  // child counts (2026-09-24), the Add repository dialog (2026-07-05). jsdom applies no CSS, so
  // this pins the override; the geometry is checked in Chrome.
  it('turns the inner table box into a block', () => {
    const { container } = render(
      <ScrollArea className="max-h-80">
        <div>row</div>
      </ScrollArea>,
    )
    const viewport = container.querySelector('[data-radix-scroll-area-viewport]')
    expect(viewport).not.toBeNull()
    expect(viewport).toHaveClass('[&>div]:block!')
    expect((viewport!.firstElementChild as HTMLElement).style.display).toBe('table')
  })
})
