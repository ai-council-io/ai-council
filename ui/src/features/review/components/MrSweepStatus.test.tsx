import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import type { MrSweep, MrSweepMergeRequest } from '../api/use-mr-sweep'
import type { OpenMergeRequest } from '../api/use-publish-review'

let answer: { data?: MrSweep; isLoading: boolean; error: unknown; dataUpdatedAt?: number } = {
  isLoading: true,
  error: null,
}
vi.mock('../api/use-mr-sweep', () => ({ useMrSweep: () => answer }))

import { MrSweepStatus } from './MrSweepStatus'

/**
 * The MR sweep's last look under the watch switch (ADR-147): a switch that is on and a
 * sweep that is reviewing are different facts, and this is where they are told apart.
 */

const SINCE = '2026-09-23T10:00:00+00:00'
const REPOS = [
  { id: 'r1', name: 'api' },
  { id: 'r2', name: 'web' },
  { id: 'rl', name: 'scripts' },
]

function recent(): string {
  return new Date(Date.now() - 2 * 60_000).toISOString()
}

function mr(overrides: Partial<MrSweepMergeRequest>): MrSweepMergeRequest {
  return {
    repo_id: 'r1', provider_mr_id: '1', number: 1, title: 'Change', source_branch: 'feat/x',
    head_sha: 'abcdef1234', web_url: 'https://forge.test/mr/1', opened_at: null,
    outcome: 'review_dispatched', cause: '', observed_at: recent(), reviewed_head_sha: '',
    review_run_id: '', review_dispatched_at: null, ...overrides,
  }
}

/**
 * The page's listing of a merge request, as the gateway answers it (ADR-181). From the
 * repository itself unless told otherwise, and then its line IS its source branch.
 */
function listedMr(overrides: Partial<OpenMergeRequest> = {}): OpenMergeRequest {
  const source = overrides.source_branch ?? 'feat/x'
  return {
    provider_mr_id: '1', number: 1, title: 'Change', source_branch: source, target_branch: 'main',
    web_url: 'https://forge.test/mr/1', head_sha: 'abcdef1234', line: source,
    source_is_fork: false, source_repository: '', ...overrides,
  }
}

/** A resolver over a listing, keyed as the page keys it: repository and forge id. */
function listing(...mrs: OpenMergeRequest[]) {
  return (_repoId: string, providerMrId: string) =>
    mrs.find((m) => m.provider_mr_id === providerMrId)
}

function looked(overrides: Partial<MrSweep> = {}): MrSweep {
  return {
    swept: true, swept_at: recent(), interval_seconds: 300, failure: '',
    repositories: [{ repo_id: 'r1', state: 'read', cause: '', open_merge_requests: 0, capped: false, observed_at: recent() }],
    merge_requests: [], ...overrides,
  }
}

function show(sweep: MrSweep, props: Partial<Parameters<typeof MrSweepStatus>[0]> = {}) {
  answer = { data: sweep, isLoading: false, error: null, dataUpdatedAt: Date.now() }
  return render(
    <MrSweepStatus projectId="p1" watchingSince={SINCE} repositories={REPOS} {...props} />,
  )
}

