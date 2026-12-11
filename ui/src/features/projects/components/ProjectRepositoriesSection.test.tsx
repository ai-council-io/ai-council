import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import type { Project, ProjectRepository } from '@/types/api'

import { ProjectRepositoriesSection } from './ProjectRepositoriesSection'

// Mutation hooks are exercised through their own API layer; the section
// tests assert rendering + which mutation gets invoked.
const addMutate = vi.fn()
const updateMutate = vi.fn()
const removeMutate = vi.fn()

vi.mock('../api/use-repositories', () => ({
  useAddRepository: () => ({ mutate: addMutate, isPending: false }),
  useUpdateRepository: () => ({ mutate: updateMutate, isPending: false }),
  useRemoveRepository: () => ({ mutate: removeMutate, isPending: false }),
}))

vi.mock('@/features/settings/forges/api/use-forges', () => ({
  useForgeConnections: () => ({ data: { connections: [] } }),
}))

function repo(over: Partial<ProjectRepository> = {}): ProjectRepository {
  return {
    id: 'r-1',
    project_id: 'p-1',
    name: 'api',
    description: 'backend API',
    provider: 'gitlab',
    canonical_url: 'https://gl.example/team/api.git',
    provider_repo_id: '42',
    default_branch: 'main',
    local_path: null,
    ...over,
  }
}

function makeProject(repos: ProjectRepository[]): Project {
  return {
    id: 'p-1',
    name: 'demo',
    repository_url: null,
    languages: [],
    description: null,
    repositories: repos,
  }
}

function renderSection(repos: ProjectRepository[], canManage = true) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <ProjectRepositoriesSection project={makeProject(repos)} canManage={canManage} />
    </QueryClientProvider>,
  )
}

describe('ProjectRepositoriesSection', () => {
  it('renders the zero-repo empty state', () => {
    renderSection([])
    expect(screen.getByText(/no repositories/i)).toBeInTheDocument()
    expect(screen.getByText(/no code yet/i)).toBeInTheDocument()
  })

  it('lists repositories with provider and branch', () => {
    renderSection([
      repo(),
      repo({
        id: 'r-2',
        name: 'web',
        provider: 'local',
        description: '',
        local_path: '/projects/web',
        current_branch: 'develop',
      }),
    ])
    const rows = screen.getAllByTestId('repository-row')
    expect(rows).toHaveLength(2)
    expect(screen.getByText('api')).toBeInTheDocument()
    expect(screen.getByText('backend API')).toBeInTheDocument()
    expect(screen.getByText('web')).toBeInTheDocument()
    // Local repo without a description falls back to its path.
    expect(screen.getByText('/projects/web')).toBeInTheDocument()
    expect(screen.getByText('develop')).toBeInTheDocument()
  })

  it('saves an edited description through the update mutation', () => {
    renderSection([repo()])
    fireEvent.click(screen.getByLabelText('Edit api description'))
    const input = screen.getByPlaceholderText(/what lives in this repository/i)
    fireEvent.change(input, { target: { value: 'core service' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(updateMutate).toHaveBeenCalledWith(
      expect.objectContaining({
        projectId: 'p-1',
        repositoryId: 'r-1',
        description: 'core service',
      }),
      expect.anything(),
    )
  })

  it('removes a repository after the confirm dialog', () => {
    renderSection([repo()])
    fireEvent.click(screen.getByLabelText('Remove api'))
    fireEvent.click(screen.getByRole('button', { name: /remove repository/i }))
    expect(removeMutate).toHaveBeenCalledWith(
      { projectId: 'p-1', repositoryId: 'r-1' },
      expect.anything(),
    )
  })

  it('opens the add dialog with forge and local tabs', () => {
    renderSection([])
    fireEvent.click(screen.getByRole('button', { name: /add repository/i }))
    expect(screen.getByRole('tab', { name: /from forge/i })).toBeInTheDocument()
    expect(
      screen.getByRole('tab', { name: /local directory/i }),
    ).toBeInTheDocument()
    // No forge connections in this fixture → guidance instead of a picker.
    expect(screen.getByText(/no forge connections yet/i)).toBeInTheDocument()
  })

  // A viewer may read the repository set (the list endpoint is visibility-
  // gated, not owner-gated) but every mutation is owner-or-admin. Showing the
  // controls would only hand out 403s.
  it('keeps the list readable but drops every control for a viewer', () => {
    renderSection([repo()], false)
    expect(screen.getByText('api')).toBeInTheDocument()
    expect(screen.getByText('backend API')).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /add repository/i }),
    ).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Edit api description')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Remove api')).not.toBeInTheDocument()
  })
})

describe('a repository the forge is refusing', () => {
  // The only surface that says WHY a repository went quiet. Without it the
  // commit-poll backoff (migration 063) is indistinguishable from a repository
  // nobody pushes to: both simply stop producing analyses.
  it('names the refusal and when it will be retried', () => {
    renderSection([
      repo({
        poll_consecutive_failures: 4,
        poll_last_error: 'forge HTTP 404',
        poll_next_at: '2026-09-18T15:00:00+00:00',
      }),
    ])

    const notice = screen.getByTestId('repository-poll-backoff')
    expect(notice).toHaveTextContent('forge HTTP 404')
    expect(notice).toHaveTextContent(/refused the last 4/i)
    expect(notice).toHaveTextContent(/next attempt/i)
  })

  it('says nothing about a repository that is answering', () => {
    // The control. A line that is always there is a line nobody reads, and this
    // one has to be noticed exactly when it appears.
    renderSection([repo()])

    expect(screen.queryByTestId('repository-poll-backoff')).toBeNull()
  })

  it('stays quiet when the count moved but no cause was recorded', () => {
    // Half a fact is not a warning: naming a failure with no reason would send
    // the reader looking for something the row cannot tell them.
    renderSection([repo({ poll_consecutive_failures: 2, poll_last_error: null })])

    expect(screen.queryByTestId('repository-poll-backoff')).toBeNull()
  })
})
