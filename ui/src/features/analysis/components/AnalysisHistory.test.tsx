/**
 * A COMPLETED job that carries an `error_message` finished with work missing
 * — a source scan that never ran, a failed pull. The history table used to
 * render it in the same green as a clean run and drop the message entirely,
 * which is how a parked SonarQube stayed invisible across analyses.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import type { JobSummary } from '@/types/api'

const jobsState: { jobs: JobSummary[] } = { jobs: [] }

vi.mock('../api/use-analysis-jobs', () => ({
  useAnalysisJobs: () => ({ data: { jobs: jobsState.jobs, total: jobsState.jobs.length }, isLoading: false }),
}))

import { AnalysisHistory } from './AnalysisHistory'

const SONAR_WARNING =
  'SonarQube scan failed: server is not operational (status=DB_MIGRATION_NEEDED). ' +
  'Fix: docs/troubleshooting.md §32.'

function job(overrides: Partial<JobSummary> = {}): JobSummary {
  return {
    id: 'job-1',
    project_id: 'p1',
    status: 'COMPLETED',
    progress: 1,
    current_layer: 'completed',
    error_message: null,
    started_at: '2026-07-11T10:00:00Z',
    finished_at: '2026-07-11T10:05:00Z',
    ...overrides,
  }
}

function renderHistory() {
  return render(
    <MemoryRouter>
      <AnalysisHistory projectId="p1" onStartAnalysis={vi.fn()} />
    </MemoryRouter>,
  )
}

beforeEach(() => {
  jobsState.jobs = []
})

describe('AnalysisHistory — completed with warnings', () => {
  it('flags a completed job that carries an error message', () => {
    jobsState.jobs = [job({ error_message: SONAR_WARNING })]
    renderHistory()

    expect(screen.getByText('warnings')).toBeInTheDocument()
  })

  it('shows the message itself, not just the badge', () => {
    jobsState.jobs = [job({ error_message: SONAR_WARNING })]
    renderHistory()

    expect(screen.getByText(SONAR_WARNING)).toBeInTheDocument()
  })

  it('tones the status badge amber instead of green', () => {
    jobsState.jobs = [job({ error_message: SONAR_WARNING })]
    renderHistory()

    const badge = screen.getByText('COMPLETED')
    expect(badge.className).toContain('bg-amber-500/10')
    expect(badge.className).not.toContain('bg-green-500/10')
  })

  it('leaves a clean completed job green and unannotated', () => {
    jobsState.jobs = [job()]
    renderHistory()

    const badge = screen.getByText('COMPLETED')
    expect(badge.className).toContain('bg-green-500/10')
    expect(screen.queryByText('warnings')).not.toBeInTheDocument()
  })

  it('does not flag a FAILED job as merely warned', () => {
    jobsState.jobs = [job({ status: 'FAILED', error_message: 'boom' })]
    renderHistory()

    expect(screen.queryByText('warnings')).not.toBeInTheDocument()
    expect(screen.getByText('FAILED').className).toContain('bg-red-500/10')
  })
})

describe('AnalysisHistory — notices', () => {
  const NOTICE = 'Knowledge bindings refreshed for 184 of 1949 entries this run'

  it('shows a notice under a clean run without calling it a warning', () => {
    jobsState.jobs = [job({ notices: [NOTICE] })]
    renderHistory()

    expect(screen.getByTestId('job-notices-row')).toHaveTextContent(NOTICE)
    expect(screen.queryByText('warnings')).not.toBeInTheDocument()
    expect(screen.getByText('COMPLETED').className).toContain('bg-green-500/10')
  })

  it('adds no row when a run has nothing to say', () => {
    jobsState.jobs = [job({ notices: [] })]
    renderHistory()

    expect(screen.queryByTestId('job-notices-row')).not.toBeInTheDocument()
  })
})

describe('AnalysisHistory — the commit each run started from (ADR-203)', () => {
  it('shows the short sha and the subject in the row', () => {
    jobsState.jobs = [job({
      commits: [{
        repo: 'keycloak', sha: '4f0c2a9e1b7d3c5a6e8f90123456789abcdef012',
        subject: 'Fix the Organizations domain lookup', committed_at: '2026-10-11T09:30:00+02:00',
      }],
    })]
    renderHistory()
    expect(screen.getByText('Commit')).toBeInTheDocument()
    expect(screen.getByText('4f0c2a9')).toBeInTheDocument()
    expect(screen.getByText('Fix the Organizations domain lookup')).toBeInTheDocument()
  })

  it('a run older than the record says it has none', () => {
    jobsState.jobs = [job({ commits: null })]
    renderHistory()
    expect(screen.getByText('not recorded')).toBeInTheDocument()
  })
})
