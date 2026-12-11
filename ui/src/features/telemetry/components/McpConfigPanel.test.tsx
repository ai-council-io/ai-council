/**
 * Modes belong to MCP sessions (ADR-192). The panel describes what a NEW session gets and
 * lists the open sessions that chose another tool set — never a server-wide mode, which no
 * longer exists and which, while it did, hid one agent's `review` from everyone's view of
 * who had switched.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { McpConfigPanel } from './McpConfigPanel'

vi.mock('../api/telemetryApi', () => ({
  getMcpConfig: vi.fn(),
}))

const { getMcpConfig } = await import('../api/telemetryApi')

function wrap(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

const HIDDEN = ['batch_store_knowledge', 'store_knowledge', 'update_knowledge']

function respond(sessions: Awaited<ReturnType<typeof getMcpConfig>>['sessions_with_own_view']) {
  vi.mocked(getMcpConfig).mockResolvedValue({
    profile: 'dev',
    context: 'standalone',
    modes_scope: 'session',
    active_tools: ['get_knowledge', 'store_knowledge', 'switch_mode'],
    total_registered: 55,
    active_tool_count: 55,
    sessions_with_own_view: sessions,
    available_profiles: ['all', 'dev', 'minimal', 'ops', 'review'],
  })
}

describe('McpConfigPanel', () => {
  beforeEach(() => vi.clearAllMocks())

  it('lists a session that switched, with its modes and how much of the set it kept', async () => {
    respond([
      {
        session: '3ed65ecf',
        context: 'standalone',
        profile: 'dev',
        modes: ['review'],
        visible_tool_count: 40,
        hidden_tools: HIDDEN,
        since: new Date(Date.now() - 5 * 60_000).toISOString(),
      },
    ])
    wrap(<McpConfigPanel />)

    await waitFor(() => expect(screen.getByText('3ed65ecf')).toBeInTheDocument())
    expect(screen.getByText('review')).toBeInTheDocument()
    expect(screen.getByText('40 of 55 tools')).toBeInTheDocument()
    expect(screen.getByText('switched 5m ago')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: '40 of 55 tools visible' })).toBeInTheDocument()

    // Hidden tools stay folded until asked for.
    expect(screen.queryByText('update_knowledge')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show the 3 hidden tools' }))
    for (const tool of HIDDEN) expect(screen.getByText(tool)).toBeInTheDocument()
  })

  it('says in words that no session switched, rather than showing nothing', async () => {
    respond([])
    wrap(<McpConfigPanel />)

    await waitFor(() =>
      expect(
        screen.getByText('Every session sees the full set. No open session has switched modes.'),
      ).toBeInTheDocument(),
    )
    expect(screen.getByTestId('sessions-with-own-tools')).toHaveTextContent('0')
  })

  it('never presents a mode as the server’s', async () => {
    respond([])
    wrap(<McpConfigPanel />)

    await waitFor(() => expect(screen.getByText('Default context')).toBeInTheDocument())
    expect(screen.getByText(/Modes are chosen per session/)).toBeInTheDocument()
    expect(screen.queryByText('No active modes')).not.toBeInTheDocument()
  })

  it('says why the configuration is missing when the server did not answer', async () => {
    vi.mocked(getMcpConfig).mockRejectedValue(new Error('MCP server config unavailable'))
    wrap(<McpConfigPanel />)

    await waitFor(() =>
      expect(screen.getByText(/could not be read/)).toBeInTheDocument(),
    )
  })
})
