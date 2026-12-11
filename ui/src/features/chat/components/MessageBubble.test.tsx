import { describe, it, expect, vi } from 'vitest'
import { useState } from 'react'
import { render, screen, fireEvent } from '@testing-library/react'

// Spy on the EXPENSIVE child (Markdown = react-markdown + mermaid/katex). Each
// call == one markdown parse. The freeze bug was: every streaming token
// re-rendered every settled bubble and re-parsed its markdown (O(msgs × tokens)
// on the main thread). This test pins that settled bubbles DON'T re-parse when
// an unrelated sibling (the live streaming text) updates.
const markdownRenders = vi.fn()
vi.mock('@/components/common/Markdown', () => ({
  Markdown: ({ content }: { content: string }) => {
    markdownRenders(content)
    return <div data-testid="md">{content}</div>
  },
}))

import { MessageBubble } from './MessageBubble'
import type { ChatMessage } from '../types'

// Stable references — mirrors the store, whose message objects/array don't
// change while a turn streams (streamingText is separate hook state).
const PRIOR: ChatMessage[] = [
  { role: 'user', content: 'q1' },
  { role: 'assistant', content: 'a1' },
  { role: 'assistant', content: 'a2' },
]

function StreamingHarness() {
  // `tick` stands in for the live `streamingText` that bumps on every token
  // and re-renders ChatPage.
  const [tick, setTick] = useState(0)
  return (
    <div>
      {PRIOR.map((m, i) => (
        <MessageBubble key={i} message={m} />
      ))}
      <div data-testid="streaming">{`token-${tick}`}</div>
      <button onClick={() => setTick((t) => t + 1)}>tick</button>
    </div>
  )
}

describe('MessageBubble — streaming render isolation', () => {
  it('does NOT re-parse settled messages when the streaming sibling updates', () => {
    markdownRenders.mockClear()
    render(<StreamingHarness />)

    // Two assistant bubbles parsed once each on mount (the user bubble is plain).
    expect(markdownRenders).toHaveBeenCalledTimes(2)

    // Simulate 20 streaming tokens — each bumps the sibling + re-renders parent.
    const btn = screen.getByText('tick')
    for (let i = 0; i < 20; i++) fireEvent.click(btn)
    expect(screen.getByTestId('streaming').textContent).toBe('token-20')

    // The settled bubbles must NOT have re-parsed their markdown — without
    // React.memo this would be 2 + 2*20 = 42 parses (the freeze).
    expect(markdownRenders).toHaveBeenCalledTimes(2)
  })

  it('re-parses a bubble only when its own content actually changes', () => {
    markdownRenders.mockClear()
    function Rerender() {
      const [content, setContent] = useState('a1')
      // New object each render, but content drives the change.
      return (
        <div>
          <MessageBubble message={{ role: 'assistant', content }} />
          <button onClick={() => setContent('a1-edited')}>edit</button>
        </div>
      )
    }
    render(<Rerender />)
    expect(markdownRenders).toHaveBeenLastCalledWith('a1')
    fireEvent.click(screen.getByText('edit'))
    expect(markdownRenders).toHaveBeenLastCalledWith('a1-edited')
  })
})
