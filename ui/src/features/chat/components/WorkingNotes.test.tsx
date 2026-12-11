import { describe, expect, it } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { MessageBubble } from './MessageBubble'
import { StreamingBubble } from './StreamingBubble'
import type { ChatMessage, ToolCallInfo } from '../types'

const CALL: ToolCallInfo = { id: 't1', tool: 'Bash', input: {}, status: 'completed' }
const NOTE = 'Read two of six files, moving on to the next.'
const ANSWER = 'The sum is 79.'

/**
 * What the model said while it worked is shown, and shown apart from the answer: a person who
 * asked "how is it going?" mid-turn reads the reply there without expanding anything
 * (knowledge/note/3456d30b406c4a5e8be1d506aef10df7).
 */
describe('Working notes', () => {
  const message: ChatMessage = { role: 'assistant', content: ANSWER, activity: [NOTE], toolCalls: [CALL] }

  it.each([
    ['a settled answer', () => render(<MessageBubble message={message} />)],
    ['a streaming answer', () => render(<StreamingBubble message={message} />)],
  ])('are visible in %s without expanding the tool block', (_name, draw) => {
    draw()
    const notes = screen.getByTestId('working-notes')
    expect(within(notes).getByText('While working')).toBeInTheDocument()
    expect(notes).toHaveTextContent(NOTE)
    expect(notes).not.toHaveTextContent(ANSWER)
  })

  it('stand before the tool block, and the answer after both', () => {
    render(<MessageBubble message={message} />)
    const notes = screen.getByTestId('working-notes')
    const tools = screen.getByRole('button', { name: /1 tool call/i })
    const answer = screen.getByText(ANSWER)
    expect(notes.compareDocumentPosition(tools) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(tools.compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('render the markdown the model writes in them', () => {
    render(<MessageBubble message={{ role: 'assistant', content: '', activity: ['In n1.txt — **59**.'] }} />)
    const notes = screen.getByTestId('working-notes')
    expect(within(notes).getByText('59').tagName).toBe('STRONG')
  })

  it('are absent when the model said nothing while working', () => {
    render(<MessageBubble message={{ role: 'assistant', content: ANSWER, toolCalls: [CALL] }} />)
    expect(screen.queryByTestId('working-notes')).not.toBeInTheDocument()
  })
})
