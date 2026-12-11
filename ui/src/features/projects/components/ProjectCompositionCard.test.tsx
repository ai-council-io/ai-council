import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { Project, ProjectRepository } from '@/types/api'
import { ProjectCompositionCard } from './ProjectCompositionCard'

vi.mock('react-router', () => ({
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
}))

const baseProject: Project = {
  id: 'proj-1',
  name: 'Council',
  repository_url: null,
  languages: ['python'],
  description: null,
}

function repo(overrides: Partial<ProjectRepository>): ProjectRepository {
  return {
    id: 'r1',
    project_id: 'proj-1',
    name: 'backend',
    description: '',
    provider: 'github',
    canonical_url: 'https://github.com/x/backend',
    default_branch: 'main',
    ...overrides,
  }
}

describe('ProjectCompositionCard', () => {
  it('lists repositories with their branch and provider', () => {
    render(
      <ProjectCompositionCard
        project={{
          ...baseProject,
          repositories: [
            repo({}),
            repo({ id: 'r2', name: 'ui', provider: 'local', default_branch: 'dev' }),
          ],
        }}
      />,
    )
    expect(screen.getByText('backend')).toBeInTheDocument()
    expect(screen.getByText('ui')).toBeInTheDocument()
    expect(screen.getByText('main')).toBeInTheDocument()
    expect(screen.getByText('dev')).toBeInTheDocument()
    expect(screen.getByText('github')).toBeInTheDocument()
    expect(screen.getByText('2 repositories · github + local')).toBeInTheDocument()
  })

  // A code-less project is a supported shape (knowledge & chat only), not an
  // error — it must read as a statement, not as a blank card.
  it('states plainly when the project has no code', () => {
    render(<ProjectCompositionCard project={{ ...baseProject, repositories: [] }} />)
    expect(screen.getByText('No code — knowledge & chat only')).toBeInTheDocument()
  })

  it('sends management to the settings section', () => {
    render(<ProjectCompositionCard project={{ ...baseProject, repositories: [repo({})] }} />)
    expect(screen.getByText('Manage').closest('a')).toHaveAttribute(
      'href',
      '/projects/proj-1/settings/repositories',
    )
  })
})
