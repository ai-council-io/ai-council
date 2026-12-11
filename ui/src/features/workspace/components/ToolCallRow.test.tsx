import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import type { ToolResultEvent, ToolStartEvent } from '../types/chat-events'
import { ToolCallRow } from './ToolCallRow'


function start(id: string, tool: string, input: Record<string, unknown> = {}): ToolStartEvent {
  return { type: 'tool_start', id, tool, input }
}


function result(id: string, content = 'ok', isError = false): ToolResultEvent {
  return { type: 'tool_result', id, content, isError, councilNotice: false }
}


function councilNotice(id: string, tool: string): ToolResultEvent {
  return {
    type: 'tool_result',
    id,
    content: `PreToolUse:${tool} hook error: [AI Council hook notice — not ${tool} output]\nline 2\nline 3`,
    isError: true,
    councilNotice: true,
  }
}


describe('ToolCallRow — a call an AI Council hook held back', () => {
  it('is a quiet notice, not an error', () => {
    render(<ToolCallRow start={start('a', 'Read', { file_path: '/x.py' })} result={councilNotice('a', 'Read')} />)
    expect(screen.getByTestId('tool-call-a').getAttribute('data-state')).toBe('council-notice')
    expect(screen.queryByLabelText('error')).not.toBeInTheDocument()
    expect(screen.getByLabelText('AI Council notice')).toBeInTheDocument()
    const slab = screen.getByTestId('tool-result-a')
    expect(slab.className).not.toMatch(/destructive/)
    expect(slab).toHaveTextContent('AI Council notice · 3 lines')
    expect(slab).not.toHaveTextContent('Error')
  })

  it('keeps the text one click away', () => {
    render(<ToolCallRow start={start('a', 'Read')} result={councilNotice('a', 'Read')} />)
    fireEvent.click(screen.getByTestId('tool-result-toggle-a'))
    expect(screen.getByTestId('tool-call-a').querySelector('pre')!.textContent).toMatch(/AI Council hook notice/)
  })

  it('an edit the hook held back is neither "Edited" nor "Edit failed" — nothing was edited', () => {
    render(<ToolCallRow start={start('a', 'Edit', { file_path: '/x.py' })} result={councilNotice('a', 'Edit')} />)
    expect(screen.queryByTestId('diff-summary-a')).not.toBeInTheDocument()
    expect(screen.queryByText('Edit failed')).not.toBeInTheDocument()
    expect(screen.getByTestId('tool-result-a')).toHaveTextContent('AI Council notice')
  })
})


describe('ToolCallRow — in-flight (no result yet)', () => {
  it('renders amber pill with pulse dot', () => {
    render(<ToolCallRow start={start('a', 'Read', { file_path: '/x.py' })} />)
    expect(screen.getByTestId('tool-pill-pulse')).toBeInTheDocument()
    expect(screen.getByText('/x.py')).toBeInTheDocument()
  })

  it('shows the action verb when in-flight', () => {
    render(<ToolCallRow start={start('a', 'Read', { file_path: '/x.py' })} />)
    expect(screen.getByText('Reading')).toBeInTheDocument()
  })

  it('data-state="in-flight" attribute on wrapper', () => {
    render(<ToolCallRow start={start('a', 'Read')} />)
    expect(screen.getByTestId('tool-call-a').getAttribute('data-state')).toBe('in-flight')
  })
})


