import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import { BranchKnowledgeDeltas } from './BranchKnowledgeDeltas'

/**
 * A branch's knowledge changes beside its code review (R-KR-44, KC-2.19: marks, not positions). What it must not get wrong: reading
 * another line's changes (the branch is named by repository and branch, never assembled into an
 * address here), saying nothing changed while verdicts are not applied, a short list that reads as
 * whole when the server holds more — and, since KR-32, saying a verdict waits for a person: nobody
 * applies one, so each says what it is (held, not judged yet, undone).
 */

vi.mock('@/lib/api-client', () => ({ apiClient: { get: vi.fn() } }))
const mockedGet = vi.mocked(apiClient.get)

const STATE = {
  kind: 'decision', verified_commit: 'c', diverges_since: 'dddddddd1',
  divergence: 'it truncates', measured_at: '', code_committed_at: '', written_at: '', archived_at: '',
  archive_reason: '', model: '', review_run: '',
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { ...defaultQueryOptions, retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <BranchKnowledgeDeltas projectId="p" repoId="r" branch="feat/x" />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('BranchKnowledgeDeltas', () => {
  beforeEach(() => mockedGet.mockReset())

  it('asks for the branch by repository and branch, and lists changes and waiting verdicts', async () => {
    mockedGet.mockImplementation(async (url?: string) =>
      String(url).endsWith('/journal')
        ? {
            data: {
              deltas: [{
                fqn: 'd1', op: 'add', entry_fqn: 'e', entry_title: 'Rules arrive whole', line_fqn: 'l', repo_id: 'r',
                branch: 'feat/x', claim_fqn: 'c', before: null, after: STATE, verdict: {}, request_fqn: 'q',
                applied_at: new Date().toISOString(), applied_by: null, undoes: '', undone_at: '', undone_by: '',
              }],
              total: 14, has_more: true, offset: 0,
            },
          }
        : {
            data: {
              proposals: [{
                request_fqn: 'p1', entry_fqn: 'e2', entry_title: 'A held one', line_fqn: 'l', repo_id: 'r', branch: 'feat/x',
                verdict: { form: 'code', entry_fqn: 'e2', kind: 'code_description', still_holds: 'no', what: 'f keeps blank lines' },
                answered_at: '', model: '', confirmed_by: [], checked_sha: '', application: 'proposed',
                held_because: ['the second opinion did not agree'], task: 'code', other_entry_fqn: '',
                other_entry_title: '', tier: 'agent',
              }],
              total: 1, has_more: false, offset: 0,
            },
          },
    )
    renderPanel()

    expect(await screen.findByText('Rules arrive whole')).toBeInTheDocument()
    expect(screen.getByText(/Marked: the code diverges from this decision at dddddddd/)).toBeInTheDocument()
    expect(screen.getByText(/not applied — its second opinion did not confirm it: Outdated/)).toBeInTheDocument()
    expect(screen.queryByText(/waits for a person/)).not.toBeInTheDocument()
    expect(screen.getByTestId('branch-knowledge-deltas-more')).toHaveTextContent(
      'Showing 1 of 14 changes and 1 of 1 verdict not applied.',
    )
    for (const call of mockedGet.mock.calls) {
      expect(call[1]).toEqual(expect.objectContaining({
        params: expect.objectContaining({ repo_id: 'r', branch: 'feat/x' }),
      }))
    }
  })

  it('says what each verdict not applied is, and words a held row of the journal (KR-32)', async () => {
    const verdict = { form: 'code', entry_fqn: 'e', kind: 'code_description', still_holds: 'yes' }
    const waiting = (request_fqn: string, application: string) => ({
      request_fqn, entry_fqn: request_fqn, entry_title: `entry ${request_fqn}`, line_fqn: 'l', repo_id: 'r',
      branch: 'feat/x', verdict, answered_at: '', model: '', confirmed_by: [], checked_sha: '', application,
      held_because: [], task: 'code', other_entry_fqn: '', other_entry_title: '', tier: '',
    })
    mockedGet.mockImplementation(async (url?: string) =>
      String(url).endsWith('/journal')
        ? {
            data: {
              deltas: [{
                fqn: 'q-held', op: 'held', entry_fqn: 'e3', entry_title: 'Held in the journal', line_fqn: 'l',
                repo_id: 'r', branch: 'feat/x', claim_fqn: '', before: null, after: null, verdict, request_fqn: 'q-held',
                applied_at: new Date().toISOString(), applied_by: null, undoes: '', undone_at: '', undone_by: '',
                tier: '', held_because: ['the second opinion did not agree'],
              }],
              total: 1, has_more: false, offset: 0,
            },
          }
        : {
            data: {
              proposals: [waiting('w1', 'held'), waiting('w2', ''), waiting('w3', 'undone'), waiting('w4', 'proposed')],
              total: 4, has_more: false, offset: 0,
            },
          },
    )
    renderPanel()

    expect(await screen.findByText('Held in the journal')).toBeInTheDocument()
    expect(screen.getAllByText(/not applied — its second opinion did not confirm it/)).toHaveLength(2)
    expect(screen.getByText(/not judged yet — the next review pass applies it unless it is held/)).toBeInTheDocument()
    expect(screen.getByText(/undone by a person — nobody applies it again/)).toBeInTheDocument()
    expect(screen.getByText(/^not applied (?!—)/)).toBeInTheDocument()
    expect(screen.queryByText(/waits for a person|proposals/)).not.toBeInTheDocument()
  })

  it('says nothing was recorded only when nothing waits either', async () => {
    mockedGet.mockImplementation(async (url?: string) => ({
      data: String(url).endsWith('/journal')
        ? { deltas: [], total: 0, has_more: false, offset: 0 }
        : { proposals: [], total: 0, has_more: false, offset: 0 },
    }))
    renderPanel()
    expect(await screen.findByTestId('branch-knowledge-deltas-none')).toBeInTheDocument()
    expect(screen.queryByTestId('branch-knowledge-deltas-more')).not.toBeInTheDocument()
  })
})
