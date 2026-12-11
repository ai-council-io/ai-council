/**
 * The entry's own way back to the list on a phone, and the one window it is read in (KR-43).
 *
 * jsdom applies no media queries, so this asserts the classes that decide the phone layout, not the
 * layout itself; the Playwright leg `Knowledge — the phone opens an entry from the list and returns`
 * measures that at 375 px.
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import { DetailPanel } from './DetailPanel'
import type { KnowledgeDetail } from '@/types/api'

const DETAIL: KnowledgeDetail = {
  fqn: 'p1::knowledge/note/a',
  type: 'note',
  title: 'An entry whose title is long enough to wrap on a phone many times over',
  content: 'The body of the entry.',
  format: 'markdown',
  tags: [],
  affected_patterns: [],
  created_at: null,
  updated_at: null,
}

function draw(over: Partial<Parameters<typeof DetailPanel>[0]> = {}) {
  const onClose = vi.fn()
  render(
    <TooltipProvider>
      <DetailPanel
        detail={DETAIL}
        isLoading={false}
        isDeleted={false}
        editing={false}
        isSaving={false}
        onClose={onClose}
        onStartEdit={() => {}}
        onCancelEdit={() => {}}
        onSave={() => {}}
        onDelete={() => {}}
        onRestore={() => {}}
        {...over}
      />
    </TooltipProvider>,
  )
  return { onClose }
}

const back = () => screen.queryByRole('button', { name: 'Back to entries' })

describe('DetailPanel on a phone', () => {
  it('offers the way back above the entry, drawn only below lg, and it closes the entry', () => {
    const { onClose } = draw()
    const control = back()
    expect(control).not.toBeNull()
    expect(control!).toHaveTextContent('Entries')
    expect(control!.closest('.lg\\:hidden')).not.toBeNull()
    fireEvent.click(control!)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('offers it while the entry is loading', () => {
    draw({ detail: undefined, isLoading: true, pendingTitle: 'Loading entry' })
    expect(back()).not.toBeNull()
  })

  it('offers it when the entry could not be opened', () => {
    draw({ detail: undefined, error: 'Knowledge entry not found', address: 'p1::knowledge/note/gone' })
    expect(back()).not.toBeNull()
  })

  it('does not offer it while the entry is being edited: leaving would drop what was typed', () => {
    draw({ editing: true })
    expect(back()).toBeNull()
    expect(screen.getByRole('heading', { name: 'Edit entry' })).toBeInTheDocument()
  })

  it('reads the title, the notices and the body in one window below lg; from lg the header is pinned', () => {
    draw()
    const title = screen.getByRole('heading', { name: DETAIL.title })
    const card = title.closest('.rounded-xl') as HTMLElement
    expect(card).not.toBeNull()
    // The boxes between the body's text and the card, inner first.
    const between: HTMLElement[] = []
    for (let el = screen.getByText('The body of the entry.').parentElement; el && el !== card; el = el.parentElement) {
      between.push(el)
    }
    const scrolls = (el: HTMLElement, cls: string) => new RegExp(`(^|\\s)${cls}(\\s|$)`).test(el.className)
    // Below lg the whole card scrolls — a title of this base can be taller than the screen —
    // and nothing inside it is a second window around the body.
    expect(scrolls(card, 'overflow-y-auto')).toBe(true)
    expect(scrolls(card, 'lg:overflow-hidden')).toBe(true)
    expect(between.filter((el) => scrolls(el, 'overflow-y-auto'))).toEqual([])
    // From lg the header stays pinned and the body scrolls under it, as before.
    expect(between.some((el) => scrolls(el, 'lg:overflow-y-auto'))).toBe(true)
  })

  // KR-48: the action buttons held a column of their own down the whole height of the title, so on
  // a phone a 355-character title was set 161 px wide in a 334 px card.
  it('sets the title under the row of badges and buttons, across the card below lg', () => {
    draw()
    const title = screen.getByRole('heading', { name: DETAIL.title })
    const edit = screen.getByRole('button', { name: 'Edit entry' })
    // One grid holds the badges, the buttons and the title; below lg the title spans both of its
    // columns, from lg it keeps the left one beside the buttons as before.
    const grid = title.parentElement as HTMLElement
    expect(grid).toContainElement(edit)
    expect(title.className).toMatch(/(^|\s)col-span-2(\s|$)/)
    expect(title.className).toMatch(/(^|\s)lg:col-span-1(\s|$)/)
    // The type badge's row is the grid's first cell, not a column the title shares.
    expect(screen.getByText(DETAIL.type).parentElement?.parentElement).toBe(grid)
  })

  it('does not draw the close cross below lg while reading: the way back is the named Entries row', () => {
    draw()
    const close = screen.getByRole('button', { name: 'Close panel' })
    expect(close.className).toMatch(/(^|\s)hidden(\s|$)/)
    expect(close.className).toMatch(/(^|\s)lg:inline-flex(\s|$)/)
  })
})
