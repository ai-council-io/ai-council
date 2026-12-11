import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import type { Project, ProjectPurge } from '@/types/api'

const deleteMutate = vi.fn()
const clearMutate = vi.fn()

vi.mock('../api/use-delete-project', () => ({
  useDeleteProject: () => ({ mutate: deleteMutate, isPending: false }),
}))
vi.mock('../api/use-clear-project-data', () => ({
  useClearProjectData: () => ({ mutate: clearMutate, isPending: false }),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

import { ProjectPurgeNotice } from './ProjectPurgeNotice'

function project(purge: ProjectPurge | null): Project {
  return {
    id: 'p-1', name: 'keycloak', repository_url: null, languages: [], description: null, purge,
  }
}

function purge(kind: 'delete' | 'clear', error: string | null = null): ProjectPurge {
  return { kind, requested_at: '2026-09-28T12:00:00+00:00', requested_by: 'admin-1', error }
}

beforeEach(() => {
  deleteMutate.mockReset()
  clearMutate.mockReset()
})

describe('ProjectPurgeNotice (ADR-180)', () => {
  it('says nothing about a project with no purge', () => {
    const { container } = render(
      <ProjectPurgeNotice project={project(null)} canRetryDelete canRetryClear />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('tells a reader of a project being deleted that its knowledge is archived first', () => {
    render(<ProjectPurgeNotice project={project(purge('delete'))} canRetryDelete canRetryClear />)
    const notice = screen.getByTestId('purge-notice')
    expect(notice).toHaveTextContent(/being deleted/i)
    expect(notice).toHaveTextContent(/archived before anything is removed/i)
    // The order of the steps, not a report of one: the mark is set before the run starts, so a
    // running deletion may not have reached its archive step yet — and a run that never started
    // (2026-09-28, the stalled-purge check) never did. Only the server's word could say it has.
    expect(notice).not.toHaveTextContent(/were archived/i)
    // Nothing to retry while it runs.
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('shows a stopped deletion in the server words and resumes it for an admin', () => {
    const said = 'Deleting the project’s graph data did not finish: graph-service timed out'
    render(
      <ProjectPurgeNotice project={project(purge('delete', said))} canRetryDelete canRetryClear />,
    )
    expect(screen.getByTestId('purge-notice-error')).toHaveTextContent(said)
    fireEvent.click(screen.getByRole('button', { name: /retry deletion/i }))
    expect(deleteMutate).toHaveBeenCalledWith(
      { projectId: 'p-1', confirmName: 'keycloak' },
      expect.anything(),
    )
  })

  it('does not offer the retry to someone who may not delete', () => {
    render(
      <ProjectPurgeNotice
        project={project(purge('delete', 'stopped'))}
        canRetryDelete={false}
        canRetryClear
      />,
    )
    expect(screen.queryByRole('button', { name: /retry/i })).toBeNull()
    expect(screen.getByTestId('purge-notice')).toHaveTextContent(/admin/i)
  })

  it('says a clear keeps knowledge, and resumes a stopped one', () => {
    const { rerender } = render(
      <ProjectPurgeNotice project={project(purge('clear'))} canRetryDelete={false} canRetryClear />,
    )
    expect(screen.getByTestId('purge-notice')).toHaveTextContent(/knowledge/i)

    rerender(
      <ProjectPurgeNotice
        project={project(purge('clear', 'vector-service unreachable'))}
        canRetryDelete={false}
        canRetryClear
      />,
    )
    fireEvent.click(screen.getByRole('button', { name: /retry clear/i }))
    expect(clearMutate).toHaveBeenCalledWith('p-1', expect.anything())
  })
})
