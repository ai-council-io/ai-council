/**
 * The analysis page says what a run is doing now, how long it has been going, and where each
 * stage stands. Stage states are read off `data-state` / `aria-current`, not class names: the look
 * may change, the meaning may not. `current_layer` values here are ones the backend writes — see
 * `lib/analysis-stages.ts` and its contract gate; a finished row carries none (state-service
 * clears it), a stopped one keeps where it stopped.
 */
import { useEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useNavigate, type NavigateFunction } from 'react-router'
import type { AnalysisProgressResponse } from '@/types/api'

const mockProgress: { data: AnalysisProgressResponse | undefined } = { data: undefined }
const mockProject: { data: { name: string } | undefined } = { data: undefined }

vi.mock('../api/use-analysis-progress', () => ({
  useAnalysisProgress: () => ({ data: mockProgress.data, isLoading: false, error: null }),
}))

vi.mock('../api/use-cancel-analysis', () => ({
  useCancelAnalysis: () => ({ mutate: vi.fn(), isPending: false }),
}))

vi.mock('../api/use-start-analysis', () => ({
  useStartAnalysis: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))

vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => ({ data: mockProject.data }),
}))

import AnalysisProgressPage from './AnalysisProgressPage'

const NOW = new Date('2026-09-30T15:25:47Z')

/**
 * The real router, not a mocked `useNavigate`: whether this page leaves for the project IS the
 * behaviour under test below, and a spy on the hook cannot tell a navigation that happened from
 * one that was only asked for. `Jump` hands a test the move the product itself makes — another
 * job on the same route, which re-renders the page rather than remounting it.
 */
let jump: NavigateFunction | null = null

function Jump() {
  const navigate = useNavigate()
  useEffect(() => {
    jump = navigate
  }, [navigate])
  return null
}

function tree(entry: string) {
  return (
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route
          path="/projects/:id/analysis/:jobId"
          element={
            <>
              <AnalysisProgressPage />
              <Jump />
            </>
          }
        />
        <Route path="/projects/:id" element={<p>Project page</p>} />
      </Routes>
    </MemoryRouter>
  )
}

function page(entry = '/projects/p1/analysis/job-1') {
  const view = render(tree(entry))
  return { ...view, again: () => view.rerender(tree(entry)) }
}

function setProgress(overrides: Partial<AnalysisProgressResponse>): void {
  mockProgress.data = {
    job_id: 'job-1',
    status: 'RUNNING',
    progress_percent: 0,
    current_layer: null,
    error_message: null,
    started_at: null,
    finished_at: null,
    ...overrides,
  }
}

const stage = (key: string) => {
  const chip = document.querySelector<HTMLElement>(`[data-stage="${key}"]`)
  if (!chip) throw new Error(`no stage ${key} on the page`)
  return chip
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  mockProject.data = undefined
  jump = null
})

afterEach(() => {
  vi.useRealTimers()
})

