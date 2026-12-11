import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { StreamingBubble } from './StreamingBubble'
import type { ChatMessage } from '../types'

/** The AI Chat's streaming bubble shows markdown, not its punctuation (ADR-203). */

function streaming(content: string): ChatMessage {
  return { role: 'assistant', content }
}

describe('StreamingBubble', () => {
  it('renders the markdown that has arrived, with the caret after it', () => {
    const { container } = render(
      <StreamingBubble message={streaming('## Where it breaks\n\nThe `OrganizationResource` is **wrong**')} />,
    )
    expect(container.querySelector('h2')).toHaveTextContent('Where it breaks')
    expect(container.querySelector('strong')).toHaveTextContent('wrong')
    expect(container.querySelector('code')).toHaveTextContent('OrganizationResource')
    expect(container).not.toHaveTextContent('##')
    expect(screen.getByTestId('streaming-markdown').className).toContain('after:animate-pulse')
  })

  it('shows the thinking dots before any text arrives', () => {
    const { container } = render(<StreamingBubble message={streaming('')} />)
    expect(screen.queryByTestId('streaming-markdown')).not.toBeInTheDocument()
    expect(container.querySelectorAll('.animate-bounce')).toHaveLength(3)
  })
})
