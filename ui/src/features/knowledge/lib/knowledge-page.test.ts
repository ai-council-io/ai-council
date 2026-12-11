import { describe, expect, it } from 'vitest'
import { emptyListDescription, listingFigures, paneClasses, rejectionBrief, selectAllLabel } from './knowledge-page'

describe('knowledge-page — what the page decides', () => {
  it('the empty list does not repeat advice the search note already gave', () => {
    expect(emptyListDescription('kr-43', 1)).toBe('The note above says where this word does live.')
    expect(emptyListDescription('kr-43', 0)).toBe('Try a different search term.')
    expect(emptyListDescription('', 0)).toMatch(/^Knowledge entries capture/)
  })

  it('an older server without base_total counts the filter as the base', () => {
    expect(listingFigures({ entries: [], total: 4, by_type: {} }, '', null)).toEqual({
      filteredTotal: 4, baseTotal: 4, showingFiltered: false,
    })
    expect(listingFigures({ entries: [], total: 4, base_total: 9, by_type: {} }, '', 'note')).toEqual({
      filteredTotal: 4, baseTotal: 9, showingFiltered: true,
    })
    expect(listingFigures(undefined, 'q', null).filteredTotal).toBe(0)
  })

  it('"select all" names what it selects', () => {
    expect(selectAllLabel(true, 2, 9, false)).toBe('Select all loaded (2 of 9)')
    expect(selectAllLabel(false, 2, 2, true)).toBe('Select all (filtered)')
    expect(selectAllLabel(false, 2, 2, false)).toBe('Select all')
  })

  it('an open entry hides the header and the list below lg only', () => {
    expect(paneClasses(true)).toEqual({ header: 'hidden lg:flex', list: 'hidden shrink-0 lg:block lg:w-2/5 xl:w-[34%]' })
    expect(paneClasses(false)).toEqual({ header: '', list: 'flex-1' })
  })

  it('a toast names a rejection in brief: the form shows it whole, and a long toast covers Save', () => {
    // Seen in Chrome 2026-12-02 (BR-1.4): the line refusal is one ~420-character sentence; the
    // toast drew all of it over the editor's Save and Cancel, and a hovered toast never closes.
    const line =
      "Knowledge entry p1::knowledge/note/a lives on branch 'feature/x', which a writer with no branch " +
      '(read as the default branch) does not see: a write by an existing entry is made only from a line ' +
      'that reads it (ADR-061). Write from one of those branches — an agent from a working tree on it, ' +
      "a person by picking it in the Knowledge page's branch picker — or move the entry."
    const brief = rejectionBrief(line)
    expect(brief.length).toBeLessThanOrEqual(200)
    expect(brief.startsWith("Knowledge entry p1::knowledge/note/a lives on branch 'feature/x'")).toBe(true)
    expect(brief.endsWith('— the whole reason is shown in the form.')).toBe(true)
    expect(rejectionBrief('line 3 will not parse\nwrite it as A --> B')).toBe('line 3 will not parse')
  })
})
