/**
 * A ticket's "Distilled knowledge" names the note its distillation wrote, and that note is the ticket's
 * history: knowledge review never takes it (R-KR-46), so it holds no review position and can carry no
 * mark. Asking for marks on every ticket opened could only answer "none" — or, when the read fails,
 * print a line about marks that cannot exist. So the block asks nothing (KR-47, decision 2026-11-17;
 * knowledge/decision/1d890983d15640a8bafbde5cf8a1004f).
 *
 * What turns this red: the panel asking `…/knowledge-claims` for the distilled note again.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'

import { apiClient } from '@/lib/api-client'
import type { TicketDetail } from '../api/use-tickets'
import { TicketDetailPanel } from './TicketDetailPanel'

const PID = 'p-1'
const TITLE = 'Ticket #54131: the login redirect loops'

function detail(): TicketDetail {
  return {
    fqn: `${PID}::ticket/54131`, external_id: '54131', source_id: 'github', tracker: 'Bug', subject: 'Login loops',
    status: 'Closed', priority: '', assignee: '', author: '', url: '', created_on: '', updated_on: '',
    distill_state: 'distilled', description: '', content_hash: '', category: '', done_ratio: '0',
    estimated_hours: '0.0', spent_hours: '0.0', start_date: '', due_date: '', journals: [], attachments: [],
    knowledge_fqn: `${PID}::knowledge/note/distilled`, knowledge_title: TITLE,
    knowledge_content: 'The redirect loops when the session cookie is missing.', knowledge_format: 'markdown',
  }
}

beforeEach(() => vi.restoreAllMocks())

describe('the distilled note of a ticket', () => {
  it('is drawn with its title and asks no review marks', async () => {
    // The evidence section beside it reads its own road; it is not this test's subject.
    const get = vi.spyOn(apiClient, 'get').mockRejectedValue(new Error('not this test'))
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({ data: { claims: {}, visible: 1 } } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <TicketDetailPanel
            projectId={PID} externalId="54131" detail={detail()} fallback={null} isLoading={false}
            onClose={() => {}}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    const block = screen.getByTestId('distilled-knowledge')
    expect(within(block).getByText(TITLE)).toBeInTheDocument()
    expect(block.textContent).toMatch(/Tracker status is Closed.*earlier status/)
    // Let every query the panel starts on mount go out before counting what it asked.
    await waitFor(() => {
      expect(get).toHaveBeenCalled()
      expect(client.isFetching()).toBe(0)
    })
    const asked = post.mock.calls.filter(([url]) => String(url).endsWith('/knowledge-claims'))
    expect(asked).toEqual([])
    expect(screen.queryByTestId('review-marks-unread')).toBeNull()
  })
})
