import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import type { ListTasksResponse, Task } from '@/types/api'
import { useWorkspaceStore } from '@/stores/workspace-store'


const mockTasksState: { data: ListTasksResponse | undefined } = {
  data: undefined,
}
const mockProjectsState: {
  data: { projects: { id: string; name: string }[] } | undefined
} = { data: undefined }

const mockNavigate = vi.fn()

vi.mock('react-router', async () => {
  const actual = await vi.importActual<typeof import('react-router')>('react-router')
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  }
})

vi.mock('../api/use-tasks', () => ({
  useTasks: () => mockTasksState,
}))

vi.mock('@/features/dashboard/api/use-projects', () => ({
  useProjects: () => mockProjectsState,
}))


import { QuickOpenPalette } from './QuickOpenPalette'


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
    status: 'analyzing',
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
  useWorkspaceStore.getState().resetTabs()
  mockTasksState.data = { tasks: [] }
  mockProjectsState.data = { projects: [] }
  mockNavigate.mockClear()
})


afterEach(() => {
  useWorkspaceStore.getState().resetTabs()
})


describe('QuickOpenPalette — closed state', () => {
  it('renders nothing when closed', () => {
    const { container } = render(
      withRouter(<QuickOpenPalette open={false} onOpenChange={() => {}} />),
    )
    expect(container.textContent ?? '').not.toContain('Jump to an open tab')
  })
})


describe('QuickOpenPalette — open with no tabs', () => {
  it('renders an empty state pointing at Cmd+K', () => {
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    expect(screen.getByText(/no open tabs/i)).toBeInTheDocument()
    // Rescue hint to the full command surface.
    expect(screen.getByText(/⌘k/i)).toBeInTheDocument()
  })

  it('names its own shortcut instead of a console breadcrumb', () => {
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    expect(screen.queryByText(/cmdp/i)).not.toBeInTheDocument()
    expect(screen.getByText('⌘P')).toBeInTheDocument()
  })

  it('keyboard hint footer uses "jump" vocabulary', () => {
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    // "↵ jump" and not "↵ open" — differentiates from CommandPalette.
    expect(screen.getByText(/↵ jump/i)).toBeInTheDocument()
    expect(screen.getByText(/esc close/i)).toBeInTheDocument()
  })
})


describe('QuickOpenPalette — populated list', () => {
  beforeEach(() => {
    mockProjectsState.data = {
      projects: [
        { id: 'p1', name: 'Alpha' },
        { id: 'p2', name: 'Beta' },
      ],
    }
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-a', project_id: 'p1', branch: 'feat/a' }),
        makeTask({ id: 'tid-b', project_id: 'p2', branch: 'fix/b' }),
        makeTask({ id: 'tid-c', project_id: 'p1', branch: 'chore/c' }),
      ],
    }
  })

  it('lists only the tabs in workspace-store.openTaskIds', () => {
    useWorkspaceStore.getState().openTaskTab('tid-a')
    useWorkspaceStore.getState().openTaskTab('tid-c')
    // tid-b is NOT opened as a tab → must not appear.
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    expect(screen.getByText('feat/a')).toBeInTheDocument()
    expect(screen.getByText('chore/c')).toBeInTheDocument()
    expect(screen.queryByText('fix/b')).not.toBeInTheDocument()
  })

  it('renders in the order of openTaskIds (not task list order)', () => {
    useWorkspaceStore.getState().openTaskTab('tid-c') // opened first → slot 0
    useWorkspaceStore.getState().openTaskTab('tid-a') // slot 1
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    // Radix Dialog renders into a portal on document.body, so the test's
    // `container` (the render root) doesn't contain the list. Query off
    // the global document instead.
    const rows = Array.from(document.body.querySelectorAll('[data-branch]')).map(
      (el) => el.getAttribute('data-branch'),
    )
    expect(rows).toEqual(['chore/c', 'feat/a'])
  })

  it('filters by branch substring, case-insensitive', () => {
    useWorkspaceStore.getState().openTaskTab('tid-a')
    useWorkspaceStore.getState().openTaskTab('tid-c')
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    fireEvent.change(screen.getByPlaceholderText(/jump/i), { target: { value: 'CHORE' } })
    expect(screen.getByText('chore/c')).toBeInTheDocument()
    expect(screen.queryByText('feat/a')).not.toBeInTheDocument()
  })

  it('filters by project name substring', () => {
    useWorkspaceStore.getState().openTaskTab('tid-a')
    useWorkspaceStore.getState().openTaskTab('tid-c')
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    fireEvent.change(screen.getByPlaceholderText(/jump/i), { target: { value: 'alpha' } })
    expect(screen.getByText('feat/a')).toBeInTheDocument()
    expect(screen.getByText('chore/c')).toBeInTheDocument()
  })

  it('Enter navigates to selected task and closes', () => {
    useWorkspaceStore.getState().openTaskTab('tid-a')
    useWorkspaceStore.getState().openTaskTab('tid-c')
    const onOpenChange = vi.fn()
    render(withRouter(<QuickOpenPalette open onOpenChange={onOpenChange} />))
    const input = screen.getByPlaceholderText(/jump/i)
    fireEvent.change(input, { target: { value: 'chore' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/workspace/tasks/tid-c')
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('Arrow-down moves selection to the next row', () => {
    useWorkspaceStore.getState().openTaskTab('tid-a')
    useWorkspaceStore.getState().openTaskTab('tid-c')
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/jump/i)
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/workspace/tasks/tid-c')
  })

  it('Arrow-up wraps to last when at top', () => {
    useWorkspaceStore.getState().openTaskTab('tid-a')
    useWorkspaceStore.getState().openTaskTab('tid-c')
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/jump/i)
    fireEvent.keyDown(input, { key: 'ArrowUp' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/workspace/tasks/tid-c')
  })

  it('click activates row', () => {
    useWorkspaceStore.getState().openTaskTab('tid-a')
    const onOpenChange = vi.fn()
    render(withRouter(<QuickOpenPalette open onOpenChange={onOpenChange} />))
    fireEvent.click(screen.getByText('feat/a'))
    expect(mockNavigate).toHaveBeenCalledWith('/workspace/tasks/tid-a')
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('falls back to short id when the task is not in the loaded list yet', () => {
    // Tab id exists in the store but backend list hasn't fetched the task.
    useWorkspaceStore.getState().openTaskTab('tid-not-loaded-id')
    // Switch to an empty tasks list so the lookup misses.
    mockTasksState.data = { tasks: [] }
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    // Short-id fallback surfaces in two places (the left-gutter chip + the
    // branch column), so use getAllByText to avoid the multi-match trap.
    expect(screen.getAllByText(/tid-not/).length).toBeGreaterThanOrEqual(1)
  })

  it('empty filter results shows em-dash "no matches"', () => {
    useWorkspaceStore.getState().openTaskTab('tid-a')
    render(withRouter(<QuickOpenPalette open onOpenChange={() => {}} />))
    fireEvent.change(screen.getByPlaceholderText(/jump/i), { target: { value: 'zzz-nomatch' } })
    expect(screen.getByText(/no matches/i)).toBeInTheDocument()
  })
})
