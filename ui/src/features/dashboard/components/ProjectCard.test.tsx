import type { ReactNode } from 'react'
import { beforeEach, describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ProjectCard } from './ProjectCard'
import type { HealthScoreResponse, Project } from '@/types/api'

vi.mock('react-router', () => ({
  // The card IS its own link (no nested button), so stub Link as a plain anchor.
  Link: ({ to, children }: { to: string; children?: ReactNode }) => <a href={to}>{children}</a>,
}))

const health: { data: HealthScoreResponse | undefined } = { data: undefined }
const useHealthScore = vi.fn<(projectId: string | undefined) => typeof health>(() => health)
vi.mock('@/features/projects/api/use-health-score', () => ({
  useHealthScore: (projectId: string | undefined) => useHealthScore(projectId),
}))

const MEASURED: HealthScoreResponse = {
  score: 7.5,
  color: 'green',
  breakdown: {
    maintainability: 0.8, reliability: 0.9, security: null, structure: 1,
    critical_issues: 0, critical_issues_not_current: 0,
  },
  provenance: {
    maintainability: { decided_by: 'native', native: 0.8, external: null },
    reliability: { decided_by: 'native', native: 0.9, external: null },
    security: { decided_by: null, native: null, external: null },
    structure: { decided_by: 'native', native: 1, external: null },
  },
}
const NOTHING_MEASURED: HealthScoreResponse = {
  score: null,
  color: null,
  breakdown: {
    maintainability: null, reliability: null, security: null, structure: null,
    critical_issues: 0, critical_issues_not_current: 0,
  },
  provenance: {
    maintainability: { decided_by: null, native: null, external: null },
    reliability: { decided_by: null, native: null, external: null },
    security: { decided_by: null, native: null, external: null },
    structure: { decided_by: null, native: null, external: null },
  },
}

