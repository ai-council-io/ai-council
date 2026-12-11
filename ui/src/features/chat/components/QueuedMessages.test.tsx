import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueuedMessages } from './QueuedMessages'

describe('QueuedMessages', () => {
  it('says each waiting message is read at Claude’s next step, in the order they came', () => {
    render(
      <QueuedMessages
        messages={[
          { role: 'user', content: 'first', promptRequestId: 'b', queued: true },
          { role: 'user', content: 'second', promptRequestId: 'c', queued: true },
        ]}
      />,
    )
    const items = screen.getAllByTestId('queued-message')
    expect(items.map((li) => li.textContent)).toEqual([
      'Queued — Claude reads it at its next stepfirst',
      'Queued — Claude reads it at its next stepsecond',
    ])
    expect(screen.getByRole('list', { name: 'Messages waiting for Claude' })).toBeInTheDocument()
  })

  it('renders nothing when nothing waits', () => {
    const { container } = render(<QueuedMessages messages={[]} />)
    expect(container).toBeEmptyDOMElement()
  })
})
