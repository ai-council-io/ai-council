import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import type { ListTasksResponse, Task } from '@/types/api'

// ---------------------------------------------------------------------------
// Hoisted mocks — vi.mock callbacks must run before module init, so any
// state they read has to be declared at module scope.
// ---------------------------------------------------------------------------

const mockUseTasksState: {
  data: ListTasksResponse | undefined
  isLoading: boolean
  isError: boolean
} = {
  data: undefined,
  isLoading: false,
  isError: false,
}

const mockNavigate = vi.fn()

vi.mock('react-router', async () => {
  const actual = await vi.importActual<typeof import('react-router')>('react-router')
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  }
})

vi.mock('../api/use-tasks', () => ({
  useTasks: () => mockUseTasksState,
}))

vi.mock('@/features/dashboard/api/use-projects', () => ({
  useProjects: () => ({
    data: {
      projects: [
        { id: 'p1', name: 'Alpha Project', languages: [], repository_url: null },
        { id: 'p2', name: 'Beta Service', languages: [], repository_url: null },
      ],
    },
  }),
}))


import WorkspaceHubPage from './WorkspaceHubPage'


function withRouter(node: React.ReactNode) {
  return <MemoryRouter initialEntries={['/workspace']}>{node}</MemoryRouter>
}


const now = () => Math.floor(Date.now() / 1000)


function makeTask(overrides: Partial<Task> = {}): Task {
  return {
    id: 'task-1',
    user_id: 'u1',
    project_id: 'p1',
    vm_id: 'vm1',
    branch: 'feat/foo',
    base_commit: '',
    stand_path: '',
    status: 'created',
    backend_config: { provider: 'claude-code' },
    created_at: now() - 60,
    updated_at: now() - 5,
    name: null,
    error_message: null,
    mr_provider_id: '',
    mr_state: '',
    mr_web_url: '',
    mr_target_branch: '',
    mr_last_polled_at: 0,
    ...overrides,
  }
}


beforeEach(() => {
  mockUseTasksState.data = undefined
  mockUseTasksState.isLoading = false
  mockUseTasksState.isError = false
  mockNavigate.mockClear()
})


describe('WorkspaceHubPage — shell', () => {
  it('opens with a page header like every other page', () => {
    mockUseTasksState.data = { tasks: [] }
    render(withRouter(<WorkspaceHubPage />))
    expect(screen.getByRole('heading', { level: 1, name: 'Workspace' })).toBeInTheDocument()
    // The console vocabulary is gone.
    expect(screen.queryByText(/task manifest/i)).toBeNull()
    expect(screen.queryByText(/developer · console/i)).toBeNull()
    expect(screen.queryByText(/ledger/i)).toBeNull()
  })

  it('offers "New task" in the header, which is the way to start one on a phone', () => {
    // The sidebar that also carries the action is hidden below the lg
    // breakpoint, so the page itself must hold it.
    mockUseTasksState.data = { tasks: [makeTask()] }
    render(withRouter(<WorkspaceHubPage />))
    const link = screen.getByRole('link', { name: /new task/i })
    expect(link.getAttribute('href')).toBe('/workspace/new-task')
  })

  it('shows a loading state while tasks load', () => {
    mockUseTasksState.isLoading = true
    render(withRouter(<WorkspaceHubPage />))
    expect(screen.getByText(/loading tasks/i)).toBeInTheDocument()
  })

  it('says what failed when the task list cannot be read', () => {
    mockUseTasksState.isError = true
    render(withRouter(<WorkspaceHubPage />))
    expect(screen.getByText(/could not load tasks/i)).toBeInTheDocument()
  })

  it('no longer advertises features that shipped long ago', () => {
    mockUseTasksState.data = { tasks: [makeTask()] }
    render(withRouter(<WorkspaceHubPage />))
    expect(screen.queryByText(/coming in/i)).toBeNull()
  })
})


describe('WorkspaceHubPage — empty state', () => {
  beforeEach(() => {
    mockUseTasksState.data = { tasks: [] }
  })

  it('says there are no tasks and offers the way out', () => {
    render(withRouter(<WorkspaceHubPage />))
    expect(screen.getByText(/no tasks yet/i)).toBeInTheDocument()
    const links = screen.getAllByRole('link', { name: /new task/i })
    expect(links.length).toBeGreaterThan(0)
    for (const link of links) expect(link.getAttribute('href')).toBe('/workspace/new-task')
  })
})


