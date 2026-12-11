/**
 * The User column must name a person, or admit it cannot.
 *
 * It used to fall back to `client_name` whenever `user_name` was missing, so a
 * list of sessions run by one developer rendered as a column of "claude-code" —
 * an answer to "what was running", printed under a heading that asks "who".
 * Nothing looked broken, which is why it stood: substituting a plausible value
 * for a missing one is indistinguishable from having the value.
 */
import { render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { SessionTable } from './McpLivePage'
import type { ActiveSessionSummary } from '../types/telemetry'

function session(over: Partial<ActiveSessionSummary> = {}): ActiveSessionSummary {
  return {
    session_id: 'abcdef012345-tail',
    project_id: 'p-1',
    user_id: 'u-1',
    user_name: 'dev@example.com',
    client_name: 'claude-code',
    started_at: 1_787_000_000,
    last_activity_at: 1_787_000_100,
    tool_calls_so_far: 3,
    edited_files_count: 2,
    latency_p50_ms: 10,
    latency_p95_ms: 20,
    latency_max_ms: 30,
    dropped_events: 0,
    ...over,
  }
}

function row() {
  return within(screen.getAllByRole('row')[1])
}

describe('SessionTable — the User column', () => {
  it('names the person, and still shows what they ran', () => {
    render(<SessionTable sessions={[session()]} onSelect={vi.fn()} />)

    expect(row().getByText('dev@example.com')).toBeInTheDocument()
    // The client is kept: it answers a different question, and keeping both
    // is what stops one from standing in for the other.
    expect(row().getByText('claude-code')).toBeInTheDocument()
  })

  it('says unknown rather than printing the client as a person', () => {
    render(
      <SessionTable sessions={[session({ user_name: null })]} onSelect={vi.fn()} />,
    )

    expect(row().getByText('unknown')).toBeInTheDocument()
    // Present, but as the client — never as the answer to "who".
    expect(row().getByText('claude-code')).toBeInTheDocument()
  })
})

describe('SessionTable — the row states its own coverage (AF-371)', () => {
  it('marks a session whose span overlaps a recorded gap', () => {
    render(
      <SessionTable
        sessions={[session({ tool_calls_so_far: 5, dropped_events: 17 })]}
        onSelect={vi.fn()}
      />,
    )

    // Beside the number it qualifies, not in a column of its own: the count is of
    // this session's raw rows, so the loss lowered it and moved the latencies too.
    const cell = row().getByTestId('session-dropped-badge')
    expect(cell).toHaveTextContent('17 lost')
    expect(row().getByText('5')).toBeInTheDocument()
  })

  it('stays silent when nothing was lost', () => {
    render(<SessionTable sessions={[session()]} onSelect={vi.fn()} />)

    // A permanent "0 lost" is a line the eye learns to skip — and would be skipped
    // on the day it moved. Same reason the sibling panel renders it only non-zero.
    expect(row().queryByTestId('session-dropped-badge')).toBeNull()
  })
})
