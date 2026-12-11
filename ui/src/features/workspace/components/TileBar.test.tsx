import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import type { ListTasksResponse, Task } from '@/types/api'
import { useWorkspaceStore } from '@/stores/workspace-store'


// ---------------------------------------------------------------------------
// Mocks. useTasks + useProjects are stubbed for tight unit control; the
// workspace-store is the real store (it's in-memory only).
// ---------------------------------------------------------------------------

const mockTasksState: {
  data: ListTasksResponse | undefined
  isSuccess: boolean
} = {
  data: undefined,
  isSuccess: false,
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


import { TileBar } from './TileBar'
import { reorderOnDragEnd } from '../lib/tile-reorder'


function withRouter(node: React.ReactNode, pathname = '/workspace') {
  return <MemoryRouter initialEntries={[pathname]}>{node}</MemoryRouter>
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
  mockNavigate.mockClear()
  mockTasksState.data = { tasks: [] }
  // Default to "loaded" so the auto-prune effect runs deterministically
  // in tests; flip to false in the dedicated "still loading" cases.
  mockTasksState.isSuccess = true
  mockProjectsState.data = { projects: [] }
})


afterEach(() => {
  useWorkspaceStore.getState().resetTabs()
})


describe('TileBar — empty state', () => {
  it('renders nothing when zero tabs are open', () => {
    const { container } = render(withRouter(<TileBar />))
    expect(container.firstChild).toBeNull()
  })
})


describe('TileBar — populated rendering', () => {
  it('renders one tile per open task id in store order', () => {
    mockProjectsState.data = {
      projects: [
        { id: 'p1', name: 'Alpha Project' },
        { id: 'p2', name: 'Beta Service' },
      ],
    }
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-1', project_id: 'p1', branch: 'feat/a' }),
        makeTask({ id: 'tid-2', project_id: 'p2', branch: 'fix/b' }),
      ],
    }
    useWorkspaceStore.getState().openTaskTab('tid-1')
    useWorkspaceStore.getState().openTaskTab('tid-2')
    render(withRouter(<TileBar />))
    expect(screen.getByText('feat/a')).toBeInTheDocument()
    expect(screen.getByText('fix/b')).toBeInTheDocument()
  })

  it('falls back to short id when the task is not in the loaded list yet', () => {
    // Tab opened for a task that hasn't been fetched — render the short id
    // instead of hiding the tab. Keeps the bar stable while data loads.
    // ``isSuccess: false`` represents the still-loading state — the
    // auto-prune guard refuses to act on incomplete data, so the tile
    // stays mounted with its fallback label.
    mockTasksState.isSuccess = false
    useWorkspaceStore.getState().openTaskTab('tid-unknown-long-id-42')
    render(withRouter(<TileBar />))
    // The first 8 chars of the id as fallback label.
    expect(screen.getByText(/tid-unkn/)).toBeInTheDocument()
  })

  it('never prints a project id where the project name belongs', () => {
    // `/projects` is scoped to the active company; an id that does not
    // resolve is a project outside it, and its raw id read as an odd name.
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha Project' }] }
    mockTasksState.data = {
      tasks: [makeTask({ id: 'tid-1', project_id: 'p-unknown-project', branch: 'feat/a' })],
    }
    useWorkspaceStore.getState().openTaskTab('tid-1')
    render(withRouter(<TileBar />))
    expect(screen.queryByText(/p-unkn/)).toBeNull()
    expect(screen.getByText(/outside this company/i)).toBeInTheDocument()
  })

  it('shows the open-task tabs from the md breakpoint up', () => {
    // A phone has no room for a second row of tabs; the task page's own
    // "Tasks" link is the way back there. jsdom applies no CSS — this pins
    // the class, ui/e2e/mobile.spec.ts measures the page.
    mockTasksState.data = { tasks: [makeTask({ id: 'tid-1', branch: 'feat/a' })] }
    useWorkspaceStore.getState().openTaskTab('tid-1')
    render(withRouter(<TileBar />))
    const bar = screen.getByTestId('workspace-tile-bar')
    expect(bar.className).toMatch(/\bhidden\b/)
    expect(bar.className).toMatch(/\bmd:block\b/)
  })

  it('each tile is a link to /workspace/tasks/<id>', () => {
    mockTasksState.data = {
      tasks: [makeTask({ id: 'tid-xyz', branch: 'feat/link' })],
    }
    useWorkspaceStore.getState().openTaskTab('tid-xyz')
    render(withRouter(<TileBar />))
    const link = screen.getByRole('link', { name: /feat\/link/i })
    expect(link.getAttribute('href')).toBe('/workspace/tasks/tid-xyz')
  })

  it('marks the current route tab as active via data-active', () => {
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-a', branch: 'feat/a' }),
        makeTask({ id: 'tid-b', branch: 'feat/b' }),
      ],
    }
    useWorkspaceStore.getState().openTaskTab('tid-a')
    useWorkspaceStore.getState().openTaskTab('tid-b')
    render(withRouter(<TileBar />, '/workspace/tasks/tid-b'))
    expect(screen.getByTestId('tile-tid-a').getAttribute('data-active')).toBe('false')
    expect(screen.getByTestId('tile-tid-b').getAttribute('data-active')).toBe('true')
  })
})