describe('ProjectCard', () => {
  beforeEach(() => {
    health.data = undefined
    useHealthScore.mockClear()
  })

  const baseProject: Project = {
    id: 'proj-1',
    name: 'My Service',
    repository_url: '/projects/my-service',
    languages: ['python', 'typescript'],
    description: 'A multi-language project',
    owner_id: 'user-1',
  }

  it('renders project name and description', () => {
    render(<ProjectCard project={baseProject} />)
    expect(screen.getByText('My Service')).toBeInTheDocument()
    expect(screen.getByText('A multi-language project')).toBeInTheDocument()
  })

  it('renders all language badges', () => {
    render(<ProjectCard project={baseProject} />)
    expect(screen.getByText('python')).toBeInTheDocument()
    expect(screen.getByText('typescript')).toBeInTheDocument()
  })

  it('renders single language badge', () => {
    const project: Project = { ...baseProject, languages: ['php'] }
    render(<ProjectCard project={project} />)
    expect(screen.getByText('php')).toBeInTheDocument()
    expect(screen.queryByText('python')).not.toBeInTheDocument()
  })

  it('handles empty languages array', () => {
    const project: Project = { ...baseProject, languages: [] }
    render(<ProjectCard project={project} />)
    expect(screen.getByText('My Service')).toBeInTheDocument()
    expect(screen.queryByText('python')).not.toBeInTheDocument()
  })

  describe('health (2026-09-23: the badge was gated on a status nothing produced)', () => {
    it("asks for the project's health and shows its score", () => {
      health.data = MEASURED
      render(<ProjectCard project={baseProject} />)
      expect(useHealthScore).toHaveBeenCalledWith('proj-1')
      expect(screen.getByTestId('health-badge')).toHaveTextContent('7.5')
    })

    it('shows no badge when nothing could be measured', () => {
      health.data = NOTHING_MEASURED
      render(<ProjectCard project={baseProject} />)
      expect(screen.queryByTestId('health-badge')).toBeNull()
    })

    it('shows no analysis status: the gateway invented one and sends none now', () => {
      render(<ProjectCard project={baseProject} />)
      expect(screen.queryByText(/^(active|created|completed)$/)).toBeNull()
    })
  })

  it('shows fallback description when none provided', () => {
    const project: Project = { ...baseProject, description: null }
    render(<ProjectCard project={project} />)
    expect(screen.getByText('No description')).toBeInTheDocument()
  })

  it('opens the project through its own address', () => {
    render(<ProjectCard project={baseProject} />)
    const link = screen.getByRole('link', { name: /my service/i })
    expect(link).toHaveAttribute('href', '/projects/proj-1')
  })

  it('offers no Analyze action: an analysis starts from the project page', () => {
    // The dashboard is a chooser. Starting a run is a rare action with its own
    // settings dialog, so it lives on the project page (ProjectDetailPage), not
    // on every card.
    render(<ProjectCard project={baseProject} />)
    expect(screen.queryByRole('button', { name: /analyze/i })).toBeNull()
  })

  describe('ownerless badge (M6)', () => {
    it('renders the "no owner" badge when owner_id is empty', () => {
      const project: Project = { ...baseProject, owner_id: '' }
      render(<ProjectCard project={project} />)
      expect(screen.getByTestId('no-owner-badge')).toHaveTextContent('no owner')
    })

    it('renders the "no owner" badge when owner_id is absent', () => {
      const project: Project = { ...baseProject }
      delete project.owner_id
      render(<ProjectCard project={project} />)
      expect(screen.getByTestId('no-owner-badge')).toBeInTheDocument()
    })

    it('does not render the badge when owner_id is set', () => {
      render(<ProjectCard project={baseProject} />)
      expect(screen.queryByTestId('no-owner-badge')).toBeNull()
    })
  })

  describe('repository summary (ADR-046, M6.5)', () => {
    it('shows repo count and providers for a multi-repo project', () => {
      const project: Project = {
        ...baseProject,
        repositories: [
          { id: 'r1', project_id: 'p1', name: 'api', description: '',
            provider: 'gitlab', canonical_url: 'x' },
          { id: 'r2', project_id: 'p1', name: 'web', description: '',
            provider: 'local', canonical_url: 'y' },
        ],
      }
      render(<ProjectCard project={project} />)
      const summary = screen.getByTestId('repo-summary')
      expect(summary.textContent).toContain('2 repositories')
      expect(summary.textContent).toContain('gitlab + local')
    })

    it('shows the no-code line for a zero-repo project', () => {
      render(<ProjectCard project={{ ...baseProject, repositories: [] }} />)
      expect(screen.getByTestId('repo-summary').textContent).toContain(
        'No code — knowledge & chat only',
      )
    })

    it('renders no summary for legacy responses without repositories', () => {
      render(<ProjectCard project={baseProject} />)
      expect(screen.queryByTestId('repo-summary')).toBeNull()
    })
  })
})

describe('ProjectCard under a purge (ADR-180)', () => {
  const base: Project = {
    id: 'proj-1',
    name: 'keycloak',
    repository_url: null,
    languages: ['java'],
    description: null,
    owner_id: 'user-1',
  }

  function withPurge(kind: 'delete' | 'clear', error: string | null = null): Project {
    return { ...base, purge: { kind, requested_at: null, requested_by: null, error } }
  }

  it('says a project is being deleted', () => {
    render(<ProjectCard project={withPurge('delete')} />)
    expect(screen.getByTestId('purge-badge')).toHaveTextContent(/deleting/i)
  })

  it('puts the reason a deletion stopped on the card, in the server words', () => {
    const said = 'Deleting the project graph data did not finish: graph-service timed out'
    render(<ProjectCard project={withPurge('delete', said)} />)
    expect(screen.getByTestId('purge-badge')).toHaveTextContent(/deletion stopped/i)
    expect(screen.getByTestId('purge-reason')).toHaveTextContent(said)
  })

  it('shows a clear under way and names a clear that stopped', () => {
    const { rerender } = render(<ProjectCard project={withPurge('clear')} />)
    expect(screen.getByTestId('purge-badge')).toHaveTextContent(/clearing/i)

    rerender(<ProjectCard project={withPurge('clear', 'stopped')} />)
    expect(screen.getByTestId('purge-badge')).toHaveTextContent(/clear stopped/i)
  })

  it('shows no purge badge on a project with none', () => {
    render(<ProjectCard project={base} />)
    expect(screen.queryByTestId('purge-badge')).toBeNull()
  })
})
