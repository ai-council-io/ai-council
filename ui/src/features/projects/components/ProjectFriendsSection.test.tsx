import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import type { ReactNode } from 'react'

import type { FriendlyProject, Project } from '@/types/api'

const addMutate = vi.fn()
const removeMutate = vi.fn()

let friendsQuery = {
  data: { friends: [] as FriendlyProject[] },
  isLoading: false,
  isError: false,
}

vi.mock('../api/use-friendly-projects', () => ({
  useFriendlyProjects: () => friendsQuery,
  useAddFriendlyProject: () => ({ mutate: addMutate, isPending: false }),
  useRemoveFriendlyProject: () => ({ mutate: removeMutate, isPending: false }),
}))

let projectsQuery = {
  data: { projects: [] as Project[], total: 0 },
  isLoading: false,
  isError: false,
}

vi.mock('@/features/dashboard/api/use-projects', () => ({
  useProjects: () => projectsQuery,
}))

vi.mock('react-router', () => ({
  Link: ({ to, children }: { to: string; children: ReactNode }) => (
    <a href={to}>{children}</a>
  ),
}))

const toastError = vi.fn()
vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: (m: string) => toastError(m) },
}))

import { ProjectFriendsSection } from './ProjectFriendsSection'

function project(id: string, name: string, extra: Partial<Project> = {}): Project {
  return {
    id,
    name,
    repository_url: null,
    languages: [],
    description: null,
    ...extra,
  }
}

beforeEach(() => {
  addMutate.mockReset()
  removeMutate.mockReset()
  toastError.mockReset()
  friendsQuery = { data: { friends: [] }, isLoading: false, isError: false }
  projectsQuery = { data: { projects: [], total: 0 }, isLoading: false, isError: false }
})

function renderSection(canManage = true) {
  return render(<ProjectFriendsSection projectId="p-1" canManage={canManage} />)
}

