/**
 * "Most-read knowledge" names entries by title from an answer that knows nothing of review (telemetry),
 * so it asks review's marks of the rows it shows in one request and draws the listing's badges beside
 * the titles (KR-47). The claims are what the producer hands the page (`review-claims.json`).
 *
 * What turns these red: no addresses sent; a badge on an entry review marked nothing on; a failed read
 * of the marks told as "no marks"; a request per row; the reader's line not sent; a request while the
 * panel is collapsed and shows no row.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { apiClient } from '@/lib/api-client'
import type { ReviewClaim } from '@/types/api'
import fixtures from '@/features/knowledge/lib/__fixtures__/review-claims.json'
import { MostReadKnowledgePanel } from './MostReadKnowledgePanel'
import * as api from '../api/telemetryApi'
import type { KnowledgeAccessItem } from '../types/telemetry'

const F = fixtures as unknown as Record<string, { source: string; claim: ReviewClaim }>
const MARKED = 'p-1::knowledge/note/marked'
const PLAIN = 'p-1::knowledge/note/plain'

function row(fqn: string, title: string): KnowledgeAccessItem {
  return {
    fqn, title, type: 'note', access_count: 6, last_at: Date.now() / 1000 - 3600, tool_count: 6,
    hook_count: 0, unreportable_hook_count: 0, silent_client_hook_count: 0, shown_whole: 0, shown_quoted: 0,
    shown_named: 0, not_shown: 0,
  }
}

function access() {
  vi.spyOn(api, 'getKnowledgeAccess').mockResolvedValue({
    items: [row(MARKED, 'The cache is keyed by user'), row(PLAIN, 'Branches are read by name')],
    vanished_count: 0, vanished_access_count: 0, not_knowledge_count: 0, not_knowledge_access_count: 0,
    frozen_days: 0, days_with_lost_events: 0, reports_since: Date.now() / 1000 - 86_400,
  })
}

function renderPanel(branch = '') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MostReadKnowledgePanel projectId="p-1" branch={branch} />
    </QueryClientProvider>,
  )
}

function rowOf(title: string): HTMLElement {
  return screen.getByText(title).closest('li') as HTMLElement
}

beforeEach(() => vi.restoreAllMocks())

describe('review marks beside the most-read titles', () => {
  it('draws the badge of a marked entry and none beside an unmarked one, from one request', async () => {
    access()
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({
      data: { claims: { [MARKED]: F.outdated.claim }, visible: 2 },
    } as never)

    renderPanel('feat/x')
    fireEvent.click(await screen.findByRole('button', { name: /most-read knowledge/i }))

    expect(await within(rowOf('The cache is keyed by user')).findByText('outdated')).toBeInTheDocument()
    expect(within(rowOf('Branches are read by name')).queryByText('outdated')).toBeNull()
    expect(post).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledWith('/projects/p-1/knowledge-claims', {
      branch: 'feat/x', entry_fqns: [MARKED, PLAIN].sort(),
    })
    expect(screen.queryByTestId('review-marks-unread')).toBeNull()
  })

  it('says the marks could not be read, and keeps the titles, when the read fails', async () => {
    access()
    vi.spyOn(apiClient, 'post').mockRejectedValue(new Error('503'))

    renderPanel()
    fireEvent.click(await screen.findByRole('button', { name: /most-read knowledge/i }))

    expect(await screen.findByTestId('review-marks-unread')).toHaveTextContent(/review marks could not be read/i)
    expect(screen.getByText('The cache is keyed by user')).toBeInTheDocument()
    expect(screen.queryByText('outdated')).toBeNull()
  })

  it('asks nothing while collapsed — it shows no row to mark', async () => {
    access()
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({ data: { claims: {}, visible: 0 } } as never)

    renderPanel()
    await screen.findByRole('button', { name: /most-read knowledge/i })

    expect(post).not.toHaveBeenCalled()
  })
})
