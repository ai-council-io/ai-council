import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { SearchNotice } from './SearchNotice'
import type { SearchNote } from '../lib/search-explanation'

describe('SearchNotice', () => {
  it('renders nothing when there is nothing to say', () => {
    // The silent case is the common one — every search that simply worked.
    const { container } = render(<SearchNotice notes={[]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('prints each note the explainer produced', () => {
    const notes: SearchNote[] = [
      { kind: 'every-word', text: 'No title carries every word — disk, cleanup.' },
      { kind: 'in-bodies', text: 'This box reads TITLES. 27 entries use the word in the BODY.' },
    ]
    render(<SearchNotice notes={notes} />)
    expect(screen.getByText(/No title carries every word/)).toBeInTheDocument()
    expect(screen.getByText(/27 entries use the word in the BODY/)).toBeInTheDocument()
  })

  it('offers each tag as a button that puts it in the box', () => {
    // An offer the reader has to retype is an offer they take one time in six.
    const onPickTag = vi.fn<(tag: string) => void>()
    render(
      <SearchNotice
        notes={[{ kind: 'in-tags', text: 'Carried as a tag by:', tags: ['agentmemory-adoption'] }]}
        onPickTag={onPickTag}
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'agentmemory-adoption' }))
    expect(onPickTag).toHaveBeenCalledWith('agentmemory-adoption')
  })

  it('renders a note with no tags without an empty chip row', () => {
    render(<SearchNotice notes={[{ kind: 'out-of-script', text: '38 titles carry no Latin letter.' }]} />)
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
})
