/**
 * The Requirements panel names entries by title from requirement coverage, which knows nothing of
 * review, so it asks review's marks of every entry it names by title — requirement rows, items without
 * a status, the entries holding a number twice — in one request, and draws the listing's badges beside
 * those titles (KR-47). The claims are what the producer hands the page (`review-claims.json`).
 *
 * What turns these red: no addresses sent; a badge on an entry review marked nothing on; a failed read
 * of the marks told as "no marks"; a request per title; the reader's line not sent; a request while
 * the panel is collapsed.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router'

import { apiClient } from '@/lib/api-client'
import type { ReviewClaim } from '@/types/api'
import fixtures from '../lib/__fixtures__/review-claims.json'
import type { RequirementCoverageReport } from '../api/use-requirement-coverage'
import { RequirementCoveragePanel } from './RequirementCoveragePanel'

const F = fixtures as unknown as Record<string, { source: string; claim: ReviewClaim }>
const PID = 'p-1'
const R1 = `${PID}::knowledge/decision/r1`
const R2 = `${PID}::knowledge/decision/r2`
const LOOSE = `${PID}::knowledge/note/loose`
const TWICE_A = `${PID}::knowledge/decision/twice-a`
const TWICE_B = `${PID}::knowledge/decision/twice-b`

function report(): RequirementCoverageReport {
  return {
    requirements: [
      {
        id: 'R-KR-01', fqn: R1, title: 'R-KR-01 · an edit raises a review', status: 'implemented',
        tests: [{ path: 'tests/test_a.py', test: 'test_a', line: 3 }],
        items: [{ fqn: `${PID}::knowledge/note/i1`, title: 'KC-2.3 · sweep', status: 'done' }],
      },
      {
        id: 'R-KR-02', fqn: R2, title: 'R-KR-02 · not built yet', status: 'not-implemented', tests: [],
        items: [],
      },
    ],
    unknown_references: [],
    duplicates: [{
      id: 'R-KR-03',
      entries: [
        { fqn: TWICE_A, title: 'R-KR-03 · first holder', status: '' },
        { fqn: TWICE_B, title: 'R-KR-03 · second holder', status: '' },
      ],
    }],
    untested: [], unnamed: [], no_open_item: [],
    items_without_status: [{ fqn: LOOSE, title: 'KC-9 · an item without a status', status: '' }],
    tested_but_not_implemented: [], unreadable_files: [], untested_unknown: '', reason: '', items_read: 2,
  }
}

function renderPanel(branch = '') {
  vi.spyOn(apiClient, 'get').mockResolvedValue({ data: report() } as never)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <RequirementCoveragePanel projectId={PID} branch={branch} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function expand() {
  fireEvent.click(await screen.findByRole('button', { name: /requirements/i }))
}

beforeEach(() => vi.restoreAllMocks())

describe('review marks beside the titles the Requirements panel names', () => {
  it('draws the badge of each marked entry and none beside an unmarked one, from one request', async () => {
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({
      data: {
        claims: { [R1]: F.outdated.claim, [LOOSE]: F.disputed.claim, [TWICE_B]: F.other_code_decision.claim },
        visible: 5,
      },
    } as never)

    renderPanel('feat/x')
    await expand()

    expect(await within(screen.getByTestId('requirement-R-KR-01')).findByText('outdated')).toBeInTheDocument()
    expect(within(screen.getByTestId('requirement-R-KR-02')).queryByText('outdated')).toBeNull()
    expect(within(screen.getByTestId('items-without-status')).getByText('disputed')).toBeInTheDocument()
    const twice = screen.getByTestId('break-duplicates')
    expect(within(twice).getAllByText('checked on other code')).toHaveLength(1)
    expect(post).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledWith('/projects/p-1/knowledge-claims', {
      branch: 'feat/x', entry_fqns: [R1, R2, LOOSE, TWICE_A, TWICE_B].sort(),
    })
    expect(screen.queryByTestId('review-marks-unread')).toBeNull()
  })

  it('says the marks could not be read, and keeps the titles, when the read fails', async () => {
    vi.spyOn(apiClient, 'post').mockRejectedValue(new Error('503'))

    renderPanel()
    await expand()

    expect(await screen.findByTestId('review-marks-unread')).toHaveTextContent(/review marks could not be read/i)
    expect(screen.getByText('R-KR-01 · an edit raises a review')).toBeInTheDocument()
    expect(screen.queryByText('outdated')).toBeNull()
  })

  it('asks nothing while collapsed', async () => {
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({ data: { claims: {}, visible: 0 } } as never)

    renderPanel()
    await screen.findByRole('button', { name: /requirements/i })

    expect(post).not.toHaveBeenCalled()
  })
})
