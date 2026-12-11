import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import type { ToolCallInfo } from '../types'
import { ToolCallsSummary } from './ToolCallBlock'


const NOTICE = 'PreToolUse:Read hook error: [AI Council hook notice — not Read output]\nThis message was produced by…'

function call(id: string, status: ToolCallInfo['status'], result = 'ok'): ToolCallInfo {
  return { id, tool: 'Read', input: { file_path: `/${id}` }, result, isError: status !== 'completed', status }
}


describe('ToolCallsSummary — a call an AI Council hook held back', () => {
  const calls = [
    call('a', 'council-notice', NOTICE),
    call('b', 'completed'),
    call('c', 'error', 'Exit code 1'),
  ]

  it('is not counted with the failures', () => {
    render(<ToolCallsSummary calls={calls} />)
    expect(screen.getByLabelText('1 failed')).toBeInTheDocument()
    expect(screen.getByLabelText('1 completed')).toBeInTheDocument()
  })

  it('is counted quietly, under its own name', () => {
    render(<ToolCallsSummary calls={calls} />)
    const notices = screen.getByLabelText('1 AI Council notice')
    expect(notices.className).not.toMatch(/destructive/)
  })

  it('carries no red cross and no red text when expanded', () => {
    render(<ToolCallsSummary calls={[call('a', 'council-notice', NOTICE)]} />)
    fireEvent.click(screen.getByRole('button', { name: /1 tool call/ }))
    expect(screen.getByLabelText('AI Council notice')).toBeInTheDocument()
    expect(screen.queryByLabelText('failed')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Read/ }))
    const pre = screen.getByText(/AI Council hook notice/)
    expect(pre.className).not.toMatch(/destructive/)
  })

  it('a real failure keeps its red cross', () => {
    render(<ToolCallsSummary calls={[call('c', 'error', 'Exit code 1')]} />)
    fireEvent.click(screen.getByRole('button', { name: /1 tool call/ }))
    expect(screen.getByLabelText('failed')).toBeInTheDocument()
  })
})