describe('AnalysisProgressPage — the stage a run is on', () => {
  it('lights the search index for the whole of its run, and says so in words', () => {
    // The screenshot this page was rebuilt for: 88 %, "Vectorizing", and no stage lit.
    setProgress({ current_layer: 'vectorizing', progress_percent: 90, started_at: '2026-09-30T15:00:35Z' })
    page()

    expect(stage('vectorizing')).toHaveAttribute('data-state', 'running')
    expect(stage('vectorizing')).toHaveAttribute('aria-current', 'step')
    expect(stage('findings')).toHaveAttribute('data-state', 'done')
    expect(screen.getByRole('heading', { name: 'Building the search index' })).toBeInTheDocument()
    expect(document.querySelectorAll('[aria-current="step"]')).toHaveLength(1)
  })

  it('does not mark L5 done while the runner is still on L6', () => {
    setProgress({ current_layer: 'L6', progress_percent: 50 })
    page()
    expect(stage('L6')).toHaveAttribute('data-state', 'running')
    expect(stage('L5')).toHaveAttribute('data-state', 'pending')
    expect(stage('Data')).toHaveAttribute('data-state', 'done')
  })

  it('names every stage the backend reports, parsing and git coupling included', () => {
    setProgress({ current_layer: 'GitCoupling', progress_percent: 55 })
    page()
    expect(stage('GitCoupling')).toHaveAttribute('data-state', 'running')
    expect(stage('parsing')).toHaveAttribute('data-state', 'done')
    expect(screen.getByRole('heading', { name: 'Reading the git history' })).toBeInTheDocument()
  })

  it('shows the fetch running while the code is fetched', () => {
    setProgress({ current_layer: 'cloning', progress_percent: 5 })
    page()
    expect(stage('cloning')).toHaveAttribute('data-state', 'running')
    expect(stage('L1')).toHaveAttribute('data-state', 'pending')
    expect(screen.getByRole('heading', { name: 'Fetching the code' })).toBeInTheDocument()
  })

  it('shows a value it has no stage for as what it is, and lights nothing', () => {
    setProgress({ current_layer: 'storing_vectors', progress_percent: 40 })
    page()
    expect(screen.getByRole('heading', { name: 'Working: storing vectors' })).toBeInTheDocument()
    expect(document.querySelector('[aria-current="step"]')).toBeNull()
  })

  it('says a queued run is waiting for the one before it', () => {
    setProgress({ status: 'PENDING' })
    page()
    expect(screen.getByRole('heading', { name: 'Waiting in the queue' })).toBeInTheDocument()
    expect(stage('cloning')).toHaveAttribute('data-state', 'pending')
  })
})

describe('AnalysisProgressPage — the clock', () => {
  it('says how long a running analysis has been going', () => {
    setProgress({ current_layer: 'vectorizing', progress_percent: 90, started_at: '2026-09-30T15:00:35Z' })
    page()
    expect(screen.getByText('Running for 25m 12s')).toBeInTheDocument()
  })

  it('says how long a finished one took', () => {
    setProgress({
      status: 'COMPLETED', progress_percent: 100,
      started_at: '2026-09-30T13:00:00Z', finished_at: '2026-09-30T14:15:30Z',
    })
    page()
    expect(screen.getByText('Took 1h 15m')).toBeInTheDocument()
  })

  it('shows no clock before the run starts', () => {
    setProgress({ status: 'PENDING' })
    page()
    expect(screen.queryByText(/Running for|Took|Stopped after/)).not.toBeInTheDocument()
  })
})

describe('AnalysisProgressPage — a run that stopped', () => {
  it('names the stage a failed run stopped at and shows the cause verbatim', () => {
    setProgress({
      status: 'FAILED', current_layer: 'parsing', progress_percent: 0,
      error_message: 'Parse error: parser-service unreachable',
      started_at: '2026-09-30T15:20:00Z', finished_at: '2026-09-30T15:21:05Z',
    })
    page()

    expect(screen.getByRole('heading', { name: 'Analysis failed' })).toBeInTheDocument()
    expect(screen.getByText('It stopped while parsing the source files.')).toBeInTheDocument()
    expect(screen.getByTestId('analysis-error-output')).toHaveTextContent('parser-service unreachable')
    expect(stage('parsing')).toHaveAttribute('data-state', 'failed')
    expect(stage('analyzing')).toHaveAttribute('data-state', 'not-reached')
    expect(screen.getByText('Stopped after 1m 5s')).toBeInTheDocument()
    // The workflow resets progress to 0 on failure; a bar would claim nothing ran.
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Retry/ })).toBeInTheDocument()
  })

  it('marks nothing as reached or unreached when a failed run named no stage', () => {
    // Keycloak's job 5573170a: reaped after ten hours, stage cleared by the old state-service.
    setProgress({
      status: 'FAILED', current_layer: null,
      error_message: 'analysis workflow timed out without reporting its outcome',
      started_at: '2026-09-30T02:00:00Z', finished_at: '2026-09-30T12:06:00Z',
    })
    page()
    expect(screen.getByText('The run did not record the stage it stopped at.')).toBeInTheDocument()
    expect(stage('L3')).toHaveAttribute('data-state', 'unknown')
    expect(document.querySelector('[data-state="not-reached"]')).toBeNull()
    expect(screen.getByText('Stopped after 10h 6m')).toBeInTheDocument()
  })

  it('names where a cancelled run stopped', () => {
    setProgress({ status: 'CANCELLED', current_layer: 'L3' })
    page()
    expect(screen.getByRole('heading', { name: 'Analysis cancelled' })).toBeInTheDocument()
    expect(screen.getByText('It stopped while measuring the code (L3).')).toBeInTheDocument()
    expect(stage('L3')).toHaveAttribute('data-state', 'stopped')
  })
})

