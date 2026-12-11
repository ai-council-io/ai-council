import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import type { Project } from '@/types/api'

const baseProject: Project = {
  id: 'proj-42',
  name: 'Council Backend',
  repository_url: null,
  languages: [],
  description: null,
}
let mockProject: Project = baseProject

let mockAuth = { isAdmin: false }
let mockCanManage = true
const mockClearMutate = vi.fn()

vi.mock('./use-settings-context', () => ({
  useProjectSettingsContext: () => ({
    project: mockProject,
    canManage: mockCanManage,
  }),
}))

vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => mockAuth,
}))

vi.mock('../api/use-clear-project-data', () => ({
  useClearProjectData: () => ({ isPending: false, mutate: mockClearMutate }),
}))

vi.mock('../components/ProjectDangerZone', () => ({
  ProjectDangerZone: () => <div data-testid="danger-zone" />,
}))

vi.mock('../components/ProjectPurgeNotice', () => ({
  ProjectPurgeNotice: ({ project }: { project: Project }) =>
    project.purge ? <div data-testid="purge-notice" /> : null,
}))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

async function renderSection() {
  const mod = await import('./ProjectDangerSettings')
  return render(<mod.default />)
}

describe('ProjectDangerSettings', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockAuth = { isAdmin: false }
    mockCanManage = true
    mockProject = baseProject
  })

  it('keeps project deletion out of reach for non-admins', async () => {
    await renderSection()
    expect(screen.queryByTestId('danger-zone')).not.toBeInTheDocument()
  })

  it('offers project deletion to admins', async () => {
    mockAuth = { isAdmin: true }
    await renderSection()
    expect(screen.getByTestId('danger-zone')).toBeInTheDocument()
  })

  // Clearing is owner-or-admin server-side and deletion is admin-only, so a
  // viewer has nothing to do here — render nothing rather than dead buttons.
  it('renders nothing at all for a viewer', async () => {
    mockCanManage = false
    const { container } = await renderSection()
    expect(container).toBeEmptyDOMElement()
  })

  it('keeps the clear-data card for an admin who does not own the project', async () => {
    mockCanManage = false
    mockAuth = { isAdmin: true }
    await renderSection()
    expect(screen.getByTestId('clear-data-open')).toBeInTheDocument()
  })

  // Clearing the graph is irreversible; it asks first, then names the project
  // it is about to wipe.
  it('confirms before clearing analysis data', async () => {
    await renderSection()
    fireEvent.click(screen.getByTestId('clear-data-open'))

    expect(screen.getByText('Clear project data')).toBeInTheDocument()
    fireEvent.click(screen.getByText('Clear all data'))
    expect(mockClearMutate).toHaveBeenCalledWith('proj-42', expect.anything())
  })

  // ADR-180: the clear runs in the background, so what it did is read from the project.
  it('shows what the last clear removed and kept', async () => {
    mockProject = {
      ...baseProject,
      last_clear: {
        finished_at: '2026-09-28T14:02:00+00:00',
        requested_by: 'admin-1',
        nodes_deleted: 289_731,
        nodes_kept: 2_917,
        nodes_kept_authored: 2_693,
        points_deleted: 41_022,
      },
    }
    await renderSection()
    expect(screen.getByTestId('clear-data-summary')).toBeInTheDocument()
    expect(screen.getByTestId('kept-authored-figure')).toHaveTextContent('2,693')
  })

  it('shows no receipt for a project never cleared', async () => {
    await renderSection()
    expect(screen.queryByTestId('clear-data-summary')).toBeNull()
  })

  it.each([
    ['a clear runs', { kind: 'clear' as const, error: null }],
    ['the project is being deleted', { kind: 'delete' as const, error: null }],
    ['a deletion stopped', { kind: 'delete' as const, error: 'the graph purge ran out of time' }],
  ])('offers no clear while %s', async (_label, purge) => {
    mockProject = { ...baseProject, purge: { ...purge, requested_at: null, requested_by: null } }
    await renderSection()
    expect(screen.getByTestId('clear-data-open')).toBeDisabled()
    expect(screen.getByTestId('purge-notice')).toBeInTheDocument()
  })

  it('lets a stopped clear be asked for again from the card', async () => {
    mockProject = {
      ...baseProject,
      purge: { kind: 'clear', requested_at: null, requested_by: null, error: 'stopped' },
    }
    await renderSection()
    expect(screen.getByTestId('clear-data-open')).toBeEnabled()
  })
})