describe('TileBar — background-processing pulse', () => {
  it('shows pulse dot for active-family statuses (analyzing/active/submitted)', () => {
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-a', branch: 'b/a', status: 'analyzing' }),
        makeTask({ id: 'tid-b', branch: 'b/b', status: 'active' }),
        makeTask({ id: 'tid-c', branch: 'b/c', status: 'submitted' }),
      ],
    }
    for (const id of ['tid-a', 'tid-b', 'tid-c']) {
      useWorkspaceStore.getState().openTaskTab(id)
    }
    render(withRouter(<TileBar />))
    for (const id of ['tid-a', 'tid-b', 'tid-c']) {
      expect(
        screen.getByTestId(`tile-${id}`).querySelector('[data-processing="true"]'),
      ).not.toBeNull()
    }
  })

  it('hides pulse dot for `completed` (the only non-pruned non-active status)', () => {
    // `archived` / `abandoned` / `deleted` tiles are auto-pruned and
    // therefore can't be observed for the pulse-dot property — see the
    // "auto-prune of stale tiles" block. `completed` is the one
    // non-active status that survives pruning (post-MR-merge waiting
    // room), so it's the one to assert pulse-dot-hidden against here.
    mockTasksState.data = {
      tasks: [makeTask({ id: 'tid-done', branch: 'b/done', status: 'completed' })],
    }
    useWorkspaceStore.getState().openTaskTab('tid-done')
    render(withRouter(<TileBar />))
    expect(
      screen.getByTestId('tile-tid-done').querySelector('[data-processing="true"]'),
    ).toBeNull()
  })
})


describe('TileBar — close button', () => {
  it('removes the id from the store', () => {
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-a', branch: 'b/a' }),
        makeTask({ id: 'tid-b', branch: 'b/b' }),
      ],
    }
    useWorkspaceStore.getState().openTaskTab('tid-a')
    useWorkspaceStore.getState().openTaskTab('tid-b')
    render(withRouter(<TileBar />))
    fireEvent.click(screen.getByTestId('tile-close-tid-a'))
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['tid-b'])
  })

  it('navigates to /workspace when closing the currently-active tab', () => {
    mockTasksState.data = {
      tasks: [makeTask({ id: 'tid-a', branch: 'b/a' })],
    }
    useWorkspaceStore.getState().openTaskTab('tid-a')
    render(withRouter(<TileBar />, '/workspace/tasks/tid-a'))
    fireEvent.click(screen.getByTestId('tile-close-tid-a'))
    expect(mockNavigate).toHaveBeenCalledWith('/workspace', { replace: true })
  })

  it('does not navigate when closing a non-active tab', () => {
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-a', branch: 'b/a' }),
        makeTask({ id: 'tid-b', branch: 'b/b' }),
      ],
    }
    useWorkspaceStore.getState().openTaskTab('tid-a')
    useWorkspaceStore.getState().openTaskTab('tid-b')
    render(withRouter(<TileBar />, '/workspace/tasks/tid-b'))
    fireEvent.click(screen.getByTestId('tile-close-tid-a'))
    expect(mockNavigate).not.toHaveBeenCalled()
  })
})


