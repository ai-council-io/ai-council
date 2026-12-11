import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AxiosError, AxiosHeaders } from 'axios'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient } from '@/lib/api-client'
import { defaultQueryOptions } from '@/lib/query-client'
import type { ProjectSettings } from '@/types/api'
import { scheduledAnalysisOn } from '@/features/projects/lib/scheduled-analysis'
import { ScheduledAnalysisSection } from './ProjectScheduledAnalysisSettings'
import { findSection } from './sections'

/**
 * Settings → Scheduled analysis (owner decision 2026-10-28): whether the nightly full analysis, the
 * hourly branch sweep and the re-analysis on a push to the default branch may rewrite this project.
 * The page names all three: the poll was once left out of the switch, and a person who had switched
 * a project off watched it being analysed after every upstream push. A frozen reference — the
 * original a benchmark copies before every measurement — is switched off here, and the page is where
 * an administrator learns why a project is not being analysed.
 *
 * The switch is read the way the orchestrator reads it (`scheduled_analysis_enabled`): absent is on,
 * and only an explicit "off" pauses — in either spelling the stored settings may hold.
 */

vi.mock('@/lib/api-client', () => ({
  apiClient: { get: vi.fn(), patch: vi.fn() },
}))

const mockedPatch = vi.mocked(apiClient.patch)

const PROJECT = '11111111-1111-1111-1111-111111111111'

function renderSection(settings: ProjectSettings, { mayChange = true } = {}) {
  const client = new QueryClient({
    defaultOptions: {
      ...defaultQueryOptions,
      queries: { ...defaultQueryOptions.queries, retry: false },
      mutations: { retry: false },
    },
  })
  return render(
    <QueryClientProvider client={client}>
      <ScheduledAnalysisSection project={{ id: PROJECT, settings }} mayChange={mayChange} />
    </QueryClientProvider>,
  )
}

function refused(detail: string) {
  return new AxiosError('Forbidden', '403', undefined, undefined, {
    status: 403,
    statusText: 'Forbidden',
    data: { detail },
    headers: {},
    config: { headers: new AxiosHeaders() },
  })
}

beforeEach(() => {
  mockedPatch.mockReset()
})

describe('scheduledAnalysisOn', () => {
  it('is on when nothing was chosen, and off only when switched off', () => {
    expect(scheduledAnalysisOn(undefined)).toBe(true)
    expect(scheduledAnalysisOn({})).toBe(true)
    expect(scheduledAnalysisOn({ scheduled_analysis: {} })).toBe(true)
    expect(scheduledAnalysisOn({ scheduled_analysis: { enabled: true } })).toBe(true)
    expect(scheduledAnalysisOn({ scheduled_analysis: { enabled: false } })).toBe(false)
    // Written by a script through the generic settings route: it means what its writer meant.
    expect(scheduledAnalysisOn({ scheduled_analysis: { enabled: 'false' as unknown as boolean } })).toBe(false)
  })
})

describe('ScheduledAnalysisSection', () => {
  it('shows a project nobody switched as analysed on schedule', () => {
    renderSection({})
    expect(screen.getByRole('switch', { name: /analyse this project on a schedule/i })).toBeChecked()
    expect(screen.queryByText(/paused/i)).not.toBeInTheDocument()
  })

  it('says a switched-off project is paused, and what still runs', () => {
    renderSection({ scheduled_analysis: { enabled: false } })
    expect(screen.getByRole('switch', { name: /analyse this project on a schedule/i })).not.toBeChecked()
    expect(screen.getByText(/paused/i)).toBeInTheDocument()
    expect(screen.getByText(/analyze on the project page still runs/i)).toBeInTheDocument()
    expect(screen.getByText(/pushes that land meanwhile are analysed once it is switched back on/i)).toBeInTheDocument()
  })

  it('names every scheduled pass the switch holds off, the push re-analysis included', () => {
    renderSection({})
    expect(screen.getByText(/the nightly full analysis, the re-analysis on a push to the default branch and/i))
      .toBeInTheDocument()
    // The card says it with the registry's sentence — the same one the settings sub-nav shows.
    expect(screen.getByText(findSection('scheduled-analysis')!.description)).toBeInTheDocument()
    expect(findSection('scheduled-analysis')!.description).toMatch(/on each push to its default branch/)
  })

  it('writes the section through the project settings merge', async () => {
    mockedPatch.mockResolvedValue({ data: { id: PROJECT } })
    renderSection({})
    fireEvent.click(screen.getByRole('switch', { name: /analyse this project on a schedule/i }))
    await waitFor(() => expect(mockedPatch).toHaveBeenCalledTimes(1))
    expect(mockedPatch).toHaveBeenCalledWith(`/projects/${PROJECT}/settings`, {
      settings: { scheduled_analysis: { enabled: false } },
    })
  })

  it('keeps the stored state and says why when the server refuses', async () => {
    mockedPatch.mockRejectedValue(refused('You may not edit project settings of this project'))
    renderSection({})
    const toggle = screen.getByRole('switch', { name: /analyse this project on a schedule/i })
    fireEvent.click(toggle)
    expect(await screen.findByRole('alert')).toHaveTextContent('You may not edit project settings')
    expect(toggle).toBeChecked()
  })

  it('cannot be changed by someone who may not change the project', () => {
    renderSection({}, { mayChange: false })
    expect(screen.getByRole('switch', { name: /analyse this project on a schedule/i })).toBeDisabled()
  })
})