describe('AnalysisProgressPage — the header', () => {
  it('names the project it returns to', () => {
    mockProject.data = { name: 'keycloak' }
    setProgress({ current_layer: 'L1', progress_percent: 20 })
    page()
    expect(screen.getByRole('button', { name: /Back to keycloak/ })).toBeInTheDocument()
  })

  it('offers to cancel a running analysis', () => {
    setProgress({ current_layer: 'L1', progress_percent: 20 })
    page()
    expect(screen.getByRole('button', { name: /Cancel/ })).toBeInTheDocument()
  })
})

/**
 * A run whose source scan or pull died still ends COMPLETED — the backend records what broke in
 * `error_message`. Rendering that as an unqualified green success is what hid a parked SonarQube
 * for an entire analysis: the user only found out by noticing the findings were missing.
 */
describe('AnalysisProgressPage — completed with warnings', () => {
  const SONAR_WARNING =
    'SonarQube scan failed: server is not operational (status=DB_MIGRATION_NEEDED). ' +
    'Fix: docs/troubleshooting.md §32.'

  it('turns amber instead of green', () => {
    setProgress({ status: 'COMPLETED', progress_percent: 100, error_message: SONAR_WARNING })
    page()

    expect(screen.queryByText('Analysis completed successfully')).not.toBeInTheDocument()
    // The status chip states the outcome; the headline states the consequence.
    expect(screen.getByText('Completed with warnings')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'This run is incomplete' })).toBeInTheDocument()
  })

  it('renders the backend message verbatim, fix and doc pointer included', () => {
    setProgress({ status: 'COMPLETED', progress_percent: 100, error_message: SONAR_WARNING })
    page()
    expect(screen.getByTestId('analysis-warning-output')).toHaveTextContent(SONAR_WARNING)
  })

  it('offers a retry once the source is fixed', () => {
    setProgress({ status: 'COMPLETED', progress_percent: 100, error_message: SONAR_WARNING })
    page()
    expect(screen.getByRole('button', { name: /Retry/ })).toBeInTheDocument()
  })

  it('stays green when a completed run lost nothing', () => {
    setProgress({ status: 'COMPLETED', progress_percent: 100 })
    page()
    expect(screen.getByRole('heading', { name: 'Analysis completed successfully' })).toBeInTheDocument()
    expect(screen.queryByText('Completed with warnings')).not.toBeInTheDocument()
    const rail = screen.getByRole('list', { name: 'Analysis stages' })
    expect(within(rail).queryAllByText(/./).length).toBeGreaterThan(0)
    expect(stage('vectorizing')).toHaveAttribute('data-state', 'done')
  })
})

/**
 * A notice is what a run tells its reader that is NOT a failure — a knowledge rebind that advanced
 * and stopped at its budget, say. Until notices had their own channel that sentence rode in
 * `error_message` and turned a healthy run amber with "fix them and run again" (ai-council
 * 2026-09-29, 184 of 1 949 entries). It must stay green and say it in a neutral box.
 */
describe('AnalysisProgressPage — notices', () => {
  const NOTICE =
    'Knowledge bindings refreshed for 184 of 1949 entries this run; the other 1765 keep ' +
    'their current bindings and are refreshed by the next runs, least recently refreshed first'

  it('keeps a run with only notices green and shows them apart', () => {
    setProgress({ status: 'COMPLETED', progress_percent: 100, notices: [NOTICE] })
    page()

    expect(screen.getByRole('heading', { name: 'Analysis completed successfully' })).toBeInTheDocument()
    expect(screen.queryByText('This run is incomplete')).not.toBeInTheDocument()
    expect(screen.getByTestId('analysis-notices')).toHaveTextContent(NOTICE)
  })

  it('shows notices beside a real warning without merging them into it', () => {
    setProgress({
      status: 'COMPLETED', progress_percent: 100,
      error_message: 'SonarQube scan failed', notices: [NOTICE],
    })
    page()

    expect(screen.getByTestId('analysis-warning-output')).not.toHaveTextContent('bindings refreshed')
    expect(screen.getByTestId('analysis-notices')).toHaveTextContent(NOTICE)
  })

  it('draws no notice box when there is nothing to say', () => {
    setProgress({ status: 'COMPLETED', progress_percent: 100, notices: [] })
    page()
    expect(screen.queryByTestId('analysis-notices')).not.toBeInTheDocument()
  })
})

