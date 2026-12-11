import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useState } from 'react'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { DebouncedSearchBox, SEARCH_DEBOUNCE_MS } from './DebouncedSearchBox'

function Page({ onCommit }: Readonly<{ onCommit: (query: string) => void }>) {
  const [query, setQuery] = useState('')
  return (
    <DebouncedSearchBox
      query={query}
      onCommit={(next) => {
        setQuery(next)
        onCommit(next)
      }}
      placeholder="Search entries"
    />
  )
}

const box = () => screen.getByPlaceholderText('Search entries') as HTMLInputElement

describe('DebouncedSearchBox', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('tells the page only after the person pauses', () => {
    const onCommit = vi.fn()
    render(<Page onCommit={onCommit} />)
    fireEvent.change(box(), { target: { value: 'theme' } })
    expect(onCommit).not.toHaveBeenCalled()
    act(() => {
      vi.advanceTimersByTime(SEARCH_DEBOUNCE_MS)
    })
    expect(onCommit).toHaveBeenLastCalledWith('theme')
  })

  it('brings the whole list back AT ONCE when the search is cleared — clearing is not typing', () => {
    const onCommit = vi.fn()
    render(<Page onCommit={onCommit} />)
    fireEvent.change(box(), { target: { value: 'theme' } })
    act(() => {
      vi.advanceTimersByTime(SEARCH_DEBOUNCE_MS)
    })
    onCommit.mockClear()

    fireEvent.click(screen.getByRole('button', { name: 'Clear search' }))
    expect(onCommit).toHaveBeenCalledWith('')
    expect(box().value).toBe('')
  })

  it('drops a pending search when the box is cleared before the pause ends', () => {
    const onCommit = vi.fn()
    render(<Page onCommit={onCommit} />)
    fireEvent.change(box(), { target: { value: 'them' } })
    fireEvent.keyDown(box(), { key: 'Escape' })
    act(() => {
      vi.advanceTimersByTime(SEARCH_DEBOUNCE_MS * 2)
    })
    expect(onCommit.mock.calls.map(([q]) => q)).not.toContain('them')
    expect(box().value).toBe('')
  })
})
