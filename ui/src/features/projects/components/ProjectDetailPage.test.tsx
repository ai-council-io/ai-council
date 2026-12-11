import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { AxiosError, type AxiosResponse } from 'axios'
import type { JobSummary, Project } from '@/types/api'

const mockProject: Project = {
  id: 'proj-42',
  name: 'Council Backend',
  repository_url: 'https://github.com/example/council',
  languages: ['python', 'typescript', 'php'],
  description: 'Multi-language service',
}

let mockUseProjectReturn = {
  data: mockProject as Project | undefined,
  isLoading: false,
  error: null as Error | null,
}

let mockUseAnalysisJobsReturn: { data: { jobs: JobSummary[]; total: number } } = {
  data: { jobs: [], total: 0 },
}

vi.mock('react-router', () => ({
  useParams: () => ({ id: 'proj-42' }),
  useNavigate: () => vi.fn(),
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => <a href={to}>{children}</a>,
}))

vi.mock('../api/use-project', () => ({
  useProject: () => mockUseProjectReturn,
}))

vi.mock('@/features/analysis/api/use-analysis-jobs', () => ({
  useAnalysisJobs: () => mockUseAnalysisJobsReturn,
}))

vi.mock('./ProjectOverviewStats', () => ({
  ProjectOverviewStats: () => <div data-testid="overview-stats" />,
}))

vi.mock('./ProjectExploreGrid', () => ({
  ProjectExploreGrid: () => <div data-testid="explore-grid" />,
}))

vi.mock('./ProjectCompositionCard', () => ({
  ProjectCompositionCard: () => <div data-testid="composition-card" />,
}))

vi.mock('./ProjectKnowledgeCard', () => ({
  ProjectKnowledgeCard: () => <div data-testid="knowledge-card" />,
}))

vi.mock('@/features/defects/components/ProjectDefectsCard', () => ({
  ProjectDefectsCard: () => <div data-testid="defects-card" />,
}))

vi.mock('./ProjectActivityCard', () => ({
  ProjectActivityCard: () => <div data-testid="activity-card" />,
}))

vi.mock('@/features/analysis/components/StartAnalysisDialog', () => ({
  StartAnalysisDialog: () => <div data-testid="start-analysis-dialog" />,
}))

vi.mock('@/features/analysis/components/AnalysisHistory', () => ({
  AnalysisHistory: () => <div data-testid="analysis-history" />,
}))

// The notice carries its own tests (ProjectPurgeNotice.test.tsx) and mutation hooks that need a
// QueryClient; here it is only asked whether the page mounts it.
vi.mock('./ProjectPurgeNotice', () => ({
  ProjectPurgeNotice: ({ project }: { project: Project }) =>
    project.purge ? <div data-testid="purge-notice" /> : null,
}))

vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => ({ isAdmin: true }),
}))

vi.mock('../lib/use-can-manage-project', () => ({
  useCanOnProject: () => () => true,
}))

