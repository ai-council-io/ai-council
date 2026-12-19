import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { AxiosError, AxiosHeaders } from 'axios'
import type { ReactNode } from 'react'
import { TicketsPage } from './TicketsPage'
import type { TicketListResponse, TicketSummary } from '../api/use-tickets'

/**
 * The Tickets page reaches every ticket of the project (ADR-203).
 *
 * Measured 2026-10-12 on keycloak: 4 126 tickets, the page read the newest 200 once and searched
 * them in the browser, and #53368 — 235th — could be neither scrolled to nor found. Here the
 * transport alone is a double: the page, its hooks, TanStack Query and the router are real, and
 * the double answers the listing the way the route does — a page, a total, the statuses.
 */

const get = vi.fn()
vi.mock('@/lib/api-client', () => ({ apiClient: { get: (...args: unknown[]) => get(...args) } }))
// The sources panel and the evidence section ask their own endpoints; neither is this page's
// subject.
vi.mock('./TicketSourcesSection', () => ({ TicketSourcesSection: () => null }))
vi.mock('./TicketEvidenceSection', () => ({ TicketEvidenceSection: () => null }))

const PID = 'p1'
const BASE = 4_126
const FAR = '53368'

function ticket(n: number): TicketSummary {
  return {
    fqn: `${PID}::ticket/github/${n}`, external_id: String(n), source_id: 'github',
    tracker: 'Issue', subject: `Ticket ${n}`, status: 'Open', priority: '', assignee: '',
    author: '', url: '', created_on: '', updated_on: '', distill_state: 'pending',
  }
}

function listing(params: Record<string, string | number>): TicketListResponse {
  const offset = Number(params.offset ?? 0)
  const limit = Number(params.limit ?? 100)
  const q = String(params.q ?? '')
  const statuses = [
    { status: 'Open', tickets: q ? 1 : 3_000 },
    { status: 'Closed', tickets: q ? 0 : 1_126 },
  ]
  if (q) {
    return {
      tickets: [ticket(Number(FAR))], total: 1, offset, limit, has_more: false,
      base_total: BASE, statuses,
    }
  }
  const total = params.status === 'Closed' ? 1_126 : BASE
  const rows = Array.from({ length: Math.min(limit, total - offset) }, (_, i) => ticket(90_000 - offset - i))
  return {
    tickets: rows, total, offset, limit, has_more: offset + rows.length < total,
    base_total: BASE, statuses,
  }
}

function notFound(): AxiosError {
  const headers = new AxiosHeaders()
  return new AxiosError('Request failed with status code 404', 'ERR_BAD_REQUEST', undefined, undefined, {
    status: 404, statusText: 'Not Found', headers, config: { headers }, data: { detail: 'Ticket not found' },
  })
}

beforeEach(() => {
  get.mockReset()
  get.mockImplementation(async (url: string, config?: { params?: Record<string, string | number> }) => {
    if (url === `/projects/${PID}/tickets`) return { data: listing(config?.params ?? {}) }
    if (url === `/projects/${PID}/tickets/${FAR}`) {
      return { data: { ...ticket(Number(FAR)), subject: 'Organizations Domain is broken', journals: [], attachments: [] } }
    }
    if (url.startsWith(`/projects/${PID}/tickets/`)) throw notFound()
    throw new Error(`unscripted GET ${url}`)
  })
})

function Address() {
  const location = useLocation()
  return <output data-testid="address">{location.pathname}{location.search}</output>
}

