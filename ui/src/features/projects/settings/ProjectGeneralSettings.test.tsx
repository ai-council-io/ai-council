import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import type { Project } from '@/types/api'
import ProjectGeneralSettings from './ProjectGeneralSettings'

let mockProject: Project

vi.mock('./use-settings-context', () => ({
  useProjectSettingsContext: () => ({ project: mockProject, canManage: false }),
}))

vi.mock('sonner', () => ({ toast: { error: vi.fn() } }))

describe('ProjectGeneralSettings', () => {
  beforeEach(() => {
    mockProject = {
      id: '0f0e7d0e-1111-2222-3333-444455556666',
      name: 'Council Backend',
      repository_url: '/projects/council',
      languages: ['python', 'typescript'],
      description: null,
      provider: 'github',
      canonical_url: 'https://github.com/example/council',
      default_branch: 'main',
      repositories: [],
    }
  })

  it('shows the identity facts an operator needs', () => {
    render(<ProjectGeneralSettings />)
    expect(screen.getByText('Council Backend')).toBeInTheDocument()
    expect(screen.getByText(mockProject.id)).toBeInTheDocument()
    expect(screen.getByText('main')).toBeInTheDocument()
    expect(screen.getByText('python')).toBeInTheDocument()
    expect(screen.getByText('https://github.com/example/council')).toBeInTheDocument()
  })

  // The project id is what every MCP tool asks for, so copying it must not
  // mean selecting a uuid by hand.
  it('copies the project id to the clipboard', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.assign(navigator, { clipboard: { writeText } })

    render(<ProjectGeneralSettings />)
    fireEvent.click(screen.getByLabelText('Copy project ID'))

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(mockProject.id))
  })

  it('says a local project has no forge origin rather than showing local://', () => {
    mockProject = { ...mockProject, provider: 'local', canonical_url: 'local://abc' }
    render(<ProjectGeneralSettings />)
    expect(screen.queryByText('local://abc')).not.toBeInTheDocument()
    expect(screen.getByText('/projects/council')).toBeInTheDocument()
  })

  it('does not claim a project was analyzed when it never was', () => {
    render(<ProjectGeneralSettings />)
    expect(screen.getByText('Never analyzed')).toBeInTheDocument()
  })
})
