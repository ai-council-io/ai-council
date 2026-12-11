import { describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import type { ModelTokens, TurnCompleteEvent } from '../types/chat-events'
import { TokenBreakdownModal } from './TokenBreakdownModal'


const model = (name: string, counts: Partial<ModelTokens>): ModelTokens => ({
  model: name, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_creation_tokens: 0,
  cache_creation_five_minute_tokens: 0, cache_creation_one_hour_tokens: 0, thinking_tokens: 0, ...counts,
})


describe('TokenBreakdownModal', () => {
  it('reads each kind per model, with an all-models column when there are several', () => {
    const event: TurnCompleteEvent = {
      type: 'turn_complete',
      duration_ms: 12_100,
      tokens: {
        reported: true,
        models: [
          model('claude-sonnet-5-5', { output_tokens: 3_400, thinking_tokens: 900, cache_creation_tokens: 4_000,
            cache_creation_one_hour_tokens: 4_000 }),
          model('claude-haiku-4-5', { output_tokens: 600 }),
        ],
      },
    }
    render(<TokenBreakdownModal event={event} onClose={vi.fn()} />)
    const table = screen.getByTestId('token-breakdown-table')
    expect(within(table).getByText('claude-sonnet-5-5')).toBeInTheDocument()
    expect(within(table).getByText('All models')).toBeInTheDocument()
    const output = screen.getByTestId('token-row-output_tokens')
    expect(output).toHaveTextContent('3.4k')
    expect(output).toHaveTextContent('900 thinking')
    expect(output).toHaveTextContent('4k')  // all models
    expect(screen.getByTestId('token-row-cache_creation_tokens')).toHaveTextContent('1 h')
    expect(screen.getByTestId('token-breakdown-modal')).not.toHaveTextContent('$')
  })

  it('says a turn nobody measured is not counted, instead of a table of zeros', () => {
    render(
      <TokenBreakdownModal
        event={{ type: 'turn_complete', duration_ms: 10, tokens: { reported: false, models: [] } }}
        onClose={vi.fn()}
      />,
    )
    expect(screen.getByTestId('token-breakdown-unreported')).toHaveTextContent('did not report')
    expect(screen.queryByTestId('token-breakdown-table')).not.toBeInTheDocument()
  })

  it('renders nothing while no turn is selected', () => {
    render(<TokenBreakdownModal event={null} onClose={vi.fn()} />)
    expect(screen.queryByTestId('token-breakdown-modal')).not.toBeInTheDocument()
  })
})