describe('MrSweepStatus', () => {
  beforeEach(() => {
    answer = { isLoading: true, error: null }
  })

  it('says a sweep that never looked has not looked, and how often it does', () => {
    show(looked({ swept: false, swept_at: null }))
    expect(screen.getByText(/Not checked yet\. It checks every 5 minutes\./)).toBeInTheDocument()
  })

  it('does not show a look from before watching began as this period’s state', () => {
    show(looked({ swept_at: '2026-09-23T09:00:00+00:00', merge_requests: [mr({})] }))
    expect(screen.getByText(/Not checked yet/)).toBeInTheDocument()
    expect(screen.queryByText(/Show merge requests/)).not.toBeInTheDocument()
  })

  it('says a read that failed is not a quiet project', () => {
    answer = { isLoading: false, error: new Error('503'), data: undefined }
    render(<MrSweepStatus projectId="p1" watchingSince={SINCE} repositories={REPOS} />)
    expect(screen.getByText(/could not be read, so this cannot say whether merge requests are being reviewed/)).toBeInTheDocument()
  })

  it('says when it looked and what the look amounted to', () => {
    show(looked({ merge_requests: [mr({ outcome: 'already_reviewed' }), mr({ provider_mr_id: '2', outcome: 'awaiting_analysis' })] }))
    expect(screen.getByText(/Last checked 2m ago/)).toBeInTheDocument()
    expect(screen.getByText(/2 open: 1 waiting for analysis · 1 reviewed/)).toBeInTheDocument()
  })

  it('says the sweep may have stopped when its last look is three intervals old', () => {
    show(looked({ swept_at: new Date(Date.now() - 20 * 60_000).toISOString() }))
    expect(screen.getByText(/more than 15 minutes ago, and it checks every 5 — it may have stopped/)).toBeInTheDocument()
  })

  it('says why the last look stopped', () => {
    show(looked({ failure: 'The pass over this project stopped while asking the forge for open merge requests: it did not finish in time.' }))
    expect(screen.getByText(/The last check stopped\. The pass over this project stopped while asking the forge/)).toBeInTheDocument()
  })

  it('names a repository it could not read, by its name, with the cause — and never counts it', () => {
    show(looked({
      repositories: [
        { repo_id: 'r2', state: 'unreadable', cause: 'the forge answered 401', open_merge_requests: null, capped: false, observed_at: recent() },
        { repo_id: 'rl', state: 'no_forge', cause: '', open_merge_requests: null, capped: false, observed_at: recent() },
      ],
    }))
    expect(screen.getByText(/web: the forge could not be asked — the forge answered 401/)).toBeInTheDocument()
    expect(screen.getByText(/scripts: no forge, so there are no merge requests to watch/)).toBeInTheDocument()
  })

  it('says a project with no repositories has nothing to watch rather than "none open"', () => {
    show(looked({ repositories: [] }))
    expect(screen.getByText(/this project has no repositories to watch/)).toBeInTheDocument()
  })

  it('lists the merge requests most urgent first and opens only a line the queue lists', () => {
    const onOpen = vi.fn()
    show(
      looked({
        merge_requests: [
          mr({ provider_mr_id: '1', number: 11, title: 'Old one', outcome: 'opened_before_watch', source_branch: 'feat/old' }),
          mr({ provider_mr_id: '2', number: 12, title: 'Reviewed one', outcome: 'already_reviewed', reviewed_head_sha: 'abcdef1234', source_branch: 'feat/done' }),
          mr({ provider_mr_id: '3', number: 13, title: 'Broken one', outcome: 'dispatch_failed', cause: 'review-service is unreachable', source_branch: 'feat/broken' }),
        ],
      }),
      {
        isReviewed: (a) => a.branch === 'feat/done',
        onOpen,
        listedMergeRequest: listing(
          listedMr({ provider_mr_id: '1', source_branch: 'feat/old' }),
          listedMr({ provider_mr_id: '2', source_branch: 'feat/done' }),
          listedMr({ provider_mr_id: '3', source_branch: 'feat/broken' }),
        ),
      },
    )

    fireEvent.click(screen.getByRole('button', { name: 'Show merge requests' }))

    const rows = within(screen.getByRole('dialog')).getAllByRole('listitem')
    expect(rows.map((r) => within(r).getByText(/^!\d+$/).textContent)).toEqual(['!13', '!12', '!11'])
    expect(within(rows[0]).getByText(/could not be asked for: review-service is unreachable/)).toBeInTheDocument()
    expect(within(rows[0]).queryByRole('button', { name: 'Open the review' })).not.toBeInTheDocument()
    fireEvent.click(within(rows[1]).getByRole('button', { name: 'Open the review' }))
    expect(onOpen).toHaveBeenCalledWith({ repoId: 'r1', branch: 'feat/done' })
  })

  it('opens a merge request from a fork on its own line, and names the fork', () => {
    // #52892 was opened from a fork's `main`: its record's source branch is a name in another
    // repository — here, this repository's own base line (ADR-181).
    const onOpen = vi.fn()
    show(
      looked({
        merge_requests: [
          mr({ provider_mr_id: '52892', number: 52892, title: '', outcome: 'already_reviewed', source_branch: 'main' }),
        ],
      }),
      {
        isReviewed: (a) => a.branch === 'pull/52892',
        onOpen,
        listedMergeRequest: listing(listedMr({
          provider_mr_id: '52892', number: 52892, source_branch: 'main', source_is_fork: true,
          source_repository: 'someone/keycloak', line: 'pull/52892',
        })),
      },
    )

    fireEvent.click(screen.getByRole('button', { name: 'Show merge requests' }))
    const [row] = within(screen.getByRole('dialog')).getAllByRole('listitem')
    expect(within(row).getAllByText('someone:main').length).toBeGreaterThan(0)
    fireEvent.click(within(row).getByRole('button', { name: 'Open the review' }))
    expect(onOpen).toHaveBeenCalledWith({ repoId: 'r1', branch: 'pull/52892' })
  })

  it('does not link a merge request the listing does not hold, rather than guess its line', () => {
    show(
      looked({ merge_requests: [mr({ provider_mr_id: '7', number: 7, outcome: 'already_reviewed', source_branch: 'main' })] }),
      { isReviewed: () => true, onOpen: vi.fn(), listedMergeRequest: listing() },
    )

    fireEvent.click(screen.getByRole('button', { name: 'Show merge requests' }))
    const [row] = within(screen.getByRole('dialog')).getAllByRole('listitem')
    expect(within(row).queryByRole('button', { name: 'Open the review' })).not.toBeInTheDocument()
  })

  it('marks a merge request of an unreadable repository as seen on an earlier look', () => {
    show(looked({
      repositories: [{ repo_id: 'r2', state: 'unreadable', cause: '401', open_merge_requests: null, capped: false, observed_at: recent() }],
      merge_requests: [mr({ repo_id: 'r2', outcome: 'already_reviewed', observed_at: new Date(Date.now() - 3 * 3_600_000).toISOString() })],
    }))

    fireEvent.click(screen.getByRole('button', { name: 'Show merge requests' }))

    expect(within(screen.getByRole('dialog')).getByText(/Seen 3h ago, the last time its forge could be read/)).toBeInTheDocument()
  })
})