describe('WorkspaceHubPage — task list', () => {
  it('splits tasks still in work from closed ones', () => {
    mockUseTasksState.data = {
      tasks: [
        makeTask({ id: 't-active', project_id: 'p1', branch: 'feat/a', status: 'analyzing' }),
        makeTask({ id: 't-submitted', project_id: 'p2', branch: 'fix/b', status: 'submitted' }),
        makeTask({ id: 't-completed', project_id: 'p1', branch: 'feat/c', status: 'completed' }),
        makeTask({ id: 't-archived', project_id: 'p2', branch: 'chore/d', status: 'archived' }),
        makeTask({ id: 't-abandoned', project_id: 'p1', branch: 'feat/e', status: 'abandoned' }),
      ],
    }
    render(withRouter(<WorkspaceHubPage />))
    const active = screen.getByRole('region', { name: /^active/i })
    const closed = screen.getByRole('region', { name: /^closed/i })
    expect(within(active).getAllByRole('link')).toHaveLength(2)
    expect(within(closed).getAllByRole('link')).toHaveLength(3)
    expect(within(active).getByTestId('section-count')).toHaveTextContent('2')
    expect(within(closed).getByTestId('section-count')).toHaveTextContent('3')
  })

  it('resolves project_id to human project name', () => {
    mockUseTasksState.data = {
      tasks: [makeTask({ project_id: 'p2', branch: 'fix/nullptr' })],
    }
    render(withRouter(<WorkspaceHubPage />))
    expect(screen.getByText(/Beta Service/)).toBeInTheDocument()
    expect(screen.getAllByText(/fix\/nullptr/).length).toBeGreaterThan(0)
  })

  it('shows the task status on each row in the shared badge', () => {
    mockUseTasksState.data = {
      tasks: [makeTask({ status: 'submitted', branch: 'feat/status' })],
    }
    render(withRouter(<WorkspaceHubPage />))
    expect(screen.getByTestId('task-status')).toHaveTextContent('Submitted')
  })

  it('names a task by its name when it has one, with project and branch beneath', () => {
    mockUseTasksState.data = {
      tasks: [makeTask({ name: 'Fix login redirect', project_id: 'p1', branch: 'fix/login' })],
    }
    render(withRouter(<WorkspaceHubPage />))
    const row = screen.getByRole('link', { name: /fix login redirect/i })
    expect(row).toHaveTextContent('Alpha Project')
    expect(row).toHaveTextContent('fix/login')
  })

  it('each row links to the task detail page', () => {
    mockUseTasksState.data = {
      tasks: [makeTask({ id: 'tid-42', branch: 'feat/link' })],
    }
    render(withRouter(<WorkspaceHubPage />))
    const row = screen.getByRole('link', { name: /feat\/link/i })
    expect(row.getAttribute('href')).toBe('/workspace/tasks/tid-42')
  })

  it('lets a long name give way instead of pushing the row past the page', () => {
    // jsdom applies no CSS: this pins the classes, ui/e2e measures the geometry.
    mockUseTasksState.data = {
      tasks: [makeTask({ name: 'x'.repeat(200), branch: 'feat/' + 'y'.repeat(200) })],
    }
    render(withRouter(<WorkspaceHubPage />))
    const text = screen.getByTestId('task-row-text')
    expect(text.className).toMatch(/\bmin-w-0\b/)
    for (const line of text.children) expect(line.className).toMatch(/\btruncate\b/)
  })

  it('never prints an unresolved project id as if it were a name', () => {
    mockUseTasksState.data = {
      tasks: [makeTask({ project_id: 'p-unknown', branch: 'feat/orphan' })],
    }
    render(withRouter(<WorkspaceHubPage />))
    // `/projects` is scoped to the active company, so an id that does not
    // resolve means the task's project is not in this company. Printing the
    // raw UUID here is what let a cross-company task read as an ordinary row
    // with an odd name, which is how the tenancy leak stayed invisible.
    expect(screen.queryByText(/p-unknown/)).not.toBeInTheDocument()
    expect(screen.getByText(/outside this company/i)).toBeInTheDocument()
  })

  it('omits the closed section when all tasks are in work', () => {
    mockUseTasksState.data = {
      tasks: [
        makeTask({ id: 't-1', status: 'analyzing' }),
        makeTask({ id: 't-2', status: 'active' }),
      ],
    }
    render(withRouter(<WorkspaceHubPage />))
    expect(screen.getByRole('region', { name: /^active/i })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: /^closed/i })).toBeNull()
  })

  it('omits the active section when all tasks are closed', () => {
    mockUseTasksState.data = {
      tasks: [
        makeTask({ id: 't-1', status: 'archived' }),
        makeTask({ id: 't-2', status: 'abandoned' }),
      ],
    }
    render(withRouter(<WorkspaceHubPage />))
    expect(screen.queryByRole('region', { name: /^active/i })).toBeNull()
    expect(screen.getByRole('region', { name: /^closed/i })).toBeInTheDocument()
  })
})
