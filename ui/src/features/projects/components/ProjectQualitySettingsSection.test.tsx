import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

import type { Project } from '@/types/api'

const mockMutate = vi.fn()
const mutationState = { isPending: false }

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}))

vi.mock('../api/use-update-project-settings', () => ({
  useUpdateProjectSettings: () => ({
    isPending: mutationState.isPending,
    mutate: mockMutate,
  }),
}))

import { ProjectQualitySettingsSection } from './ProjectQualitySettingsSection'

function makeProject(over: Partial<Project> = {}): Project {
  return {
    id: 'p-1',
    name: 'demo',
    repository_url: null,
    languages: [],
    description: null,
    ...over,
  }
}

beforeEach(() => {
  mockMutate.mockReset()
  mutationState.isPending = false
})

describe('ProjectQualitySettingsSection', () => {
  it('prefills the inputs from project.settings.precommit', () => {
    render(
      <ProjectQualitySettingsSection
        project={makeProject({
          settings: { precommit: { lint_command: 'make lint', test_command: 'pytest' } },
        })}
        canManage
      />,
    )
    expect(screen.getByLabelText(/lint command/i)).toHaveValue('make lint')
    expect(screen.getByLabelText(/test command/i)).toHaveValue('pytest')
  })

  it('starts empty when no settings are set', () => {
    render(<ProjectQualitySettingsSection project={makeProject()} canManage />)
    expect(screen.getByLabelText(/lint command/i)).toHaveValue('')
    expect(screen.getByLabelText(/test command/i)).toHaveValue('')
  })

  it('Save is disabled until a field changes', () => {
    render(
      <ProjectQualitySettingsSection
        project={makeProject({ settings: { precommit: { lint_command: 'make lint' } } })}
        canManage
      />,
    )
    const save = screen.getByTestId('project-quality-save')
    expect(save).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/lint command/i), {
      target: { value: 'make lint-strict' },
    })
    expect(save).toBeEnabled()
  })

  it('a whitespace-only edit does not enable Save (dirty compares trimmed)', () => {
    render(
      <ProjectQualitySettingsSection
        project={makeProject({ settings: { precommit: { lint_command: 'make lint' } } })}
        canManage
      />,
    )
    fireEvent.change(screen.getByLabelText(/lint command/i), {
      target: { value: '  make lint  ' },
    })
    expect(screen.getByTestId('project-quality-save')).toBeDisabled()
  })

  it('sends the whole precommit section (trimmed) on save', () => {
    render(<ProjectQualitySettingsSection project={makeProject()} canManage />)
    fireEvent.change(screen.getByLabelText(/lint command/i), {
      target: { value: '  npm run lint  ' },
    })
    fireEvent.change(screen.getByLabelText(/test command/i), {
      target: { value: 'npm test' },
    })
    fireEvent.click(screen.getByTestId('project-quality-save'))
    expect(mockMutate).toHaveBeenCalledTimes(1)
    const [patch, options] = mockMutate.mock.calls[0]
    expect(patch).toEqual({
      precommit: { lint_command: 'npm run lint', test_command: 'npm test' },
    })
    expect(options).toMatchObject({
      onSuccess: expect.any(Function),
      onError: expect.any(Function),
    })
  })

  it('disables inputs + Save while the mutation is pending', () => {
    mutationState.isPending = true
    render(
      <ProjectQualitySettingsSection
        project={makeProject({ settings: { precommit: { lint_command: 'x' } } })}
        canManage
      />,
    )
    expect(screen.getByLabelText(/lint command/i)).toBeDisabled()
    expect(screen.getByTestId('project-quality-save')).toBeDisabled()
  })

  // A viewer still benefits from seeing which commands a task will run; only
  // editing them is owner-or-admin.
  it('shows the commands read-only to a viewer', () => {
    render(
      <ProjectQualitySettingsSection
        project={makeProject({ settings: { precommit: { lint_command: 'make lint' } } })}
        canManage={false}
      />,
    )
    expect(screen.getByLabelText(/lint command/i)).toHaveValue('make lint')
    expect(screen.getByLabelText(/lint command/i)).toBeDisabled()
    expect(screen.queryByTestId('project-quality-save')).not.toBeInTheDocument()
  })
})
