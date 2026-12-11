import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import type { ThinkingDeltaEvent } from '../types/chat-events'
import { ThinkingAccordion } from './ThinkingAccordion'


function deltas(...texts: string[]): ThinkingDeltaEvent[] {
  return texts.map((t, i) => ({ type: 'thinking_delta', id: `d${i}`, text: t }))
}


describe('ThinkingAccordion — default collapsed', () => {
  it('starts collapsed when not latest + not streaming', () => {
    render(
      <ThinkingAccordion
        events={deltas('one', 'two')}
        isLatest={false}
        isStreaming={false}
      />,
    )
    expect(screen.getByTestId('thinking-accordion').getAttribute('data-state')).toBe('collapsed')
    expect(screen.queryByText('onetwo')).not.toBeInTheDocument()
  })

  it('shows count chip in collapsed state', () => {
    render(
      <ThinkingAccordion
        events={deltas('a', 'b', 'c')}
        isLatest={false}
        isStreaming={false}
      />,
    )
    expect(screen.getByText(/3 parts/i)).toBeInTheDocument()
  })

  it('uses singular "part" for count of 1', () => {
    render(
      <ThinkingAccordion
        events={deltas('lone')}
        isLatest={false}
        isStreaming={false}
      />,
    )
    expect(screen.getByText(/1 part\b/i)).toBeInTheDocument()
  })
})


describe('ThinkingAccordion — auto-open', () => {
  it('opens automatically when isLatest && isStreaming', () => {
    render(
      <ThinkingAccordion
        events={deltas('hello')}
        isLatest
        isStreaming
      />,
    )
    expect(screen.getByTestId('thinking-accordion').getAttribute('data-state')).toBe('open')
    expect(screen.getByText('hello')).toBeInTheDocument()
  })

  it('shows live pulse dot when auto-open', () => {
    render(
      <ThinkingAccordion
        events={deltas('hi')}
        isLatest
        isStreaming
      />,
    )
    expect(screen.getByTestId('thinking-accordion-pulse')).toBeInTheDocument()
  })

  it('does NOT auto-open when isLatest only (stream stopped)', () => {
    render(
      <ThinkingAccordion
        events={deltas('done')}
        isLatest
        isStreaming={false}
      />,
    )
    expect(screen.getByTestId('thinking-accordion').getAttribute('data-state')).toBe('collapsed')
  })

  it('does NOT auto-open when isStreaming only (group not latest)', () => {
    render(
      <ThinkingAccordion
        events={deltas('background')}
        isLatest={false}
        isStreaming
      />,
    )
    expect(screen.getByTestId('thinking-accordion').getAttribute('data-state')).toBe('collapsed')
  })

  it('hides live pulse when not auto-open', () => {
    render(
      <ThinkingAccordion
        events={deltas('hi')}
        isLatest
        isStreaming={false}
      />,
    )
    expect(screen.queryByTestId('thinking-accordion-pulse')).not.toBeInTheDocument()
  })
})


describe('ThinkingAccordion — manual toggle', () => {
  it('user click expands a collapsed accordion', () => {
    render(
      <ThinkingAccordion
        events={deltas('expand-me')}
        isLatest={false}
        isStreaming={false}
      />,
    )
    fireEvent.click(screen.getByTestId('thinking-accordion-toggle'))
    expect(screen.getByText('expand-me')).toBeInTheDocument()
  })

  it('user click collapses an auto-opened accordion', () => {
    render(
      <ThinkingAccordion
        events={deltas('streaming-content')}
        isLatest
        isStreaming
      />,
    )
    fireEvent.click(screen.getByTestId('thinking-accordion-toggle'))
    expect(screen.queryByText('streaming-content')).not.toBeInTheDocument()
  })

  it('manual close stays collapsed even when streaming continues (user override sticks)', () => {
    const { rerender } = render(
      <ThinkingAccordion
        events={deltas('first')}
        isLatest
        isStreaming
      />,
    )
    // Auto-open active; user collapses.
    fireEvent.click(screen.getByTestId('thinking-accordion-toggle'))
    expect(screen.getByTestId('thinking-accordion').getAttribute('data-state')).toBe('collapsed')

    // More deltas land while still streaming and still latest — auto-state
    // would have wanted to keep it open. User override should keep it closed.
    rerender(
      <ThinkingAccordion
        events={deltas('first', 'second')}
        isLatest
        isStreaming
      />,
    )
    expect(screen.getByTestId('thinking-accordion').getAttribute('data-state')).toBe('collapsed')
  })

  it('manual open stays open after streaming ends', () => {
    const { rerender } = render(
      <ThinkingAccordion
        events={deltas('content')}
        isLatest={false}
        isStreaming={false}
      />,
    )
    fireEvent.click(screen.getByTestId('thinking-accordion-toggle'))
    rerender(
      <ThinkingAccordion
        events={deltas('content')}
        isLatest={false}
        isStreaming={false}
      />,
    )
    expect(screen.getByTestId('thinking-accordion').getAttribute('data-state')).toBe('open')
  })
})