describe('ToolCallRow — completed non-edit-class', () => {
  it('shows tool name (not verb) once done', () => {
    render(
      <ToolCallRow
        start={start('a', 'Read', { file_path: '/x.py' })}
        result={result('a', 'line1\nline2')}
      />,
    )
    expect(screen.getByText('Read')).toBeInTheDocument()
    // Verb hidden when done.
    expect(screen.queryByText('Reading')).not.toBeInTheDocument()
  })

  it('renders collapsed result slab', () => {
    render(
      <ToolCallRow
        start={start('a', 'Read')}
        result={result('a', 'line1\nline2\nline3')}
      />,
    )
    expect(screen.getByText(/3 lines/i)).toBeInTheDocument()
    expect(screen.queryByText('line1')).not.toBeInTheDocument()
  })

  it('expands the slab on toggle click', () => {
    render(
      <ToolCallRow
        start={start('a', 'Bash')}
        result={result('a', 'first\nsecond')}
      />,
    )
    fireEvent.click(screen.getByTestId('tool-result-toggle-a'))
    const pre = screen.getByTestId('tool-call-a').querySelector('pre')
    expect(pre).not.toBeNull()
    expect(pre!.textContent).toMatch(/first/)
    expect(pre!.textContent).toMatch(/second/)
  })

  it('paints destructive tint when isError', () => {
    render(
      <ToolCallRow
        start={start('a', 'Bash')}
        result={result('a', 'boom', true)}
      />,
    )
    expect(screen.getByTestId('tool-call-a').getAttribute('data-state')).toBe('error')
    const slab = screen.getByTestId('tool-result-a')
    expect(slab.className).toMatch(/destructive/)
  })

  it('done indicator (check icon) when ok', () => {
    render(
      <ToolCallRow
        start={start('a', 'Read')}
        result={result('a', 'ok')}
      />,
    )
    expect(screen.getByLabelText('done')).toBeInTheDocument()
  })

  it('error indicator (x icon) when isError', () => {
    render(
      <ToolCallRow
        start={start('a', 'Read')}
        result={result('a', 'boom', true)}
      />,
    )
    expect(screen.getByLabelText('error')).toBeInTheDocument()
  })
})


describe('ToolCallRow — completed edit-class', () => {
  it('renders diff summary card for Edit tool with parseable result', () => {
    render(
      <ToolCallRow
        start={start('a', 'Edit', { file_path: '/x.py' })}
        result={result('a', '1 file changed, 12 insertions(+), 4 deletions(-)')}
      />,
    )
    expect(screen.getByTestId('diff-summary-a')).toBeInTheDocument()
    expect(screen.getByText('+12')).toBeInTheDocument()
    expect(screen.getByText('−4')).toBeInTheDocument()
    expect(screen.getByText(/1 file/)).toBeInTheDocument()
  })

  it('does NOT render the standard line-count slab for edit-class', () => {
    render(
      <ToolCallRow
        start={start('a', 'Edit', { file_path: '/x.py' })}
        result={result('a', '1 file changed, +5 / -2')}
      />,
    )
    // Standard slab uses tool-result-<id> testid; diff card uses
    // diff-summary-<id>. Edit-class results render the latter only.
    expect(screen.queryByTestId('tool-result-a')).not.toBeInTheDocument()
  })

  it('falls back to "modified" placeholder when no parseable diff', () => {
    render(
      <ToolCallRow
        start={start('a', 'Edit', { file_path: '/x.py' })}
        result={result('a', 'completed successfully')}
      />,
    )
    // No numbers to parse: the card still says the file was edited, and marks
    // the counts as unknown rather than drawing "+0 / −0" — quietly, since
    // Claude's edit replies never carry counts and the words were on every row.
    expect(screen.getByText('Edited')).toBeInTheDocument()
    expect(screen.getByTitle(/line counts unknown/i)).toHaveTextContent('—')
    expect(screen.queryByText('+0')).not.toBeInTheDocument()
  })

  it('Write tool also renders diff card', () => {
    render(
      <ToolCallRow
        start={start('a', 'Write', { file_path: '/new.py' })}
        result={result('a', '+42 / -0')}
      />,
    )
    expect(screen.getByTestId('diff-summary-a')).toBeInTheDocument()
    expect(screen.getByText('+42')).toBeInTheDocument()
  })

  it('click on diff card invokes onJumpToDiff callback', () => {
    const onJump = vi.fn()
    render(
      <ToolCallRow
        start={start('a', 'Edit', { file_path: '/x.py' })}
        result={result('a', '+5 / -2')}
        onJumpToDiff={onJump}
      />,
    )
    fireEvent.click(screen.getByTestId('diff-summary-a'))
    expect(onJump).toHaveBeenCalledWith('a')
  })

  it('diff card is disabled when no onJumpToDiff provided', () => {
    render(
      <ToolCallRow
        start={start('a', 'Edit')}
        result={result('a', '+1 / -1')}
      />,
    )
    const card = screen.getByTestId('diff-summary-a') as HTMLButtonElement
    expect(card.disabled).toBe(true)
  })

  it('isError on Edit tool still renders diff card with destructive tint', () => {
    render(
      <ToolCallRow
        start={start('a', 'Edit', { file_path: '/x.py' })}
        result={result('a', 'failed mid-way', true)}
      />,
    )
    expect(screen.getByText('Edit failed')).toBeInTheDocument()
    expect(screen.queryByText(/line counts unknown/i)).not.toBeInTheDocument()
  })
})