describe('ProjectFriendsSection', () => {
  it('explains the feature in the empty state instead of saying "no friends"', () => {
    renderSection()
    expect(screen.getByText(/none yet/i)).toBeInTheDocument()
    expect(
      screen.getByText(/AI Chat can read its code and knowledge base/i),
    ).toBeInTheDocument()
    // The asymmetry of *writes* is the part users get wrong — say it.
    expect(screen.getByText(/written back\s+here/i)).toBeInTheDocument()
  })

  it('lists friends as links to their project pages', () => {
    friendsQuery = {
      data: { friends: [{ id: 'p-2', name: 'web' }, { id: 'p-3', name: 'infra' }] },
      isLoading: false,
      isError: false,
    }
    renderSection()
    expect(screen.getAllByTestId('friend-row')).toHaveLength(2)
    expect(screen.getByText('2 projects')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'web' })).toHaveAttribute(
      'href',
      '/projects/p-2',
    )
  })

  describe('friend row identity', () => {
    // A friend is served as a bare {id, name}. The row borrows the rest from the
    // already-cached project list so it reads like the Repositories row above it
    // instead of stranding a lone name next to a far-away delete button.
    it('borrows repository summary, languages and description from the project list', () => {
      friendsQuery = {
        data: { friends: [{ id: 'p-2', name: 'web' }] },
        isLoading: false,
        isError: false,
      }
      projectsQuery = {
        data: {
          projects: [
            project('p-2', 'web', {
              description: 'Customer-facing storefront',
              languages: ['typescript', 'css'],
              repositories: [
                { id: 'r1', project_id: 'p-2', name: 'web', description: '',
                  provider: 'gitlab', canonical_url: 'https://gl/web.git' },
              ],
            }),
          ],
          total: 1,
        },
        isLoading: false,
        isError: false,
      }
      renderSection()

      const row = screen.getByTestId('friend-row')
      expect(row).toHaveTextContent('1 repository · gitlab')
      expect(row).toHaveTextContent('typescript · css')
      expect(row).toHaveTextContent('Customer-facing storefront')
    })

    it('says a code-less friend is knowledge-only rather than showing nothing', () => {
      friendsQuery = {
        data: { friends: [{ id: 'p-2', name: 'notes' }] },
        isLoading: false,
        isError: false,
      }
      projectsQuery = {
        data: { projects: [project('p-2', 'notes', { repositories: [] })], total: 1 },
        isLoading: false,
        isError: false,
      }
      renderSection()
      expect(screen.getByTestId('friend-row')).toHaveTextContent(
        'No code — knowledge & chat only',
      )
    })

    it('renders the name alone when the project list has not resolved the friend', () => {
      // The friend list and the project list are separate queries; the row must not
      // wait on, or blank out over, the slower one.
      friendsQuery = {
        data: { friends: [{ id: 'p-2', name: 'web' }] },
        isLoading: false,
        isError: false,
      }
      projectsQuery = { data: { projects: [], total: 0 }, isLoading: true, isError: false }
      renderSection()

      const row = screen.getByTestId('friend-row')
      expect(row).toHaveTextContent('web')
      expect(row).not.toHaveTextContent('repository')
      expect(screen.getByRole('link', { name: 'web' })).toBeInTheDocument()
    })
  })

  it('removes a friend after the confirm dialog', () => {
    friendsQuery = {
      data: { friends: [{ id: 'p-2', name: 'web' }] },
      isLoading: false,
      isError: false,
    }
    renderSection()
    fireEvent.click(screen.getByLabelText('Remove web'))
    fireEvent.click(screen.getByRole('button', { name: 'Remove' }))
    expect(removeMutate).toHaveBeenCalledWith('p-2', expect.anything())
  })

  it('offers only projects that are neither this one nor already friends', () => {
    friendsQuery = {
      data: { friends: [{ id: 'p-2', name: 'web' }] },
      isLoading: false,
      isError: false,
    }
    projectsQuery = {
      data: {
        projects: [project('p-1', 'backend'), project('p-2', 'web'), project('p-3', 'infra')],
        total: 3,
      },
      isLoading: false,
      isError: false,
    }
    renderSection()
    fireEvent.click(screen.getByRole('button', { name: /add friendly project/i }))

    const options = screen.getAllByRole('button', { name: /infra|web|backend/ })
    // Only p-3 ("infra") is offered: p-1 is this project, p-2 is already a friend.
    expect(options.map((o) => o.textContent)).toEqual(['infra'])
  })

  it('adds the selected project and filters the picker by name', () => {
    projectsQuery = {
      data: { projects: [project('p-3', 'infra'), project('p-4', 'docs')], total: 2 },
      isLoading: false,
      isError: false,
    }
    renderSection()
    fireEvent.click(screen.getByRole('button', { name: /add friendly project/i }))

    fireEvent.change(screen.getByPlaceholderText('Search projects…'), {
      target: { value: 'inf' },
    })
    expect(screen.queryByText('docs')).not.toBeInTheDocument()

    fireEvent.click(screen.getByText('infra'))
    fireEvent.click(screen.getByRole('button', { name: 'Add infra' }))
    expect(addMutate).toHaveBeenCalledWith('p-3', expect.anything())
  })

  it('tells the user both projects must be owned when the add is forbidden', () => {
    projectsQuery = {
      data: { projects: [project('p-3', 'infra')], total: 1 },
      isLoading: false,
      isError: false,
    }
    addMutate.mockImplementation(
      (_id: string, opts: { onError: (e: unknown) => void }) =>
        opts.onError({ response: { status: 403, data: { detail: 'Only the project owner or an admin may manage friendly projects' } } }),
    )
    renderSection()
    fireEvent.click(screen.getByRole('button', { name: /add friendly project/i }))
    fireEvent.click(screen.getByText('infra'))
    fireEvent.click(screen.getByRole('button', { name: 'Add infra' }))

    expect(screen.getByRole('alert')).toHaveTextContent(
      /own both projects \(or be an admin\)/i,
    )
  })

  it('surfaces the server reason for a rejected link verbatim', () => {
    projectsQuery = {
      data: { projects: [project('p-3', 'infra')], total: 1 },
      isLoading: false,
      isError: false,
    }
    addMutate.mockImplementation(
      (_id: string, opts: { onError: (e: unknown) => void }) =>
        opts.onError({
          response: {
            status: 400,
            data: { detail: 'friendly projects must belong to the same company' },
          },
        }),
    )
    renderSection()
    fireEvent.click(screen.getByRole('button', { name: /add friendly project/i }))
    fireEvent.click(screen.getByText('infra'))
    fireEvent.click(screen.getByRole('button', { name: 'Add infra' }))

    expect(screen.getByRole('alert')).toHaveTextContent(
      'friendly projects must belong to the same company',
    )
  })

  it('never shows a stringified object when the server sends a structured detail', () => {
    // FastAPI answers a validation error with `detail` as a LIST of error objects.
    // `String(detail)` on that yields "[object Object]" — show the fallback instead.
    projectsQuery = {
      data: { projects: [project('p-3', 'infra')], total: 1 },
      isLoading: false,
      isError: false,
    }
    addMutate.mockImplementation(
      (_id: string, opts: { onError: (e: unknown) => void }) =>
        opts.onError({
          message: 'Request failed with status code 422',
          response: {
            status: 422,
            data: { detail: [{ type: 'uuid_parsing', loc: ['body', 'friend_project_id'] }] },
          },
        }),
    )
    renderSection()
    fireEvent.click(screen.getByRole('button', { name: /add friendly project/i }))
    fireEvent.click(screen.getByText('infra'))
    fireEvent.click(screen.getByRole('button', { name: 'Add infra' }))

    const alert = screen.getByRole('alert')
    expect(alert).not.toHaveTextContent('object Object')
    expect(alert).toHaveTextContent('Request failed with status code 422')
  })

  it('reports a failed friend list instead of rendering an empty one', () => {
    friendsQuery = { data: { friends: [] }, isLoading: false, isError: true }
    renderSection()
    expect(screen.getByText(/could not load friendly projects/i)).toBeInTheDocument()
    expect(screen.queryByText(/AI Chat can read/i)).not.toBeInTheDocument()
  })

  // The list is filtered per caller server-side, so a viewer may legitimately
  // read it; linking projects needs ownership of BOTH sides.
  it('keeps the list readable but drops every control for a viewer', () => {
    friendsQuery = {
      data: { friends: [{ id: 'p-2', name: 'web' }] },
      isLoading: false,
      isError: false,
    }
    renderSection(false)
    expect(screen.getByRole('link', { name: 'web' })).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /add friendly project/i }),
    ).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Remove web')).not.toBeInTheDocument()
  })
})
