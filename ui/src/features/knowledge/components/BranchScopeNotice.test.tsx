import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { BranchScopeNotice } from './BranchScopeNotice'

describe('BranchScopeNotice', () => {
  it('says nothing when the view hides nothing', () => {
    // The control. A notice on every listing is a notice nobody reads, and this one has
    // to be believable on the day it does appear.
    const { container } = render(
      <BranchScopeNotice scope={{ total: 0 }} onPick={vi.fn()} />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('says nothing when the server sent no scope at all', () => {
    const { container } = render(<BranchScopeNotice onPick={vi.fn()} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('states that the view is partial, not merely that a count exists', () => {
    // The whole point of the item: a number on its own reads as trivia. The reader has
    // to learn that the list in front of them is not the base.
    render(
      <BranchScopeNotice
        scope={{ total: 3, branches: ['feat/x'], branches_total: 1 }}
        onPick={vi.fn()}
      />,
    )
    expect(screen.getByText(/default-branch view/i)).toBeInTheDocument()
    expect(screen.getByText(/3 entries/i)).toBeInTheDocument()
  })

  it('agrees in number, because one is the common case', () => {
    render(
      <BranchScopeNotice
        scope={{ total: 1, branches: ['feat/x'], branches_total: 1 }}
        onPick={vi.fn()}
      />,
    )
    expect(screen.getByText(/1 entry/i)).toBeInTheDocument()
    expect(screen.queryByText(/1 entries/i)).not.toBeInTheDocument()
  })

  it('offers the branches as the way out, and switching is one click', () => {
    // A notice that names no action is a wall. The branches come from the server's own
    // answer, so the reader is never offered a branch that holds nothing.
    const onPick = vi.fn()
    render(
      <BranchScopeNotice
        scope={{ total: 2, branches: ['feat/x', 'fix/y'], branches_total: 2 }}
        onPick={onPick}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'fix/y' }))
    expect(onPick).toHaveBeenCalledWith('fix/y')
  })

  it('admits when it is naming only some of the branches', () => {
    // The server caps the named branches at three; a reader who sees three and is told
    // nothing would take three for the whole set.
    render(
      <BranchScopeNotice
        scope={{ total: 9, branches: ['a', 'b', 'c'], branches_total: 7 }}
        onPick={vi.fn()}
      />,
    )
    expect(screen.getByText(/4 more/i)).toBeInTheDocument()
  })

  it('still speaks when the server named no branches', () => {
    // `branches` can be empty while `total` is not. Rendering nothing here would put the
    // reader back where they started, holding a partial list that looks complete.
    render(<BranchScopeNotice scope={{ total: 5 }} onPick={vi.fn()} />)
    expect(screen.getByText(/other branches/i)).toBeInTheDocument()
  })

  it('says when branch history is incomplete, even when nothing is hidden', () => {
    // ADR-233: a branch whose fork with an ancestor was never recorded reads that ancestor whole, so it can
    // show entries written after it was cut. The server says why; a page that holds the reason and shows
    // nothing presents an uncut view as a cut one.
    render(
      <BranchScopeNotice
        scope={{ total: 0 }}
        cutoffUnknown="no fork with main has been recorded yet"
        onPick={vi.fn()}
      />,
    )
    expect(screen.getByText(/some branch history could not be verified/i)).toBeInTheDocument()
    expect(screen.getByText(/no fork with main has been recorded yet/)).toBeInTheDocument()
  })

  it('keeps the reason behind a disclosure, so a short phone still has room for the list', () => {
    // Measured 2026-12-04 at 375x667: the reason drawn open took 161 px and left the list 199 px.
    render(<BranchScopeNotice cutoffUnknown="the merge of feat/y into stable is not placed" onPick={vi.fn()} />)
    const reason = screen.getByText(/the merge of feat\/y into stable is not placed/)
    const disclosure = reason.closest('details')
    expect(disclosure).not.toBeNull()
    expect(disclosure).not.toHaveAttribute('open')
    expect(screen.getByText('Why').closest('summary')).not.toBeNull()
  })

  it('carries both accounts of the scope at once', () => {
    render(
      <BranchScopeNotice
        scope={{ total: 2, branches: ['feat/x'], branches_total: 1 }}
        cutoffUnknown="the merge of feat/y into stable is not placed"
        onPick={vi.fn()}
      />,
    )
    expect(screen.getByText(/2 entries/i)).toBeInTheDocument()
    expect(screen.getByText(/the merge of feat\/y into stable is not placed/)).toBeInTheDocument()
    expect(screen.getAllByRole('status')).toHaveLength(2)
  })

  it('stays silent when every line was cut', () => {
    // The control for the two above: the server sends an empty reason whenever it could cut, which is the
    // common case, and a notice there would teach the reader to ignore it.
    const { container } = render(<BranchScopeNotice scope={{ total: 0 }} cutoffUnknown="" onPick={vi.fn()} />)
    expect(container).toBeEmptyDOMElement()
  })
})
