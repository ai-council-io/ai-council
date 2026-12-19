import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import type { ClaimDelta, ClaimDeltaPage, ClaimState } from '../api/use-knowledge-review-journal'
import { KnowledgeReviewPage } from './KnowledgeReviewPage'

/**
 * The knowledge review page (KC-2.7, KC-2.19, KR-32, R-KR-27, R-KR-48). What it must not get wrong:
 * a feed that reads as whole when the server has more; an Undo offered on a change already undone, or
 * to a person without the grant; a refused undo whose reason is lost; a pair verdict read from the
 * wrong entry's side; and, since KR-32, anything that makes a person the confirmation of a verdict —
 * a held verdict shown with an action on it, or with no word of what holds it; an Undo that promises
 * the verdict can be applied again; the Proposals or Marks tab, or their reads, coming back.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), post: vi.fn() },
}))

let grants = new Set(['knowledge:view', 'knowledge:edit'])
vi.mock('@/features/projects/lib/use-can-manage-project', () => ({
  useCanOnProject: () => (_p: unknown, feature: string, action: string) => grants.has(`${feature}:${action}`),
}))

const mockedGet = vi.mocked(apiClient.get)
const mockedPost = vi.mocked(apiClient.post)
const PROJECT = '11111111-1111-1111-1111-111111111111'

function state(over: Partial<ClaimState> = {}): ClaimState {
  return {
    kind: 'code_description', verified_commit: 'c9c9c9c9c9', diverges_since: '',
    divergence: '', measured_at: '', code_committed_at: '', written_at: '', archived_at: '', archive_reason: '',
    model: 'claude-sonnet-5', review_run: 'run-1', ...over,
  }
}

function delta(over: Partial<ClaimDelta> & { fqn: string }): ClaimDelta {
  return {
    op: 'add', entry_fqn: `${PROJECT}::knowledge/note/e`, entry_title: 'How f hashes', line_fqn: 'l', repo_id: 'r',
    branch: 'main', claim_fqn: 'c', before: null, after: state(), verdict: {}, request_fqn: 'q',
    applied_at: new Date().toISOString(), applied_by: null, undoes: '', undone_at: '', undone_by: '',
    tier: '', held_because: [], ...over,
  }
}

let journal: ClaimDeltaPage

beforeEach(() => {
  grants = new Set(['knowledge:view', 'knowledge:edit'])
  journal = {
    deltas: [
      delta({ fqn: 'd1' }),
      delta({
        fqn: 'd2', entry_title: 'Rules arrive whole', applied_by: { id: 'u7', email: 'ann@x', name: 'Ann' },
        after: state({ kind: 'decision', diverges_since: 'dddddddd1', divergence: 'format_rule cuts at 2 000' }),
        undone_at: new Date().toISOString(), undone_by: 'd3',
      }),
      delta({
        fqn: 'd4', entry_fqn: `${PROJECT}::knowledge/note/old`, entry_title: 'Old budget', op: 'change',
        after: state({ kind: '' }),
        verdict: {
          form: 'pair', entry_fqn: `${PROJECT}::knowledge/note/new`, other_entry_fqn: `${PROJECT}::knowledge/note/old`,
          relation: 'replaces', what: 'the budget is 8 000 now, not 2 000',
        },
      }),
    ],
    total: 7, has_more: true, offset: 0,
  }
  mockedGet.mockReset()
  mockedPost.mockReset()
  mockedGet.mockImplementation(async (url, config) => {
    if (url.endsWith('/journal')) {
      // The second page is the server's next rows, not the first page again.
      const params = config?.params as { offset?: number } | undefined
      if ((params?.offset ?? 0) > 0) {
        return { data: { deltas: [delta({ fqn: 'd3' })], total: 7, has_more: true, offset: 3 } }
      }
      return { data: journal }
    }
    if (url.startsWith('/projects/')) return { data: { id: PROJECT, owner_id: '', repositories: [{ id: 'r', name: 'ai-council' }] } }
    throw new Error(`unexpected GET ${url}`)
  })
})

function Where() {
  const location = useLocation()
  return <span data-testid="where">{location.search}</span>
}

function renderPage(search = '') {
  const client = new QueryClient({ defaultOptions: { queries: { ...defaultQueryOptions, retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/projects/${PROJECT}/knowledge-review${search}`]}>
        <Routes>
          <Route
            path="/projects/:id/knowledge-review"
            element={
              <>
                <KnowledgeReviewPage />
                <Where />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('the journal', () => {
  it('says the feed is not whole and fetches the next page from where it stopped', async () => {
    renderPage()
    expect(await screen.findByText('Showing 3 of 7 changes.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show more' }))
    await waitFor(() =>
      expect(mockedGet).toHaveBeenCalledWith(
        expect.stringMatching(/\/journal$/),
        expect.objectContaining({ params: expect.objectContaining({ offset: 3 }) }),
      ),
    )
  })

  it('offers Undo only on a change not undone, and only with the grant', async () => {
    renderPage()
    const rows = await screen.findAllByTestId(/knowledge-review-delta-/)
    expect(within(rows[0]).getByTestId('knowledge-review-undo')).toBeInTheDocument()
    expect(within(rows[1]).queryByTestId('knowledge-review-undo')).not.toBeInTheDocument()
    expect(within(rows[1]).getByText(/Applied by Ann\./)).toBeInTheDocument()
    expect(within(rows[1]).getByText('format_rule cuts at 2 000')).toBeInTheDocument()
    expect(within(rows[0]).getByText(/Applied on its own by the review\./)).toBeInTheDocument()
  })

  it('reads a pair verdict from the side of the entry the row is about', async () => {
    renderPage()
    const row = (await screen.findAllByTestId(/knowledge-review-delta-/))[2]
    // The row is the OLD entry's: the newer one supersedes it, so here it reads «superseded by».
    expect(within(row).getByText('Superseded by «new»')).toBeInTheDocument()
    expect(within(row).getByText('Compared with another entry — no code checked')).toBeInTheDocument()
    expect(within(row).getByText('the budget is 8 000 now, not 2 000')).toBeInTheDocument()
  })

  it('hides Undo from a person without knowledge:edit', async () => {
    grants = new Set(['knowledge:view'])
    renderPage()
    await screen.findAllByTestId(/knowledge-review-delta-/)
    expect(screen.queryByTestId('knowledge-review-undo')).not.toBeInTheDocument()
  })

  it('confirms an undo and shows the server\'s reason when it is refused', async () => {
    mockedPost.mockRejectedValue(
      new AxiosError('conflict', '409', undefined, undefined, {
        status: 409, statusText: 'Conflict', headers: {}, config: { headers: new AxiosHeaders() },
        data: { detail: { refused: 'claim_changed_since', reason: 'a later change stands on it — undo that one first' } },
      }),
    )
    renderPage()
    fireEvent.click((await screen.findAllByTestId('knowledge-review-undo'))[0])
    fireEvent.click(await screen.findByRole('button', { name: 'Undo' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Not undone: a later change stands on it — undo that one first')
    expect(mockedPost).toHaveBeenCalledWith(expect.stringMatching(/\/journal\/undo$/), { delta_fqn: 'd1' })
  })

  it('narrows to one entry\'s history from the address, and clears it', async () => {
    renderPage('?entry=' + encodeURIComponent(`${PROJECT}::knowledge/note/e`))
    expect(await screen.findByTestId('knowledge-review-history-of')).toBeInTheDocument()
    expect(mockedGet).toHaveBeenCalledWith(
      expect.stringMatching(/\/journal$/),
      expect.objectContaining({ params: expect.objectContaining({ entry_fqn: `${PROJECT}::knowledge/note/e` }) }),
    )
    fireEvent.click(screen.getByRole('button', { name: /Every entry/ }))
    await waitFor(() => expect(screen.getByTestId('where').textContent).not.toContain('entry='))
  })

  it('names the tier that answered an applied verdict, and says nothing when it is unknown', async () => {
    // KR-8. With no second opinion configured — the shipped default — a verdict applies itself at
    // once and leaves the Proposals road, so the JOURNAL is where a reader finds which call was
    // spent on it. The live gate of 2026-10-21 found that road empty and this one silent.
    journal = {
      deltas: [
        delta({ fqn: 'd-short', tier: 'short', after: state({ model: 'claude-sonnet-5' }) }),
        delta({ fqn: 'd-silent', tier: '', after: state({ model: 'claude-sonnet-5' }) }),
      ],
      total: 2,
      has_more: false,
      offset: 0,
    }
    renderPage()

    const said = await screen.findAllByText(/Reviewed by claude-sonnet-5/)
    expect(said).toHaveLength(2)
    expect(said[0].textContent).toContain('(short call)')
    expect(said[1].textContent).not.toContain('(')
  })

  it('says the agent read the code itself, never that the short call tried first (KR-65)', async () => {
    // Since KR-65 a code task goes to the agent directly: the short call answers pairs only. A note
    // saying «the short call could not settle it» would describe a road no code task takes.
    journal = {
      deltas: [delta({ fqn: 'd-agent', tier: 'agent', after: state({ model: 'claude-sonnet-5' }) })],
      total: 1,
      has_more: false,
      offset: 0,
    }
    renderPage()

    const [said] = await screen.findAllByText(/Reviewed by claude-sonnet-5/)
    expect(said.textContent).toContain('(agent)')
    const note = within(said).getByTitle(/read the code itself/)
    expect(note.getAttribute('title')).not.toMatch(/short call/)
  })

  it('says a verdict was carried to its commit with no model asked (KR-12)', async () => {
    journal = {
      deltas: [delta({ fqn: 'd-carried', tier: 'carry', after: state({ model: 'claude-sonnet-5' }) })],
      total: 1,
      has_more: false,
      offset: 0,
    }
    renderPage()

    const [said] = await screen.findAllByText(/Reviewed by claude-sonnet-5/)
    expect(said.textContent).toContain('(carried)')
    expect(within(said).getByTitle(/No model was asked: nothing the verdict read moved and its quotes are still in the code/))
      .toBeInTheDocument()
  })
})

describe('a check completed from git (KR-14)', () => {
  it('says the sweep measured the check on the new commit with no model asked', async () => {
    journal = {
      deltas: [delta({ fqn: 'd-measured', tier: 'measured', after: state({ model: 'claude-sonnet-5' }) })],
      total: 1,
      has_more: false,
      offset: 0,
    }
    renderPage()

    const [said] = await screen.findAllByText(/Reviewed by claude-sonnet-5/)
    expect(said.textContent).toContain('(measured)')
    expect(within(said).getByTitle(/no model was asked/i)).toBeInTheDocument()
    expect(within(said).getByTitle(/files had not changed in between/)).toBeInTheDocument()
  })
})

describe('one journal (KR-32)', () => {
  it('has no tabs and reads neither proposals nor a line\'s marks — even when the address names a tab', async () => {
    // Links shipped before KR-32 carry ?tab=proposals and ?tab=marks: they open the journal.
    for (const tab of ['', '?tab=proposals', '?tab=marks']) {
      const { unmount } = renderPage(tab)
      expect(await screen.findAllByTestId(/knowledge-review-delta-/)).toHaveLength(3)
      expect(screen.queryByRole('tablist')).not.toBeInTheDocument()
      for (const gone of ['journal', 'proposals', 'marks']) {
        expect(screen.queryByTestId(`knowledge-review-tab-${gone}`)).not.toBeInTheDocument()
      }
      unmount()
    }
    const read = mockedGet.mock.calls.map(([url]) => String(url))
    expect(read.filter((url) => /\/proposals$|\/claims$/.test(url))).toEqual([])
  })

  it('shows a verdict its second opinion did not confirm, with why, and nothing to press', async () => {
    journal = {
      deltas: [
        delta({
          fqn: 'q-held', op: 'held', request_fqn: 'q-held', before: null, after: null, claim_fqn: '', tier: 'short',
          held_because: ['the second opinion (claude-opus-5) did not agree'],
          verdict: { form: 'code', kind: 'code_description', still_holds: 'no', what: 'f keeps blank lines now' },
        }),
        delta({ fqn: 'd1' }),
      ],
      total: 2, has_more: false, offset: 0,
    }
    renderPage()

    const held = await screen.findByTestId('knowledge-review-delta-held')
    expect(within(held).getByText('Not applied')).toBeInTheDocument()
    expect(within(held).getByText(/The project.s second opinion did not confirm this verdict: the second opinion \(claude-opus-5\) did not agree/))
      .toBeInTheDocument()
    expect(within(held).getByText('f keeps blank lines now')).toBeInTheDocument()
    expect(within(held).getByText(/Nothing changed in the entry.s marks\./)).toBeInTheDocument()
    expect(within(held).queryByRole('button')).not.toBeInTheDocument()
    expect(within(held).queryByText(/Applied/)).not.toBeInTheDocument()
    // The applied row beside it still offers Undo: only the held one has nothing to press.
    expect(within(screen.getByTestId('knowledge-review-delta-add')).getByTestId('knowledge-review-undo')).toBeInTheDocument()
  })

  it('says an undo closes the verdict — nobody applies it again', async () => {
    renderPage()
    fireEvent.click((await screen.findAllByTestId('knowledge-review-undo'))[0])
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('The entry\'s marks go back to what they were before this change.')
    expect(dialog).toHaveTextContent(/The verdict is closed: no review applies it again\. A new review of the entry gives a new verdict\./)
    expect(dialog.textContent).not.toMatch(/Proposals|apply the verdict again/i)
  })

  it('says what an empty journal means without sending anyone to Proposals', async () => {
    journal = { deltas: [], total: 0, has_more: false, offset: 0 }
    renderPage()
    const empty = await screen.findByTestId('knowledge-review-journal-empty')
    expect(empty.textContent).not.toMatch(/Proposals|a person can apply/)
    expect(empty).toHaveTextContent(/held by the project.s second opinion appears here too/)
  })
})