describe('TileBar — auto-prune of stale tiles', () => {
  // Why: the bar accumulated dead entries — tiles for hard-deleted
  // tasks ("188ef9c2 / e3497ed6 / 30f04d16" id-slice ghosts) and tiles
  // for tasks that had transitioned to abandoned/archived. The user
  // saw "abandon doesn't clean up the tile" and built up clutter.

  it('prunes a tile whose task no longer exists in the loaded list', () => {
    // Task id was persisted from a previous session; the row has
    // since been hard-deleted (DB cleanup, multipass wipe, etc.).
    useWorkspaceStore.getState().openTaskTab('ghost-id')
    mockTasksState.data = { tasks: [] }
    mockTasksState.isSuccess = true
    render(withRouter(<TileBar />))
    expect(useWorkspaceStore.getState().openTaskIds).not.toContain('ghost-id')
  })

  it('prunes tiles for terminal-status tasks', () => {
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-ab', branch: 'b/ab', status: 'abandoned' }),
        makeTask({ id: 'tid-arc', branch: 'b/arc', status: 'archived' }),
        makeTask({ id: 'tid-del', branch: 'b/del', status: 'deleted' }),
      ],
    }
    for (const id of ['tid-ab', 'tid-arc', 'tid-del']) {
      useWorkspaceStore.getState().openTaskTab(id)
    }
    render(withRouter(<TileBar />))
    expect(useWorkspaceStore.getState().openTaskIds).toEqual([])
  })

  it('keeps tiles for active-family AND `completed` tasks', () => {
    // `completed` is the post-merge / pre-archive state — the user
    // may still be reviewing the merged change. Pruning it would
    // yank context away.
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-active', branch: 'b/a', status: 'active' }),
        makeTask({ id: 'tid-comp', branch: 'b/c', status: 'completed' }),
      ],
    }
    useWorkspaceStore.getState().openTaskTab('tid-active')
    useWorkspaceStore.getState().openTaskTab('tid-comp')
    render(withRouter(<TileBar />))
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['tid-active', 'tid-comp'])
  })

  it('never prunes the currently-active tile', () => {
    // The user is reading the abandoned-state diff; pruning the open
    // page would 404 them. Tile cleans itself up the moment they
    // navigate elsewhere (covered implicitly by the other tests in
    // this block — at that point this id is no longer active).
    mockTasksState.data = {
      tasks: [makeTask({ id: 'tid-ab', branch: 'b/ab', status: 'abandoned' })],
    }
    useWorkspaceStore.getState().openTaskTab('tid-ab')
    render(withRouter(<TileBar />, '/workspace/tasks/tid-ab'))
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['tid-ab'])
  })

  it('does not prune while the list query is still loading', () => {
    // Auto-prune must wait for ``isSuccess`` — otherwise it would
    // wipe every tile on a fresh page load, before the list ever
    // arrived to confirm anything.
    mockTasksState.isSuccess = false
    mockTasksState.data = undefined
    useWorkspaceStore.getState().openTaskTab('tid-x')
    useWorkspaceStore.getState().openTaskTab('tid-y')
    render(withRouter(<TileBar />))
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['tid-x', 'tid-y'])
  })
})


describe('reorderOnDragEnd helper', () => {
  // Pure helper — dnd-kit DragEndEvent integration is exercised in the
  // browser manually. We test only the id→index resolution logic and
  // store mutation here.
  beforeEach(() => {
    for (const id of ['a', 'b', 'c', 'd']) {
      useWorkspaceStore.getState().openTaskTab(id)
    }
  })

  it('moves an id based on active/over id pair', () => {
    reorderOnDragEnd('b', 'd')
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a', 'c', 'd', 'b'])
  })

  it('is a no-op when active === over', () => {
    reorderOnDragEnd('a', 'a')
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a', 'b', 'c', 'd'])
  })

  it('is a no-op when either id is missing from the store', () => {
    reorderOnDragEnd('a', 'zzz')
    expect(useWorkspaceStore.getState().openTaskIds).toEqual(['a', 'b', 'c', 'd'])
  })
})
