/**
 * The editor where an installation says what its tracker's statuses mean (ADR-112).
 *
 * Three properties, and the second is the one worth the characters:
 *
 * 1. the stored classification opens in the form — a form that opened empty over an
 *    existing mapping would be read as "nothing is set" and re-entered;
 * 2. an unclassified status shows WHAT the tracker will answer for it, in the choice
 *    itself. "Tracker decides" alone is the same silence the whole feature removes;
 * 3. saving sends the WHOLE mapping, so un-classifying a status is expressible.
 *
 * The control test is the last one: without it every assertion here passes on a form
 * that always sends what it read.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { StatusMappingEditor } from './StatusMappingEditor'
import type { ProjectTicketSource } from '../api/use-ticket-sources'

const mutate = vi.fn()

vi.mock('../api/use-ticket-sources', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/use-ticket-sources')>()
  return {
    ...actual,
    useTicketSourceStatuses: () => statusesResult,
    useSetTicketSourceStatusMapping: () => ({
      mutateAsync: mutate,
      isPending: false,
    }),
  }
})

let statusesResult: Record<string, unknown> = {}

function source(mapping: Record<string, string> = {}): ProjectTicketSource {
  return {
    id: 'src-1',
    project_id: 'p1',
    provider: 'redmine',
    base_url: 'https://redmine.example',
    project_identifier: 'proj',
    owner_id: 'u1',
    enabled: true,
    last_poll_status: 'OK',
    last_poll_error: '',
    last_polled_at: null,
    status_mapping: mapping as ProjectTicketSource['status_mapping'],
    // ADR-174: every binding the server lists carries its horizon and its counts.
    import_since: null,
    records_total: null,
    records_distilled: null,
    records_pending: null,
    records_to_reread: null,
  }
}

function renderEditor(mapping: Record<string, string> = {}, canEdit = true) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <StatusMappingEditor projectId="p1" source={source(mapping)} canEdit={canEdit} />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  mutate.mockReset()
  mutate.mockResolvedValue({ updated: true })
  statusesResult = {
    isPending: false,
    isError: false,
    data: {
      statuses: [
        { status_id: 12, status: 'Отклонён', is_closed: true, tickets: 4 },
        { status_id: 9, status: 'На приёмке', is_closed: false, tickets: 2 },
      ],
    },
  }
})

describe('the status meanings editor', () => {
  it('opens with what is already classified', () => {
    renderEditor({ '12': 'rejected' })

    expect(screen.getByLabelText('Meaning of Отклонён')).toHaveValue('rejected')
    expect(screen.getByLabelText('Meaning of На приёмке')).toHaveValue('')
  })

  it('says what the tracker will answer for an unclassified status', () => {
    renderEditor()

    expect(screen.getByText('Tracker decides (done)')).toBeInTheDocument()
    expect(screen.getByText('Tracker decides (open)')).toBeInTheDocument()
  })

  it('shows how many tickets carry each status', () => {
    renderEditor()

    expect(screen.getByText(/#12 · 4 tickets/)).toBeInTheDocument()
    expect(screen.getByText(/#9 · 2 tickets/)).toBeInTheDocument()
  })

  it('sends the whole mapping, including what was already stored', async () => {
    renderEditor({ '12': 'rejected' })

    fireEvent.change(screen.getByLabelText('Meaning of На приёмке'), {
      target: { value: 'awaiting_acceptance' },
    })
    fireEvent.click(screen.getByRole('button', { name: /save meanings/i }))

    await waitFor(() => expect(mutate).toHaveBeenCalled())
    expect(mutate.mock.calls[0][0]).toEqual({
      sourceId: 'src-1',
      mapping: { '12': 'rejected', '9': 'awaiting_acceptance' },
    })
  })

  it('THE CONTROL: un-classifying a status drops it from what is sent', async () => {
    renderEditor({ '12': 'rejected' })

    fireEvent.change(screen.getByLabelText('Meaning of Отклонён'), {
      target: { value: '' },
    })
    fireEvent.click(screen.getByRole('button', { name: /save meanings/i }))

    await waitFor(() => expect(mutate).toHaveBeenCalled())
    expect(mutate.mock.calls[0][0].mapping).toEqual({})
  })

  it('cannot be saved until something changed', () => {
    renderEditor({ '12': 'rejected' })

    expect(screen.getByRole('button', { name: /save meanings/i })).toBeDisabled()
  })

  it('says plainly when there is nothing to classify yet', () => {
    statusesResult = { isPending: false, isError: false, data: { statuses: [] } }

    renderEditor()

    expect(screen.getByText(/No statuses to classify yet/i)).toBeInTheDocument()
  })

  it('is read-only for someone who may not edit this project', () => {
    renderEditor({}, false)

    expect(screen.getByLabelText('Meaning of Отклонён')).toBeDisabled()
    expect(screen.queryByRole('button', { name: /save meanings/i })).toBeNull()
  })
})