describe('ProjectDetailPage', () => {
  beforeEach(() => {
    mockUseProjectReturn = {
      data: mockProject,
      isLoading: false,
      error: null,
    }
    mockUseAnalysisJobsReturn = {
      data: { jobs: [], total: 0 },
    }
  })

  async function renderPage() {
    const mod = await import('./ProjectDetailPage')
    return render(<mod.default />)
  }

  it('renders project name', async () => {
    await renderPage()
    expect(screen.getByText('Council Backend')).toBeInTheDocument()
  })

  it('renders all language badges', async () => {
    await renderPage()
    expect(screen.getByText('python')).toBeInTheDocument()
    expect(screen.getByText('typescript')).toBeInTheDocument()
    expect(screen.getByText('php')).toBeInTheDocument()
  })

  it('shows no analysis status: the gateway invented "active" and sends none now', async () => {
    await renderPage()
    expect(screen.queryByText(/^(active|created|completed)$/)).toBeNull()
  })

  it('renders description', async () => {
    await renderPage()
    expect(screen.getByText('Multi-language service')).toBeInTheDocument()
  })

  it('handles project with empty languages', async () => {
    mockUseProjectReturn = {
      data: { ...mockProject, languages: [] },
      isLoading: false,
      error: null,
    }
    await renderPage()
    expect(screen.getByText('Council Backend')).toBeInTheDocument()
    expect(screen.queryByText('python')).not.toBeInTheDocument()
  })

  it('handles project with single language', async () => {
    mockUseProjectReturn = {
      data: { ...mockProject, languages: ['python'] },
      isLoading: false,
      error: null,
    }
    await renderPage()
    expect(screen.getByText('python')).toBeInTheDocument()
    expect(screen.queryByText('typescript')).not.toBeInTheDocument()
  })

  it('shows loading state', async () => {
    mockUseProjectReturn = { data: undefined, isLoading: true, error: null }
    await renderPage()
    expect(screen.queryByText('Council Backend')).not.toBeInTheDocument()
  })

  it('shows error state', async () => {
    mockUseProjectReturn = { data: undefined, isLoading: false, error: new Error('Not found') }
    await renderPage()
    expect(screen.getByText(/Failed to load project/)).toBeInTheDocument()
  })

  // The page is an overview now: every management block moved to
  // /projects/:id/settings. The entry point is the sidebar's Settings item,
  // which is gated on project_feature:settings:view — a header button here
  // would duplicate it and show it to callers the route guard bounces.
  it('neither hosts the management sections nor duplicates the sidebar settings entry', async () => {
    const { container } = await renderPage()
    expect(screen.queryByText('Settings')).not.toBeInTheDocument()
    expect(container.querySelector('a[href="/projects/proj-42/settings"]')).toBeNull()
    expect(container.textContent).not.toContain('Danger Zone')
    expect(container.textContent).not.toContain('Clear Data')
  })

  // Composition, knowledge and running work are what the overview gained
  // when the settings blocks left.
  it('renders the project pulse rail', async () => {
    await renderPage()
    expect(screen.getByTestId('composition-card')).toBeInTheDocument()
    expect(screen.getByTestId('knowledge-card')).toBeInTheDocument()
    expect(screen.getByTestId('activity-card')).toBeInTheDocument()
    expect(screen.getByTestId('explore-grid')).toBeInTheDocument()
  })

  // A project's programs are a page of the project the open build does not have (ADR-236); the
  // line names them where a paid build puts its Programs item — on the project's own page (RM-7.6).
  it('names the programs a paid build would add, on the page that reads the project', async () => {
    await renderPage()
    expect(screen.getByText(/Available in AI Council Enterprise: Programs\./)).toBeInTheDocument()
  })

  // The compact list is the DEFAULT view of a project's runs: a run that
  // finished with an external step missing (dead SonarQube) must not look
  // identical to a clean one here, or the admin never learns to expand.
  it('marks a completed run that carries an error message as warned', async () => {
    mockUseAnalysisJobsReturn = {
      data: {
        jobs: [{
          id: 'job-1',
          project_id: 'proj-42',
          status: 'COMPLETED',
          progress: 1,
          current_layer: null,
          started_at: '2026-07-11T12:00:00Z',
          finished_at: '2026-07-11T12:00:09Z',
          error_message: 'Scan of x via sonarqube failed: SonarQube is not operational',
        }],
        total: 1,
      },
    }
    await renderPage()
    expect(screen.getByText('warnings')).toBeInTheDocument()
    expect(screen.getByText('COMPLETED')).toHaveClass('bg-amber-500/10')
  })

  it('leaves a clean completed run unmarked', async () => {
    mockUseAnalysisJobsReturn = {
      data: {
        jobs: [{
          id: 'job-2',
          project_id: 'proj-42',
          status: 'COMPLETED',
          progress: 1,
          current_layer: null,
          started_at: '2026-07-11T12:00:00Z',
          finished_at: '2026-07-11T12:00:09Z',
          error_message: null,
        }],
        total: 1,
      },
    }
    await renderPage()
    expect(screen.queryByText('warnings')).not.toBeInTheDocument()
    expect(screen.getByText('COMPLETED')).toHaveClass('bg-green-500/10')
  })

})

describe('ProjectDetailPage under a purge (ADR-180)', () => {
  beforeEach(() => {
    mockUseAnalysisJobsReturn = { data: { jobs: [], total: 0 } }
  })

  async function renderWith(purge: Project['purge']) {
    mockUseProjectReturn = { data: { ...mockProject, purge }, isLoading: false, error: null }
    const mod = await import('./ProjectDetailPage')
    return render(<mod.default />)
  }

  it('says the project is going away and does not offer an analysis the server refuses', async () => {
    await renderWith({ kind: 'delete', requested_at: null, requested_by: null, error: null })
    expect(screen.getByTestId('purge-notice')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /analyze/i })).toBeDisabled()
  })

  it('offers the analysis again once a clear stopped — the project is whole', async () => {
    await renderWith({ kind: 'clear', requested_at: null, requested_by: null, error: 'stopped' })
    expect(screen.getByRole('button', { name: /analyze/i })).toBeEnabled()
  })

  it('shows no notice and a live Analyze without a purge', async () => {
    await renderWith(null)
    expect(screen.queryByTestId('purge-notice')).toBeNull()
    expect(screen.getByRole('button', { name: /analyze/i })).toBeEnabled()
  })

  // The hook's pair when the deletion this page showed finishes: the last project read, and the
  // 404 that ended it (pinned on the real library in use-project-purge.test.tsx). Measured
  // 2026-09-28: the page answered the finished deletion with "Failed to load project".
  it('says the project was deleted when the deletion it showed finishes', async () => {
    mockUseProjectReturn = {
      data: {
        ...mockProject,
        purge: { kind: 'delete', requested_at: null, requested_by: null, error: null },
      },
      isLoading: false,
      error: new AxiosError('Request failed', 'ERR_BAD_REQUEST', undefined, undefined, {
        status: 404,
        data: { detail: 'Project not found: proj-42' },
      } as AxiosResponse),
    }
    const mod = await import('./ProjectDetailPage')
    render(<mod.default />)

    expect(screen.getByTestId('project-unavailable')).toHaveTextContent(
      'Council Backend was deleted',
    )
    expect(screen.queryByText(/failed to load/i)).toBeNull()
  })
})
