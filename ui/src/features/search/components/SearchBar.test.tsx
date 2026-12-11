import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { SearchBar } from './SearchBar'

const search = vi.hoisted(() => ({ results: [] as Array<Record<string, unknown>> }))

vi.mock('../api/use-search', () => ({
  useSearch: () => ({ data: { results: search.results }, isLoading: false }),
}))

const box = () => screen.getByPlaceholderText('Search entities...') as HTMLInputElement
const clearButton = () => screen.queryByRole('button', { name: 'Clear search' })

function renderBar() {
  render(
    <MemoryRouter>
      <SearchBar projectId="p1" />
    </MemoryRouter>,
  )
}

describe('SearchBar — the header search can be emptied in one move', () => {
  it('shows the "/" hint and no clear button while empty', () => {
    renderBar()
    expect(clearButton()).toBeNull()
    expect(screen.getByText('/')).toBeTruthy()
  })

  it('offers the clear button for typed text; it empties the field and keeps the focus there', () => {
    renderBar()
    fireEvent.focus(box())
    fireEvent.change(box(), { target: { value: 'Realm' } })
    expect(screen.queryByText('/')).toBeNull()

    box().focus()
    fireEvent.click(clearButton()!)
    expect(box().value).toBe('')
    expect(document.activeElement).toBe(box())
    expect(clearButton()).toBeNull()
  })
})

describe('SearchBar — a test-code row is marked, never hidden (ADR-204)', () => {
  it('tags the row the graph marks as test code, and only that row', async () => {
    search.results = [
      { fqn: 'p::table/REALM', name: 'REALM', node_type: 'Table', loc: null, is_test: null },
      { fqn: 'p::table/Realm', name: 'Realm', node_type: 'Table', loc: null, is_test: true },
    ]
    try {
      renderBar()
      fireEvent.focus(box())
      fireEvent.change(box(), { target: { value: 'Realm' } })
      // The list opens after the search's own pause (200 ms).
      const marked = await screen.findByRole('button', { name: /^Realm/ })
      const production = screen.getByRole('button', { name: /^REALM/ })
      expect(marked.textContent).toContain('test')
      expect(production.textContent).not.toContain('test')
    } finally {
      search.results = []
    }
  })
})