function renderPage(entry = `/projects/${PID}/tickets`): void {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrap = (node: ReactNode) => (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/projects/:id/tickets/:ticketId?" element={<>{node}<Address /></>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  )
  render(wrap(<TicketsPage />))
}

function listingCalls(): Record<string, string | number>[] {
  return get.mock.calls
    .filter(([url]) => url === `/projects/${PID}/tickets`)
    .map(([, config]) => (config as { params: Record<string, string | number> }).params)
}

describe('TicketsPage — every ticket is reachable (ADR-203)', () => {
  it('reads a page and says how much the project holds', async () => {
    renderPage()
    expect(await screen.findByText('#90000')).toBeInTheDocument()
    expect(screen.getByText('4,126 tickets')).toBeInTheDocument()
    expect(screen.getByText('Showing 100 of 4126')).toBeInTheDocument()
    expect(listingCalls()[0]).toMatchObject({ limit: 100, offset: 0 })
  })

  it('"Show more" asks the server for the next page', async () => {
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: /Show 100 more/ }))
    expect(await screen.findByText('#89900')).toBeInTheDocument()
    expect(listingCalls().at(-1)).toMatchObject({ offset: 100, limit: 100 })
  })

  it('a ticket number is searched by the server across every ticket', async () => {
    renderPage()
    await screen.findByText('#90000')
    fireEvent.change(screen.getByPlaceholderText(/Key, #number, subject/), { target: { value: `#${FAR}` } })
    expect(await screen.findByText(`#${FAR}`)).toBeInTheDocument()
    expect(listingCalls().at(-1)).toMatchObject({ q: `#${FAR}`, offset: 0 })
    expect(screen.getByText('1 of 4,126 tickets')).toBeInTheDocument()
  })

  it('a link opens its ticket although no loaded page holds it', async () => {
    renderPage(`/projects/${PID}/tickets/${FAR}`)
    expect(await screen.findByText('Organizations Domain is broken')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: new RegExp(`#${FAR}`) })).not.toBeInTheDocument()
  })

  it('a link to a ticket the project does not have says so', async () => {
    renderPage(`/projects/${PID}/tickets/7`)
    expect(await screen.findByText("Ticket #7 is not among this project's tickets.")).toBeInTheDocument()
  })

  it('opening a ticket puts it in the path, closing takes it out', async () => {
    renderPage()
    fireEvent.click(await screen.findByText('Ticket 90000'))
    await waitFor(() =>
      expect(screen.getByTestId('address')).toHaveTextContent(`/projects/${PID}/tickets/90000`),
    )
    expect(screen.getByTestId('address')).not.toHaveTextContent('ticket=')
    fireEvent.click(await screen.findByRole('button', { name: 'Close ticket detail' }))
    await waitFor(() =>
      expect(screen.getByTestId('address')).toHaveTextContent(new RegExp(`^/projects/${PID}/tickets$`)),
    )
  })

  it('an old ?ticket= link becomes the ticket path, keeping its other parameters', async () => {
    renderPage(`/projects/${PID}/tickets?ticket=${FAR}&view=wide`)
    expect(await screen.findByText('Organizations Domain is broken')).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.getByTestId('address')).toHaveTextContent(
        `/projects/${PID}/tickets/${FAR}?view=wide`,
      ),
    )
    expect(screen.getByTestId('address')).not.toHaveTextContent('ticket=')
  })

  it('the status chips are the server’s, a zero stays, and a chip asks the server', async () => {
    renderPage()
    await screen.findByText('#90000')
    fireEvent.change(screen.getByPlaceholderText(/Key, #number, subject/), { target: { value: FAR } })
    await screen.findByText('1 of 4,126 tickets')
    const closed = screen.getByRole('button', { name: /^Closed\s*0$/ })
    expect(closed).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(closed)
    expect(closed).toHaveAttribute('aria-pressed', 'true')
    await waitFor(() => expect(listingCalls().at(-1)).toMatchObject({ status: 'Closed', q: FAR }))
  })
})

// Measured 2026-10-22 in Chrome on a Jira ticket in status Done: the panel drew "Progress 0%".
// Percent done is Redmine's field (`done_ratio`); GitHub and Jira have none, so every ticket of
// theirs reached the panel as 0 — a measurement nobody made, read beside "Done" as "nothing done".
describe('progress is shown only for a tracker that reports it', () => {
  function detailFor(source: string, extra: Record<string, unknown>) {
    get.mockImplementation(async (url: string, config?: { params?: Record<string, string | number> }) => {
      if (url === `/projects/${PID}/tickets`) return { data: listing(config?.params ?? {}) }
      if (url === `/projects/${PID}/tickets/${FAR}`) {
        return { data: { ...ticket(Number(FAR)), source_id: source, subject: 'Saving twice loses an edit',
                         journals: [], attachments: [], ...extra } }
      }
      throw new Error(`unscripted GET ${url}`)
    })
  }

  it.each(['github', 'jira'])('a %s ticket has no progress row', async (source) => {
    detailFor(source, { done_ratio: '0', status: 'Done' })
    renderPage(`/projects/${PID}/tickets/${FAR}`)
    expect(await screen.findByText('Saving twice loses an edit')).toBeInTheDocument()
    expect(screen.queryByText('Progress')).not.toBeInTheDocument()
    expect(screen.queryByText('0%')).not.toBeInTheDocument()
  })

  it('a Redmine ticket shows its percent done', async () => {
    detailFor('redmine', { done_ratio: '40' })
    renderPage(`/projects/${PID}/tickets/${FAR}`)
    expect(await screen.findByText('Saving twice loses an edit')).toBeInTheDocument()
    expect(screen.getByText('Progress')).toBeInTheDocument()
    expect(screen.getByText('40%')).toBeInTheDocument()
  })
})
