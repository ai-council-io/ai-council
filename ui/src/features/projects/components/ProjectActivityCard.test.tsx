import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { Task, TaskStatus } from '@/types/api'
import { ProjectActivityCard } from './ProjectActivityCard'

const mockTasks = vi.fn()

vi.mock('@/features/workspace/api/use-tasks', () => ({
  useTasks: (...args: unknown[]) => mockTasks(...args),
}))

vi.mock('react-router', () => ({
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
}))

function task(overrides: Partial<Task> & { id: string; status: TaskStatus }): Task {
  return {
    user_id: 'u1',
    project_id: 'proj-1',
    vm_id: 'vm1',
    branch: 'feature/x',
    base_commit: 'abc',
    stand_path: '/stand',
    backend_config: {},
    created_at: 1,
    updated_at: 1,
    name: null,
    error_message: null,
    ...overrides,
  } as Task
}

describe('ProjectActivityCard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockTasks.mockReturnValue({ data: { tasks: [] } })
  })

  it('asks for this project only', () => {
    render(<ProjectActivityCard projectId="proj-1" />)
    expect(mockTasks).toHaveBeenCalledWith({ project_id: 'proj-1' })
  })

  it('lists active tasks newest first and hides terminal ones', () => {
    mockTasks.mockReturnValue({
      data: {
        tasks: [
          task({ id: 't1', status: 'active', name: 'Refactor parser', updated_at: 10 }),
          task({ id: 't2', status: 'archived', name: 'Old work', updated_at: 99 }),
          task({ id: 't3', status: 'created', name: 'New idea', updated_at: 20 }),
        ],
      },
    })

    render(<ProjectActivityCard projectId="proj-1" />)

    const links = screen.getAllByRole('link').filter((a) => a.getAttribute('href')?.includes('/tasks/'))
    expect(links.map((a) => a.getAttribute('href'))).toEqual([
      '/workspace/tasks/t3',
      '/workspace/tasks/t1',
    ])
    expect(screen.queryByText('Old work')).not.toBeInTheDocument()
  })

  it('shows the status the way the workspace shows it', () => {
    // One status vocabulary for a task wherever it appears (status-visual.ts).
    mockTasks.mockReturnValue({
      data: { tasks: [task({ id: 't1', status: 'active', name: 'Refactor parser' })] },
    })
    render(<ProjectActivityCard projectId="proj-1" />)
    expect(screen.getByTestId('task-status')).toHaveTextContent('Active')
  })

  it('falls back to the branch when a task has no name', () => {
    mockTasks.mockReturnValue({
      data: { tasks: [task({ id: 't1', status: 'active', branch: 'fix/login' })] },
    })
    render(<ProjectActivityCard projectId="proj-1" />)
    expect(screen.getByText('fix/login')).toBeInTheDocument()
  })

  it('counts the overflow instead of growing the card', () => {
    mockTasks.mockReturnValue({
      data: {
        tasks: [1, 2, 3, 4, 5].map((n) =>
          task({ id: `t${n}`, status: 'active', name: `Task ${n}`, updated_at: n }),
        ),
      },
    })
    render(<ProjectActivityCard projectId="proj-1" />)
    expect(screen.getByText('+2 more')).toBeInTheDocument()
  })

  it('says nothing is running when there are no active tasks', () => {
    render(<ProjectActivityCard projectId="proj-1" />)
    expect(screen.getByText(/No tasks running/)).toBeInTheDocument()
  })
})
