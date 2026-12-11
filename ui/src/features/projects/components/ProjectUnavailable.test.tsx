import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { AxiosError, type AxiosResponse } from 'axios'

import type { Project, ProjectPurge } from '@/types/api'

let admin = true

vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => ({ isAdmin: admin }),
}))
vi.mock('react-router', () => ({
  Link: ({ to, children }: { to: string; children: React.ReactNode }) => <a href={to}>{children}</a>,
}))

import { ProjectUnavailable } from './ProjectUnavailable'

/** What the api client hands a query when the gateway answered: axios, status and body. */
function answered(status: number, detail: string): AxiosError {
  return new AxiosError('Request failed', 'ERR_BAD_REQUEST', undefined, undefined, {
    status,
    data: { detail },
  } as AxiosResponse)
}

const NOT_FOUND = answered(404, 'Project not found: 4a48351a-f590-4f78-9cd5-4ea1411bf0ee')

function seen(purge: ProjectPurge | null): Project {
  return {
    id: '4a48351a-f590-4f78-9cd5-4ea1411bf0ee',
    name: 'purge-stall-stale',
    repository_url: null,
    languages: [],
    description: null,
    purge,
  }
}

const DELETING: ProjectPurge = {
  kind: 'delete',
  requested_at: '2026-09-28T19:49:56+00:00',
  requested_by: 'admin-1',
  error: null,
}

beforeEach(() => {
  admin = true
})

describe('ProjectUnavailable (ADR-180)', () => {
  it('says a project it watched being deleted was deleted — not that it failed to load', () => {
    render(<ProjectUnavailable error={NOT_FOUND} lastSeen={seen(DELETING)} />)

    expect(screen.getByTestId('project-unavailable')).toHaveTextContent('purge-stall-stale was deleted')
    expect(screen.queryByText(/failed to load/i)).toBeNull()
    expect(screen.getByRole('link', { name: /all projects/i })).toHaveAttribute('href', '/')
  })

  it('calls a stopped deletion that then answers 404 deleted too: someone resumed it', () => {
    render(
      <ProjectUnavailable
        error={NOT_FOUND}
        lastSeen={seen({ ...DELETING, error: 'The deletion stopped without finishing.' })}
      />,
    )

    expect(screen.getByTestId('project-unavailable')).toHaveTextContent('was deleted')
  })

  it('says a project it never saw being deleted is not here, without guessing why', () => {
    render(<ProjectUnavailable error={NOT_FOUND} lastSeen={undefined} />)

    const block = screen.getByTestId('project-unavailable')
    expect(block).toHaveTextContent(/this project is not here/i)
    expect(block).not.toHaveTextContent(/was deleted/i)
    expect(screen.queryByText(/failed to load/i)).toBeNull()
  })

  it('does not call a project deleted after watching a clear: a clear never removes it', () => {
    render(
      <ProjectUnavailable error={NOT_FOUND} lastSeen={seen({ ...DELETING, kind: 'clear' })} />,
    )

    expect(screen.getByTestId('project-unavailable')).not.toHaveTextContent(/was deleted/i)
  })

  it('shows any other failure as a failure, in the server’s words', () => {
    render(
      <ProjectUnavailable
        error={answered(503, 'state-service did not answer')}
        lastSeen={seen(DELETING)}
      />,
    )

    expect(screen.getByText(/failed to load project/i)).toHaveTextContent(
      'state-service did not answer',
    )
    expect(screen.queryByTestId('project-unavailable')).toBeNull()
  })

  it('shows a request that got no answer at all as a failure', () => {
    render(<ProjectUnavailable error={new Error('Network Error')} lastSeen={undefined} />)

    expect(screen.getByText(/failed to load project/i)).toBeInTheDocument()
  })

  it('points an admin at the archive of the deleted project, and nobody else', () => {
    const { unmount } = render(<ProjectUnavailable error={NOT_FOUND} lastSeen={seen(DELETING)} />)
    // The archives sit on System health's Data tab: the link opens that tab, not the Alerts one.
    expect(screen.getByRole('link', { name: /archive/i })).toHaveAttribute(
      'href',
      '/admin/system-health?tab=data',
    )
    unmount()

    admin = false
    render(<ProjectUnavailable error={NOT_FOUND} lastSeen={seen(DELETING)} />)
    expect(screen.queryByRole('link', { name: /archive/i })).toBeNull()
    // The sentence stays true for them: the archive exists, an admin holds it.
    expect(screen.getByTestId('project-unavailable')).toHaveTextContent(/admin/i)
  })
})