describe('AnalysisProgressPage — the commit the run started from (ADR-203)', () => {
  it('names the commit a running run started from', () => {
    setProgress({
      status: 'RUNNING', current_layer: 'L3', progress_percent: 30,
      commits: [{
        repo: 'keycloak', sha: '4f0c2a9e1b7d3c5a6e8f90123456789abcdef012',
        subject: 'Fix the Organizations domain lookup', committed_at: '2026-10-11T09:30:00+02:00',
      }],
    })
    page()
    const header = screen.getByTestId('analysis-start-commits')
    expect(header).toHaveTextContent('4f0c2a9')
    expect(header).toHaveTextContent('Fix the Organizations domain lookup')
  })

  it('says a finished run that recorded none recorded none', () => {
    setProgress({ status: 'COMPLETED', current_layer: null, progress_percent: 100, commits: null })
    page()
    expect(screen.getByTestId('analysis-start-commits')).toHaveTextContent('Commit not recorded')
  })
})

/**
 * The page takes the reader back to the project only when it WATCHED the run end. A finished run
 * opened from the project's history is someone sitting down to read it, and a countdown started on
 * arrival closes that page before they have (owner, 2026-10-21: «the user clicks, has no
 * time to read it, and is thrown back»).
 */
describe('AnalysisProgressPage — when the page leaves for the project', () => {
  beforeEach(() => {
    vi.useRealTimers()
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(NOW)
  })

  const FINISHED = {
    status: 'COMPLETED',
    progress_percent: 100,
    current_layer: null,
    started_at: '2026-09-30T13:00:00Z',
    finished_at: '2026-09-30T14:15:30Z',
  } as const

  it('stays on a run that had already finished when it was opened', () => {
    setProgress({ ...FINISHED })
    page()

    expect(screen.queryByText('Returning to the project in a moment.')).not.toBeInTheDocument()
    act(() => void vi.advanceTimersByTime(30_000))

    expect(screen.getByRole('heading', { name: 'Analysis completed successfully' })).toBeInTheDocument()
    expect(screen.queryByText('Project page')).not.toBeInTheDocument()
  })

  it('goes back once the run it was watching finishes cleanly', () => {
    setProgress({ status: 'RUNNING', current_layer: 'L3', progress_percent: 30 })
    const view = page()

    setProgress({ ...FINISHED })
    act(() => view.again())

    expect(screen.getByText('Returning to the project in a moment.')).toBeInTheDocument()
    act(() => void vi.advanceTimersByTime(3000))
    expect(screen.getByText('Project page')).toBeInTheDocument()
  })

  it('does not carry the watch over to the next job on the same route', () => {
    // `Retry` moves to another job id without remounting the page, so the memory of having
    // watched a run belongs to the job, not to the component.
    setProgress({ status: 'RUNNING', current_layer: 'L3', progress_percent: 30 })
    page()

    setProgress({ ...FINISHED, job_id: 'job-2' })
    act(() => jump?.('/projects/p1/analysis/job-2', { replace: true }))
    act(() => void vi.advanceTimersByTime(30_000))

    expect(screen.queryByText('Project page')).not.toBeInTheDocument()
  })

  it('keeps the reader on a watched run that ended with warnings', () => {
    setProgress({ status: 'RUNNING', current_layer: 'scanning', progress_percent: 70 })
    const view = page()

    setProgress({ ...FINISHED, error_message: 'SonarQube scan failed: server is not operational' })
    act(() => view.again())
    act(() => void vi.advanceTimersByTime(30_000))

    expect(screen.getByRole('heading', { name: 'This run is incomplete' })).toBeInTheDocument()
    expect(screen.queryByText('Project page')).not.toBeInTheDocument()
  })
})
