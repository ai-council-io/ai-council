import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { MyDraftsToggle } from './MyDraftsToggle'

describe('MyDraftsToggle', () => {
  it('stays silent for a person with no drafts', () => {
    // Someone who never used draft mode is not offered an empty view.
    const { container } = render(<MyDraftsToggle count={0} active={false} onToggle={vi.fn()} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('stays silent while the count is not known yet', () => {
    const { container } = render(
      <MyDraftsToggle count={undefined} active={false} onToggle={vi.fn()} />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('names how many drafts wait, and toggles on click', () => {
    const onToggle = vi.fn()
    render(<MyDraftsToggle count={6} active={false} onToggle={onToggle} />)

    const button = screen.getByRole('button', { name: 'Show my drafts (6)' })
    expect(button).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(button)
    expect(onToggle).toHaveBeenCalledTimes(1)
  })

  it('keeps the way back on screen when the last draft is gone', () => {
    // Approving the last draft empties the view; the control that left the ordinary list
    // must not vanish with it.
    render(<MyDraftsToggle count={0} active onToggle={vi.fn()} />)

    const button = screen.getByRole('button', { name: 'Hide my drafts' })
    expect(button).toHaveAttribute('aria-pressed', 'true')
  })
})
