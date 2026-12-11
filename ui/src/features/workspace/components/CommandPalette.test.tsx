import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import type { ListTasksResponse, Task } from '@/types/api'
import { useWorkspaceStore } from '@/stores/workspace-store'


// ---------------------------------------------------------------------------
// Hoisted mocks — tasks / projects served by in-suite state.
// ---------------------------------------------------------------------------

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


import { CommandPalette } from './CommandPalette'
import { parsePrefix } from '../lib/palette-input'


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


// ---------------------------------------------------------------------------
// Pure helper: parsePrefix
// ---------------------------------------------------------------------------


describe('parsePrefix', () => {
  it('returns (tasks, rest) for t: prefix', () => {
    expect(parsePrefix('t:foo')).toEqual({ mode: 'tasks', query: 'foo' })
    expect(parsePrefix('t: bar')).toEqual({ mode: 'tasks', query: 'bar' })
    expect(parsePrefix('t:')).toEqual({ mode: 'tasks', query: '' })
  })

  it('returns (actions, rest) for > prefix', () => {
    expect(parsePrefix('>new')).toEqual({ mode: 'actions', query: 'new' })
    expect(parsePrefix('> close')).toEqual({ mode: 'actions', query: 'close' })
  })

  it('recognises f: / c: / k: prefixes as stubbed modes', () => {
    expect(parsePrefix('f:foo')).toEqual({ mode: 'files', query: 'foo' })
    expect(parsePrefix('c:foo')).toEqual({ mode: 'conventions', query: 'foo' })
    expect(parsePrefix('k:foo')).toEqual({ mode: 'knowledge', query: 'foo' })
  })

  it('returns (mixed, query) when no prefix is present', () => {
    expect(parsePrefix('foo')).toEqual({ mode: 'mixed', query: 'foo' })
    expect(parsePrefix('')).toEqual({ mode: 'mixed', query: '' })
  })

  it('is case-insensitive on the prefix letter', () => {
    expect(parsePrefix('T:foo')).toEqual({ mode: 'tasks', query: 'foo' })
  })
})


// ---------------------------------------------------------------------------
// Closed / open lifecycle
// ---------------------------------------------------------------------------


describe('CommandPalette — closed state', () => {
  it('renders nothing when open=false', () => {
    const { container } = render(
      withRouter(<CommandPalette open={false} onOpenChange={() => {}} />),
    )
    expect(container.textContent ?? '').not.toContain('command palette')
  })
})


describe('CommandPalette — open state', () => {
  it('renders input + keyboard hint footer', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    expect(screen.getByPlaceholderText(/type/i)).toBeInTheDocument()
    // Footer chips — test for the compound keyboard shortcut labels,
    // scoped away from Radix's own built-in "Close" button label.
    expect(screen.getByText(/↑↓ nav/i)).toBeInTheDocument()
    expect(screen.getByText(/↵ open/i)).toBeInTheDocument()
    expect(screen.getByText(/esc close/i)).toBeInTheDocument()
  })
})


// ---------------------------------------------------------------------------
// `t:` prefix — real data
// ---------------------------------------------------------------------------


describe('CommandPalette — t: tasks prefix', () => {
  beforeEach(() => {
    mockProjectsState.data = {
      projects: [
        { id: 'p1', name: 'Alpha' },
        { id: 'p2', name: 'Beta' },
      ],
    }
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-a', project_id: 'p1', branch: 'feat/alpha-login', status: 'analyzing' }),
        makeTask({ id: 'tid-b', project_id: 'p2', branch: 'fix/beta-nullptr', status: 'active' }),
        makeTask({ id: 'tid-c', project_id: 'p1', branch: 'chore/alpha-deps', status: 'completed' }),
      ],
    }
  })

  it('shows all tasks when prefix is just "t:"', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: 't:' } })
    expect(screen.getByText('feat/alpha-login')).toBeInTheDocument()
    expect(screen.getByText('fix/beta-nullptr')).toBeInTheDocument()
    expect(screen.getByText('chore/alpha-deps')).toBeInTheDocument()
  })

  it('filters by branch substring, case-insensitive', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: 't:NULLPTR' } })
    expect(screen.getByText('fix/beta-nullptr')).toBeInTheDocument()
    expect(screen.queryByText('feat/alpha-login')).not.toBeInTheDocument()
  })

  it('filters by project name substring', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: 't:beta' } })
    expect(screen.getByText('fix/beta-nullptr')).toBeInTheDocument()
    expect(screen.queryByText('feat/alpha-login')).not.toBeInTheDocument()
  })

  it('Enter on selected row navigates to that task', () => {
    const onOpenChange = vi.fn()
    render(withRouter(<CommandPalette open onOpenChange={onOpenChange} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: 't:alpha-login' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/workspace/tasks/tid-a')
    // And closes the palette on successful activation.
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })
})


// ---------------------------------------------------------------------------
// `>` prefix — actions
// ---------------------------------------------------------------------------


describe('CommandPalette — > actions prefix', () => {
  it('shows static action list when prefix is just ">"', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: '>' } })
    // "New task" and "Go to workspace hub" are the seed actions.
    expect(screen.getByText(/new task/i)).toBeInTheDocument()
    expect(screen.getByText(/workspace hub/i)).toBeInTheDocument()
  })

  it('Enter on "new task" navigates to /workspace/new-task', () => {
    const onOpenChange = vi.fn()
    render(withRouter(<CommandPalette open onOpenChange={onOpenChange} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: '>new' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/workspace/new-task')
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('filters actions by substring', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: '>hub' } })
    expect(screen.getByText(/workspace hub/i)).toBeInTheDocument()
    expect(screen.queryByText(/new task/i)).not.toBeInTheDocument()
  })
})


