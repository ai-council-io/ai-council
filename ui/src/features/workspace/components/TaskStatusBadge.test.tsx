import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { TaskStatus } from '@/types/api'
import { TaskStatusBadge } from './TaskStatusBadge'


const ALL: TaskStatus[] = [
  'created', 'analyzing', 'active', 'submitted', 'completed', 'archived', 'abandoned', 'deleted',
]


describe('TaskStatusBadge', () => {
  it('names every status in sentence case', () => {
    for (const status of ALL) {
      const { unmount } = render(<TaskStatusBadge status={status} />)
      const badge = screen.getByTestId('task-status')
      const expected = status.charAt(0).toUpperCase() + status.slice(1)
      expect(badge).toHaveTextContent(expected)
      expect(badge.textContent).not.toMatch(/[A-Z]{2,}/)
      unmount()
    }
  })

  it('speaks the colours the rest of the app uses for the same states', () => {
    const toneOf = (status: TaskStatus) => {
      const { unmount } = render(<TaskStatusBadge status={status} />)
      const badge = screen.getByTestId('task-status')
      const tone = { attr: badge.getAttribute('data-tone'), cls: badge.className }
      unmount()
      return tone
    }
    expect(toneOf('active')).toMatchObject({ attr: 'working' })
    expect(toneOf('active').cls).toMatch(/text-amber-700 dark:text-amber-400/)
    expect(toneOf('completed')).toMatchObject({ attr: 'done' })
    expect(toneOf('completed').cls).toMatch(/text-emerald-700 dark:text-emerald-400/)
    expect(toneOf('abandoned')).toMatchObject({ attr: 'ended' })
    expect(toneOf('abandoned').cls).toMatch(/text-muted-foreground/)
  })

  it('says where on the forward path the task stands when asked', () => {
    render(<TaskStatusBadge status="active" withStep />)
    expect(screen.getByTestId('task-status')).toHaveTextContent('Active')
    expect(screen.getByTestId('task-status')).toHaveTextContent('step 3 of 6')
  })

  it('claims no step for a task that left the forward path', () => {
    render(<TaskStatusBadge status="abandoned" withStep />)
    expect(screen.getByTestId('task-status')).not.toHaveTextContent(/step/)
  })
})
