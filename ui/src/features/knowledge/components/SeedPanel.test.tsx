/**
 * The seed panel: fill the base from repository history, and say what the runs did (AF-3).
 *
 * The behaviours under test are the ones that decide whether the reader draws a TRUE
 * conclusion:
 *
 * - a run that stopped at its cap must not read like one that covered the whole history,
 *   and a run that never reached the forge must not read like either — `history_truncated`
 *   is a TRI-STATE for exactly that, and is worth nothing unless all three are rendered.
 *   The field it replaced was a count bounded to 0 or 1 whose name promised a quantity, so
 *   the panel printed "1 beyond the cap" for a repository with 5 705 merges left outside
 *   the window, and printed nothing at all for a run that never looked (audit AF-71);
 * - "started" and "already running" must not read the same, or an operator presses again;
 * - a refusal must carry the server's reason, because "no forge repository" and "no owner
 *   with credentials" have different fixes and neither is "try again".
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { AxiosError } from 'axios'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { SeedPanel } from './SeedPanel'

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}))

const toasts: { success: string[]; error: string[] } = { success: [], error: [] }
vi.mock('sonner', () => ({
  toast: {
    success: (m: string) => toasts.success.push(m),
    error: (m: string) => toasts.error.push(m),
  },
}))

const { apiClient } = await import('@/lib/api-client')

function run(over: Record<string, unknown> = {}) {
  return {
    id: 'r-1',
    repository_id: 'repo-1',
    provider: 'gitlab',
    provider_repo_id: '42',
    status: 'succeeded',
    captured: 3,
    already_captured: 0,
    failed_units: 0,
    history_truncated: false,
    reason: '',
    triggered_by: 'sweep',
    started_at: new Date().toISOString(),
    finished_at: new Date().toISOString(),
    ...over,
  }
}

function wrap(node: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>)
}

describe('SeedPanel', () => {
  beforeEach(() => {
    vi.mocked(apiClient.get).mockReset()
    vi.mocked(apiClient.post).mockReset()
    vi.mocked(apiClient.get).mockResolvedValue({ data: { runs: [] } } as never)
    toasts.success.length = 0
    toasts.error.length = 0
  })

  it('reports what a run captured', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: { runs: [run({ captured: 3, already_captured: 2 })] },
    } as never)

    wrap(<SeedPanel projectId="p-1" canEdit />)

    await waitFor(() => {
      expect(screen.getByText(/3 new/)).toBeInTheDocument()
    })
    expect(screen.getByText(/2 already captured/)).toBeInTheDocument()
  })

  it('says the history was cut short, without inventing how much', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: { runs: [run({ captured: 100, history_truncated: true })] },
    } as never)

    wrap(<SeedPanel projectId="p-1" canEdit />)

    await waitFor(() => {
      expect(screen.getByText(/stopped at the cap/)).toBeInTheDocument()
    })
    // The seed asks the forge for one row past its cap, so no number here could be
    // true. A digit in this cell would be the defect AF-71 removed.
    expect(screen.queryByText(/\d+ beyond the cap/)).not.toBeInTheDocument()
  })

  it('does not mention the cap when the whole history was covered', async () => {
    // The control case: without it the test above passes on a panel that always
    // prints the phrase.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: { runs: [run({ history_truncated: false })] },
    } as never)

    wrap(<SeedPanel projectId="p-1" canEdit />)

    await waitFor(() => expect(screen.getByText(/3 new/)).toBeInTheDocument())
    expect(screen.queryByText(/stopped at the cap/)).not.toBeInTheDocument()
    expect(screen.queryByText(/coverage not measured/)).not.toBeInTheDocument()
  })

  it('says coverage was not measured rather than staying quiet', async () => {
    // The third state, and the one a boolean cannot hold. `null` means the run never
    // enumerated the history: printing nothing here would let it read exactly like the
    // control above, which is a claim of complete coverage nobody made.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: { runs: [run({ history_truncated: null })] },
    } as never)

    wrap(<SeedPanel projectId="p-1" canEdit />)

    await waitFor(() => {
      expect(screen.getByText(/coverage not measured/)).toBeInTheDocument()
    })
    expect(screen.queryByText(/stopped at the cap/)).not.toBeInTheDocument()
  })

  it('shows a failed run in its own words rather than as zeros', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        runs: [run({ status: 'failed', captured: 0, reason: 'forge unreachable' })],
      },
    } as never)

    wrap(<SeedPanel projectId="p-1" canEdit />)

    await waitFor(() => {
      expect(screen.getByText(/forge unreachable/)).toBeInTheDocument()
    })
  })

  it('tells a started run apart from one it joined', async () => {
    vi.mocked(apiClient.post).mockResolvedValue({
      data: { workflow_id: 'w', started: false, repositories: 2 },
    } as never)

    wrap(<SeedPanel projectId="p-1" canEdit />)
    fireEvent.click(screen.getByRole('button', { name: /fill from history/i }))

    await waitFor(() => expect(toasts.success).toHaveLength(1))
    expect(toasts.success[0]).toMatch(/already going/i)
  })

  it('passes the server refusal through instead of a generic failure', async () => {
    // Shaped as a real axios rejection, because `extractApiError` reads the server's
    // `detail` only when `axios.isAxiosError` says so — a hand-rolled object would
    // pass this test while the real refusal reached the user as "Request failed".
    const refusal = new AxiosError(
      'Request failed with status code 409',
      'ERR_BAD_REQUEST',
      undefined,
      null,
      {
        status: 409,
        statusText: 'Conflict',
        headers: {},
        config: { headers: {} },
        data: {
          detail: {
            error: 'nothing_to_seed',
            message: 'This project has no forge repository',
          },
        },
      } as never,
    )
    vi.mocked(apiClient.post).mockRejectedValue(refusal as never)

    wrap(<SeedPanel projectId="p-1" canEdit />)
    fireEvent.click(screen.getByRole('button', { name: /fill from history/i }))

    await waitFor(() => expect(toasts.error).toHaveLength(1))
    expect(toasts.error[0]).toMatch(/no forge repository/i)
  })
})
