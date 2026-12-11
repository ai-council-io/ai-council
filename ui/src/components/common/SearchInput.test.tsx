import { describe, expect, it, vi } from 'vitest'
import { useState } from 'react'
import { fireEvent, render, screen } from '@testing-library/react'
import { SearchInput } from './SearchInput'

function Controlled({
  initial = '',
  onValueChange,
  onClear,
  disabled,
}: Readonly<{
  initial?: string
  onValueChange?: (value: string) => void
  onClear?: () => void
  disabled?: boolean
}>) {
  const [value, setValue] = useState(initial)
  return (
    <SearchInput
      value={value}
      onValueChange={(next) => {
        setValue(next)
        onValueChange?.(next)
      }}
      onClear={
        onClear
          ? () => {
              setValue('')
              onClear()
            }
          : undefined
      }
      placeholder="Search things"
      disabled={disabled}
    />
  )
}

const box = () => screen.getByPlaceholderText('Search things') as HTMLInputElement
const clearButton = () => screen.queryByRole('button', { name: 'Clear search' })

describe('SearchInput — a search a person typed can be emptied in one move', () => {
  it('offers no clear button while the box is empty', () => {
    render(<Controlled />)
    expect(clearButton()).toBeNull()
  })

  it('offers the clear button as soon as there is text, and the button empties the box', () => {
    const onValueChange = vi.fn()
    render(<Controlled onValueChange={onValueChange} />)
    fireEvent.change(box(), { target: { value: 'theme' } })
    const button = clearButton()
    expect(button).not.toBeNull()

    fireEvent.click(button!)
    expect(onValueChange).toHaveBeenLastCalledWith('')
    expect(box().value).toBe('')
    expect(clearButton()).toBeNull()
  })

  it('leaves the focus in the box after clearing, so the next search is typed at once', () => {
    render(<Controlled initial="theme" />)
    fireEvent.click(clearButton()!)
    expect(document.activeElement).toBe(box())
  })

  it('empties the box on Escape and keeps that Escape from reaching the page', () => {
    const pageHeard = vi.fn()
    document.addEventListener('keydown', pageHeard)
    try {
      render(<Controlled initial="theme" />)
      fireEvent.keyDown(box(), { key: 'Escape' })
      expect(box().value).toBe('')
      expect(pageHeard).not.toHaveBeenCalled()
    } finally {
      document.removeEventListener('keydown', pageHeard)
    }
  })

  it('lets Escape through to the page when the box is already empty — the next layer closes', () => {
    const pageHeard = vi.fn()
    document.addEventListener('keydown', pageHeard)
    try {
      render(<Controlled />)
      fireEvent.keyDown(box(), { key: 'Escape' })
      expect(pageHeard).toHaveBeenCalledTimes(1)
    } finally {
      document.removeEventListener('keydown', pageHeard)
    }
  })

  it('runs the caller’s own clear instead of an empty value when it has one', () => {
    const onValueChange = vi.fn()
    const onClear = vi.fn()
    render(<Controlled initial="theme" onValueChange={onValueChange} onClear={onClear} />)
    fireEvent.click(clearButton()!)
    expect(onClear).toHaveBeenCalledTimes(1)
    expect(onValueChange).not.toHaveBeenCalled()
  })

  it('offers no clear button on a disabled box', () => {
    render(<Controlled initial="theme" disabled />)
    expect(clearButton()).toBeNull()
  })
})
