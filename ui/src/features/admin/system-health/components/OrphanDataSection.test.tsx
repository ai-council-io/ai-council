import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AxiosError, type AxiosResponse } from 'axios'

import type { OrphanDataReport, OrphanScope } from '../api/use-orphan-data'

let report: { data?: OrphanDataReport; isLoading: boolean; isError: boolean }
const purgeMutate = vi.fn()
const toastSuccess = vi.fn()
const toastError = vi.fn()

vi.mock('../api/use-orphan-data', () => ({
  useOrphanData: () => report,
  usePurgeOrphan: () => ({ mutate: purgeMutate, isPending: false }),
}))
vi.mock('sonner', () => ({
  toast: {
    success: (...args: unknown[]) => toastSuccess(...args),
    error: (...args: unknown[]) => toastError(...args),
  },
}))

import { OrphanDataSection } from './OrphanDataSection'

const OLD = '0a8f1c52-6b1e-4d0f-9d5e-3f9a1b2c4d5e'
const AUTHORED = '058d2152-0000-4000-8000-000000000000'

function scope(over: Partial<OrphanScope> = {}): OrphanScope {
  return {
    project_id: OLD,
    nodes: 78_204,
    overlay_nodes: 78_204,
    analysis_nodes: 0,
    authored_nodes: 0,
    last_write: '2026-09-01T10:00:00',
    nodes_by_kind: { Function: 50_000, Class: 28_204 },
    verdict: 'purgeable',
    reason: 'quiet for 27 days; nothing anyone wrote',
    ...over,
  }
}

function looked(over: Partial<OrphanDataReport> = {}): OrphanDataReport {
  return {
    swept: true,
    swept_at: new Date().toISOString(),
    interval_seconds: 21_600,
    failure: null,
    scopes_seen: 22,
    live_projects: 4,
    orphans: [],
    ...over,
  }
}

beforeEach(() => {
  report = { data: looked(), isLoading: false, isError: false }
  purgeMutate.mockReset()
  toastSuccess.mockReset()
  toastError.mockReset()
})

describe('OrphanDataSection (ADR-180)', () => {
  it('says it could not read the report, not that nothing is left behind', () => {
    report = { data: undefined, isLoading: false, isError: true }
    render(<OrphanDataSection />)
    expect(screen.getByText(/could not be read/i)).toBeInTheDocument()
    expect(screen.queryByText(/nothing is left behind/i)).toBeNull()
  })

  it('tells "never looked" apart from "looked and found nothing"', () => {
    report = { data: looked({ swept: false, swept_at: null }), isLoading: false, isError: false }
    render(<OrphanDataSection />)
    expect(screen.getByText(/has not looked yet/i)).toBeInTheDocument()
    expect(screen.queryByText(/nothing is left behind/i)).toBeNull()
  })

  it('says a finished look found nothing, with what it looked at', () => {
    render(<OrphanDataSection />)
    expect(screen.getByText(/nothing is left behind/i)).toBeInTheDocument()
    expect(screen.getByTestId('orphan-ledger')).toHaveTextContent('22')
  })

  it('does not call a look that stopped early clean', () => {
    report = {
      data: looked({ failure: 'graph-service did not answer the listing' }),
      isLoading: false,
      isError: false,
    }
    render(<OrphanDataSection />)
    expect(screen.getByText(/stopped early/i)).toBeInTheDocument()
    expect(screen.getByText('graph-service did not answer the listing')).toBeInTheDocument()
    expect(screen.queryByText(/nothing is left behind/i)).toBeNull()
  })

  it('lists each scope with its size, kinds, age and the sweep’s own reason', () => {
    report = {
      data: looked({
        orphans: [
          scope(),
          scope({
            project_id: AUTHORED,
            nodes: 43,
            authored_nodes: 43,
            last_write: null,
            nodes_by_kind: { KnowledgeEntry: 14, Convention: 29 },
            verdict: 'has_authored',
            reason: 'holds 43 authored node(s)',
          }),
        ],
      }),
      isLoading: false,
      isError: false,
    }
    render(<OrphanDataSection />)
    const rows = screen.getAllByTestId('orphan-row')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent(OLD)
    expect(rows[0]).toHaveTextContent('78,204')
    expect(rows[0]).toHaveTextContent('Function')
    expect(rows[1]).toHaveTextContent('holds 43 authored node(s)')
    // No write time is an unknown age — never printed as a date.
    expect(rows[1]).toHaveTextContent(/no write time/i)
  })

  it('offers a purge only where the sweep judged it safe, and confirms first', async () => {
    report = {
      data: looked({
        orphans: [scope(), scope({ project_id: AUTHORED, verdict: 'has_authored' })],
      }),
      isLoading: false,
      isError: false,
    }
    render(<OrphanDataSection />)
    const buttons = screen.getAllByRole('button', { name: /^purge/i })
    expect(buttons).toHaveLength(1)

    fireEvent.click(buttons[0])
    const confirm = await waitFor(() => screen.getByRole('button', { name: /purge 78,204 nodes/i }))
    fireEvent.click(confirm)
    expect(purgeMutate).toHaveBeenCalledWith(OLD, expect.anything())
  })

  it('shows the orchestrator’s refusal in its own words', async () => {
    purgeMutate.mockImplementation((_id, opts) =>
      opts.onError(
        new AxiosError('Request failed', 'ERR_BAD_REQUEST', undefined, undefined, {
          status: 409,
          data: { detail: 'not purged — the scope holds 43 authored nodes' },
        } as AxiosResponse),
      ),
    )
    report = { data: looked({ orphans: [scope()] }), isLoading: false, isError: false }
    render(<OrphanDataSection />)
    fireEvent.click(screen.getByRole('button', { name: /^purge/i }))
    fireEvent.click(await waitFor(() => screen.getByRole('button', { name: /purge 78,204 nodes/i })))
    expect(toastError).toHaveBeenCalledWith('not purged — the scope holds 43 authored nodes')
  })

  it('names what it does not look at, where it is read', () => {
    render(<OrphanDataSection />)
    // Vector points are the reconcile's (section «Vector index», ADR-191), and the sentence says
    // where they went — by the section's name, which stands beside it on the Data tab.
    expect(screen.getByTestId('orphan-blind-spot')).toHaveTextContent(/Vector index check below/)
  })
})