// ---------------------------------------------------------------------------
// Stubbed prefixes
// ---------------------------------------------------------------------------


describe('CommandPalette — stubbed prefixes (f: / c: / k:)', () => {
  it('f: renders "coming in later iteration" placeholder', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    fireEvent.change(screen.getByPlaceholderText(/type/i), { target: { value: 'f:' } })
    expect(screen.getByText(/coming/i)).toBeInTheDocument()
  })

  it('c: renders "coming" placeholder', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    fireEvent.change(screen.getByPlaceholderText(/type/i), { target: { value: 'c:' } })
    expect(screen.getByText(/coming/i)).toBeInTheDocument()
  })

  it('k: renders "coming" placeholder', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    fireEvent.change(screen.getByPlaceholderText(/type/i), { target: { value: 'k:' } })
    expect(screen.getByText(/coming/i)).toBeInTheDocument()
  })
})


// ---------------------------------------------------------------------------
// Mixed mode (no prefix) — recent tasks + top actions
// ---------------------------------------------------------------------------


describe('CommandPalette — mixed mode (no prefix)', () => {
  beforeEach(() => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-a', project_id: 'p1', branch: 'feat/mix', status: 'analyzing' }),
      ],
    }
  })

  it('empty input shows both a task row and an action row', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    // Task shows up (active tasks surface here by default).
    expect(screen.getByText('feat/mix')).toBeInTheDocument()
    // At least one action.
    expect(screen.getByText(/new task/i)).toBeInTheDocument()
  })

  it('free-text query filters both tasks and actions by substring', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    fireEvent.change(screen.getByPlaceholderText(/type/i), { target: { value: 'mix' } })
    expect(screen.getByText('feat/mix')).toBeInTheDocument()
    expect(screen.queryByText(/new task/i)).not.toBeInTheDocument()
  })
})


// ---------------------------------------------------------------------------
// Keyboard navigation
// ---------------------------------------------------------------------------


describe('CommandPalette — keyboard navigation', () => {
  beforeEach(() => {
    mockProjectsState.data = { projects: [{ id: 'p1', name: 'Alpha' }] }
    mockTasksState.data = {
      tasks: [
        makeTask({ id: 'tid-a', project_id: 'p1', branch: 'feat/row-a' }),
        makeTask({ id: 'tid-b', project_id: 'p1', branch: 'feat/row-b' }),
        makeTask({ id: 'tid-c', project_id: 'p1', branch: 'feat/row-c' }),
      ],
    }
  })

  it('Arrow-down moves selection to the next row', () => {
    const onOpenChange = vi.fn()
    render(withRouter(<CommandPalette open onOpenChange={onOpenChange} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: 't:' } })
    // First row selected by default → Arrow-down moves to second → Enter
    // navigates to 'tid-b'.
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/workspace/tasks/tid-b')
  })

  it('Arrow-up wraps to the last row when at the top', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: 't:' } })
    fireEvent.keyDown(input, { key: 'ArrowUp' })
    fireEvent.keyDown(input, { key: 'Enter' })
    // Last row is tid-c.
    expect(mockNavigate).toHaveBeenCalledWith('/workspace/tasks/tid-c')
  })

  it('Arrow-down from last wraps to first', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: 't:' } })
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'ArrowDown' }) // wraps to 0 (tid-a)
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).toHaveBeenCalledWith('/workspace/tasks/tid-a')
  })

  it('typing resets selection to 0', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: 't:' } })
    fireEvent.keyDown(input, { key: 'ArrowDown' }) // now on tid-b
    fireEvent.change(input, { target: { value: 't:row' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    // After typing, selection reset to 0 → tid-a.
    expect(mockNavigate).toHaveBeenCalledWith('/workspace/tasks/tid-a')
  })
})


// ---------------------------------------------------------------------------
// Empty result surface
// ---------------------------------------------------------------------------


describe('CommandPalette — no results', () => {
  it('renders an em-dash empty state when nothing matches', () => {
    mockTasksState.data = { tasks: [] }
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    fireEvent.change(screen.getByPlaceholderText(/type/i), { target: { value: 't:zzz' } })
    // Default family em-dash placeholder.
    expect(screen.getByText(/no matches/i)).toBeInTheDocument()
  })

  it('Enter on empty results is a no-op', () => {
    mockTasksState.data = { tasks: [] }
    const onOpenChange = vi.fn()
    render(withRouter(<CommandPalette open onOpenChange={onOpenChange} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: 't:zzz' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(mockNavigate).not.toHaveBeenCalled()
    expect(onOpenChange).not.toHaveBeenCalled()
  })
})


// ---------------------------------------------------------------------------
// Prefix-aware placeholder
// ---------------------------------------------------------------------------


describe('CommandPalette — prefix-aware placeholder strip', () => {
  it('shows a distinct badge when prefix is detected', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    const input = screen.getByPlaceholderText(/type/i)
    fireEvent.change(input, { target: { value: 't:' } })
    // The prefix chip surfaces the detected mode near the input.
    expect(screen.getByTestId('palette-mode-chip').textContent).toMatch(/tasks/i)
  })

  it('hides / neutralises the chip in mixed mode', () => {
    render(withRouter(<CommandPalette open onOpenChange={() => {}} />))
    // Default mixed mode — chip still present but labelled mixed/search.
    const chip = screen.getByTestId('palette-mode-chip')
    expect(chip.textContent?.toLowerCase()).toMatch(/mix|search|any/)
  })
})


