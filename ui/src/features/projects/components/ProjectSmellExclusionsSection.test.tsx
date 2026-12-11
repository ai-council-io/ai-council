import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'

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

import { ProjectSmellExclusionsSection } from './ProjectSmellExclusionsSection'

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

describe('ProjectSmellExclusionsSection', () => {
  it('prefills the field from settings.smell_exclusions.paths', () => {
    render(
      <ProjectSmellExclusionsSection
        project={makeProject({
          settings: { smell_exclusions: { paths: 'tests/reference\nvendor' } },
        })}
        canManage
      />,
    )
    expect(screen.getByLabelText(/excluded paths/i)).toHaveValue(
      'tests/reference\nvendor',
    )
  })

  it('starts empty and shows no readout when nothing is set', () => {
    render(<ProjectSmellExclusionsSection project={makeProject()} canManage />)
    expect(screen.getByLabelText(/excluded paths/i)).toHaveValue('')
    expect(screen.queryByTestId('parsed-patterns')).not.toBeInTheDocument()
  })

  it('shows what the typed patterns resolve to', () => {
    render(<ProjectSmellExclusionsSection project={makeProject()} canManage />)
    fireEvent.change(screen.getByLabelText(/excluded paths/i), {
      target: { value: 'tests/reference, vendor' },
    })
    const list = screen.getByTestId('parsed-patterns')
    expect(within(list).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'tests/reference',
      'vendor',
    ])
    expect(screen.getByText(/2 patterns in effect/i)).toBeInTheDocument()
  })

  it('warns that a re-include pattern will be ignored', () => {
    render(<ProjectSmellExclusionsSection project={makeProject()} canManage />)
    fireEvent.change(screen.getByLabelText(/excluded paths/i), {
      target: { value: 'vendor\n!vendor/keep' },
    })
    expect(screen.getByTestId('dropped-patterns')).toHaveTextContent('!vendor/keep')
  })

  it('Save is disabled until the value changes', () => {
    render(
      <ProjectSmellExclusionsSection
        project={makeProject({
          settings: { smell_exclusions: { paths: 'vendor' } },
        })}
        canManage
      />,
    )
    const save = screen.getByTestId('project-smell-exclusions-save')
    expect(save).toBeDisabled()
    fireEvent.change(screen.getByLabelText(/excluded paths/i), {
      target: { value: 'vendor\ntests/reference' },
    })
    expect(save).toBeEnabled()
  })

  it('a whitespace-only edit does not enable Save', () => {
    render(
      <ProjectSmellExclusionsSection
        project={makeProject({
          settings: { smell_exclusions: { paths: 'vendor' } },
        })}
        canManage
      />,
    )
    fireEvent.change(screen.getByLabelText(/excluded paths/i), {
      target: { value: '  vendor  ' },
    })
    expect(screen.getByTestId('project-smell-exclusions-save')).toBeDisabled()
  })

  it('sends the whole smell_exclusions section (trimmed) on save', () => {
    render(<ProjectSmellExclusionsSection project={makeProject()} canManage />)
    fireEvent.change(screen.getByLabelText(/excluded paths/i), {
      target: { value: '  tests/reference\nvendor  ' },
    })
    fireEvent.click(screen.getByTestId('project-smell-exclusions-save'))
    expect(mockMutate).toHaveBeenCalledTimes(1)
    const [patch] = mockMutate.mock.calls[0]
    expect(patch).toEqual({
      smell_exclusions: { paths: 'tests/reference\nvendor' },
    })
  })

  it('clearing the field is savable — that is how an exclusion is removed', () => {
    render(
      <ProjectSmellExclusionsSection
        project={makeProject({
          settings: { smell_exclusions: { paths: 'vendor' } },
        })}
        canManage
      />,
    )
    fireEvent.change(screen.getByLabelText(/excluded paths/i), {
      target: { value: '' },
    })
    fireEvent.click(screen.getByTestId('project-smell-exclusions-save'))
    expect(mockMutate.mock.calls[0][0]).toEqual({ smell_exclusions: { paths: '' } })
  })

  it('disables the field + Save while the mutation is pending', () => {
    mutationState.isPending = true
    render(
      <ProjectSmellExclusionsSection
        project={makeProject({ settings: { smell_exclusions: { paths: 'vendor' } } })}
        canManage
      />,
    )
    expect(screen.getByLabelText(/excluded paths/i)).toBeDisabled()
    expect(screen.getByTestId('project-smell-exclusions-save')).toBeDisabled()
  })

  // A viewer benefits from knowing why a directory shows no findings; only
  // changing the list is owner-or-admin.
  it('shows the paths read-only to a viewer', () => {
    render(
      <ProjectSmellExclusionsSection
        project={makeProject({ settings: { smell_exclusions: { paths: 'vendor' } } })}
        canManage={false}
      />,
    )
    expect(screen.getByLabelText(/excluded paths/i)).toHaveValue('vendor')
    expect(screen.getByLabelText(/excluded paths/i)).toBeDisabled()
    expect(
      screen.queryByTestId('project-smell-exclusions-save'),
    ).not.toBeInTheDocument()
  })
})
