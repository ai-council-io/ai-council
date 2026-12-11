import type { ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import type {
  ForgeProjectSelection,
  Project,
  ProjectListResponse,
} from '@/types/api'

const mockProjects: Project[] = [
  {
    id: 'p1',
    name: 'Alpha Service',
    repository_url: '/projects/alpha',
    languages: ['python', 'typescript'],
    description: 'Backend + frontend',
  },
  {
    id: 'p2',
    name: 'Beta Library',
    repository_url: '/projects/beta',
    languages: ['python'],
    description: null,
  },
  {
    id: 'p3',
    name: 'Gamma App',
    repository_url: '/projects/gamma',
    languages: ['php'],
    description: 'Legacy PHP app',
  },
]

const mockData: ProjectListResponse = {
  projects: mockProjects,
  total: 3,
}

let mockUseProjectsReturn = {
  data: mockData as ProjectListResponse | undefined,
  isLoading: false,
  error: null as Error | null,
}

const mockNavigate = vi.fn()
vi.mock('react-router', () => ({
  useNavigate: () => mockNavigate,
  // The dashboard renders a Workspace CTA <Link> (T13.3). These tests don't
  // wrap in a Router, so stub Link as a plain anchor.
  Link: ({ to, children }: { to: string; children?: ReactNode }) => (
    <a href={to}>{children}</a>
  ),
}))

const useProjectsCalls: unknown[][] = []
vi.mock('../api/use-projects', () => ({
  useProjects: (...args: unknown[]) => {
    useProjectsCalls.push(args)
    return mockUseProjectsReturn
  },
}))

// Company scope (ADR-041): the empty state names the active company so "no
// projects" is not mistaken for "no projects anywhere". Same stubbing rationale
// as the hooks below — the real hook calls useQuery.
let mockActiveCompany: { name: string; canSwitch: boolean } = {
  name: 'Acme Corp',
  canSwitch: false,
}
vi.mock('@/features/companies/api/use-companies', () => ({
  useActiveCompany: () => mockActiveCompany,
}))
vi.mock('@/features/companies/components/CompanyScopeNote', () => ({
  CompanyScopeNote: ({ what }: { what: string }) =>
    mockActiveCompany.canSwitch
      ? <p>Missing {what}? They may be in another company.</p>
      : null,
}))

// RBAC (ADR-041): DashboardPage gates the create-project buttons on
// usePermissions(). Drive `can` from a per-test variable — permissive by
// default (full UI, reset in beforeEach), flipped to deny in the gating tests
// below. Stubbing it also keeps these render tests QueryClientProvider-free.
let mockCan: (resourceType: string, feature: string, action: string, scopeId?: string) => boolean =
  () => true
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({
    can: (resourceType: string, feature: string, action: string, scopeId?: string) =>
      mockCan(resourceType, feature, action, scopeId),
    isPlatformAdmin: false,
    isCompanyManager: false,
    permissions: [],
  }),
}))

// StatsRow now consumes useDashboardOverview (via TanStack Query). We
// stub it so DashboardPage tests don't have to wrap in a
// QueryClientProvider — the hero-strip behaviour itself is covered by
// StatsRow.test.tsx.
vi.mock('../api/use-dashboard-overview', () => ({
  useDashboardOverview: () => ({
    data: { total_projects: 0, total_loc: 0, active_analyses: 0, major_smells: 0 },
    isLoading: false,
    isError: false,
  }),
}))

// Hoisted mock for the create-project mutation so individual tests can
// control the resolved payload or force an error.
const mockMutateAsync = vi.fn()
vi.mock('@/features/projects/api/use-create-project', () => ({
  useCreateProject: () => ({ mutateAsync: mockMutateAsync }),
}))

vi.mock('@/features/projects/components/CreateProjectDialog', () => ({
  CreateProjectDialog: () => <div data-testid="create-dialog" />,
}))

// Capture the onSelect prop so forge-select flow tests can invoke it
// directly without driving the full repo picker UI here.
let capturedOnForgeSelect: ((s: ForgeProjectSelection) => void) | null = null
vi.mock('@/features/projects/components/NewProjectFromForgeDialog', () => ({
  NewProjectFromForgeDialog: (props: { onSelect: (s: ForgeProjectSelection) => void }) => {
    capturedOnForgeSelect = props.onSelect
    return <div data-testid="forge-dialog" />
  },
}))

vi.mock('sonner', () => ({
  toast: { info: vi.fn(), success: vi.fn(), error: vi.fn() },
}))

vi.mock('@/features/projects/api/use-health-score', () => ({
  useHealthScore: () => ({ data: undefined }),
}))

// T4.7.b: Dashboard now mounts NewTaskDialog (which itself depends on
// TanStack Query's QueryClient via useVMs/useProjects). Stub it out so
// dashboard render tests stay focused on dashboard concerns.
vi.mock('@/features/workspace/components/NewTaskDialog', () => ({
  NewTaskDialog: () => <div data-testid="new-task-dialog" />,
  NewTaskDashboardButton: ({ onClick }: { onClick: () => void }) => (
    <button data-testid="new-task-button" onClick={onClick}>
      New Task
    </button>
  ),
}))

describe('DashboardPage', () => {
  beforeEach(() => {
    mockUseProjectsReturn = {
      data: mockData,
      isLoading: false,
      error: null,
    }
    mockNavigate.mockClear()
    mockMutateAsync.mockReset()
    capturedOnForgeSelect = null
    mockCan = () => true
    // Single company by default — the scope is unambiguous, plain copy stands.
    mockActiveCompany = { name: 'Acme Corp', canSwitch: false }
  })

  async function renderPage() {
    const mod = await import('./DashboardPage')
    return render(<mod.default />)
  }

  it('lists projects being deleted, so one is seen going away (ADR-180)', async () => {
    useProjectsCalls.length = 0
    await renderPage()
    expect(useProjectsCalls).toContainEqual([{ includeDeleting: true }])
  })

  it('renders page title', async () => {
    await renderPage()
    expect(screen.getByText('Dashboard')).toBeInTheDocument()
  })

  it('renders all project cards', async () => {
    await renderPage()
    expect(screen.getByText('Alpha Service')).toBeInTheDocument()
    expect(screen.getByText('Beta Library')).toBeInTheDocument()
    expect(screen.getByText('Gamma App')).toBeInTheDocument()
  })

  it('offers no Analyze action: a run is started from the project page', async () => {
    await renderPage()
    expect(screen.queryByRole('button', { name: /analyze/i })).toBeNull()
  })

  it('renders language badges on project cards', async () => {
    await renderPage()
    expect(screen.getAllByText('python').length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText('typescript')).toBeInTheDocument()
    expect(screen.getByText('php')).toBeInTheDocument()
  })

  it('filters projects by language search', async () => {
    await renderPage()
    const input = screen.getByPlaceholderText('Search projects...')
    fireEvent.change(input, { target: { value: 'typescript' } })
    expect(screen.getByText('Alpha Service')).toBeInTheDocument()
    expect(screen.queryByText('Beta Library')).not.toBeInTheDocument()
    expect(screen.queryByText('Gamma App')).not.toBeInTheDocument()
  })

  it('filters projects by name search', async () => {
    await renderPage()
    const input = screen.getByPlaceholderText('Search projects...')
    fireEvent.change(input, { target: { value: 'beta' } })
    expect(screen.queryByText('Alpha Service')).not.toBeInTheDocument()
    expect(screen.getByText('Beta Library')).toBeInTheDocument()
  })

  it('filters projects by description search', async () => {
    await renderPage()
    const input = screen.getByPlaceholderText('Search projects...')
    fireEvent.change(input, { target: { value: 'legacy' } })
    expect(screen.getByText('Gamma App')).toBeInTheDocument()
    expect(screen.queryByText('Alpha Service')).not.toBeInTheDocument()
  })

  it('shows no match message when search has no results', async () => {
    await renderPage()
    const input = screen.getByPlaceholderText('Search projects...')
    fireEvent.change(input, { target: { value: 'nonexistent' } })
    expect(screen.getByText('No projects match your search')).toBeInTheDocument()
  })

  it('shows empty state when no projects exist', async () => {
    mockUseProjectsReturn = {
      data: { projects: [], total: 0 },
      isLoading: false,
      error: null,
    }
    await renderPage()
    expect(screen.getByText('No projects yet')).toBeInTheDocument()
  })

  // ADR-041: projects are tenant-bound, so "none" is only ever true of the
  // company you are currently in. Say which one when the user has others.
  it('names the active company in the empty state when it is switchable', async () => {
    mockActiveCompany = { name: 'Acme Corp', canSwitch: true }
    mockUseProjectsReturn = {
      data: { projects: [], total: 0 },
      isLoading: false,
      error: null,
    }
    await renderPage()
    expect(screen.getByText('No projects in Acme Corp')).toBeInTheDocument()
    expect(screen.queryByText('No projects yet')).toBeNull()
    expect(screen.getByText(/may be in another company/i)).toBeInTheDocument()
  })

  it('shows loading state', async () => {
    mockUseProjectsReturn = { data: undefined, isLoading: true, error: null }
    await renderPage()
    expect(screen.getByText('Dashboard')).toBeInTheDocument()
    expect(screen.queryByText('Alpha Service')).not.toBeInTheDocument()
  })

  it('shows error state', async () => {
    mockUseProjectsReturn = { data: undefined, isLoading: false, error: new Error('Network fail') }
    await renderPage()
    expect(screen.getByText(/Failed to load projects/)).toBeInTheDocument()
  })

  it('handles project with empty languages array', async () => {
    mockUseProjectsReturn = {
      data: {
        projects: [{
          id: 'p-empty',
          name: 'No Lang Project',
          repository_url: '/projects/empty',
          languages: [],
          description: null,
        }],
        total: 1,
      },
      isLoading: false,
      error: null,
    }
    await renderPage()
    expect(screen.getByText('No Lang Project')).toBeInTheDocument()
  })

  describe('forge create flow (T1.7.c)', () => {
    const selection: ForgeProjectSelection = {
      provider: 'github',
      provider_repo_id: 'acme/alpha',
      full_name: 'acme/alpha',
      canonical_url: 'https://github.com/acme/alpha',
      default_branch: 'main',
      selected_branch: 'feature/x',
      installation_id: 'inst-1',
    }

    it('maps forge selection to CreateProjectRequest on select', async () => {
      mockMutateAsync.mockResolvedValueOnce({
        id: 'p-new',
        name: 'acme/alpha',
        repository_url: 'https://github.com/acme/alpha',
        languages: [],
        description: null,
      })

      await renderPage()
      expect(capturedOnForgeSelect).not.toBeNull()

      await capturedOnForgeSelect!(selection)

      expect(mockMutateAsync).toHaveBeenCalledWith({
        name: 'acme/alpha',
        repository_url: 'https://github.com/acme/alpha',
        canonical_url: 'https://github.com/acme/alpha',
        provider: 'github',
        provider_project_id: 'acme/alpha',
        default_branch: 'feature/x',
      })
    })

    it('navigates to project detail on success', async () => {
      mockMutateAsync.mockResolvedValueOnce({
        id: 'p-new',
        name: 'acme/alpha',
        repository_url: 'https://github.com/acme/alpha',
        languages: [],
        description: null,
      })

      await renderPage()
      await capturedOnForgeSelect!(selection)

      await waitFor(() => {
        expect(mockNavigate).toHaveBeenCalledWith('/projects/p-new')
      })
    })

    it('surfaces server error without navigating', async () => {
      mockMutateAsync.mockRejectedValueOnce(new Error('409 canonical_url exists'))

      await renderPage()
      await capturedOnForgeSelect!(selection)

      expect(mockNavigate).not.toHaveBeenCalled()
    })

    it('passes selected_branch (not default_branch) as new default', async () => {
      // User explicitly chose a non-default branch in the picker — T1.8 MR poll
      // + hot analysis should honour that as the project's baseline.
      mockMutateAsync.mockResolvedValueOnce({
        id: 'p-new',
        name: 'acme/alpha',
        repository_url: 'https://github.com/acme/alpha',
        languages: [],
        description: null,
      })

      await renderPage()
      await capturedOnForgeSelect!({
        ...selection,
        default_branch: 'main',
        selected_branch: 'release/2.0',
      })

      const payload = mockMutateAsync.mock.calls[0][0]
      expect(payload.default_branch).toBe('release/2.0')
    })
  })

  describe('provider grouping (T2.3)', () => {
    const mixedProjects: Project[] = [
      {
        id: 'p-local',
        name: 'Alpha Local',
        repository_url: '/srv/alpha',
        languages: ['python'],
        description: null,
        provider: 'local',
        canonical_url: 'local://p-local',
      },
      {
        id: 'p-gh',
        name: 'Gamma GitHub',
        repository_url: 'https://github.com/acme/gamma',
        languages: ['typescript'],
        description: null,
        provider: 'github',
        canonical_url: 'https://github.com/acme/gamma',
      },
      {
        id: 'p-gl',
        name: 'Beta GitLab',
        repository_url: 'https://gitlab.com/acme/beta',
        languages: ['go'],
        description: null,
        provider: 'gitlab',
        canonical_url: 'https://gitlab.com/acme/beta',
      },
    ]

    beforeEach(() => {
      mockUseProjectsReturn = {
        data: { projects: mixedProjects, total: 3 },
        isLoading: false,
        error: null,
      }
    })

    async function cycleSortToProvider() {
      // Sort mode cycles name → provider on click.
      fireEvent.click(screen.getByRole('button', { name: /By Name/ })) // → By Provider
    }

    it('exposes provider button label after one click', async () => {
      await renderPage()
      await cycleSortToProvider()
      expect(screen.getByRole('button', { name: /By Provider/ })).toBeInTheDocument()
    })

    it('renders GitHub / GitLab / Local headings when grouped', async () => {
      await renderPage()
      await cycleSortToProvider()
      // uppercase tracking applied via Tailwind class → text content preserved
      expect(screen.getByRole('heading', { name: 'GitHub' })).toBeInTheDocument()
      expect(screen.getByRole('heading', { name: 'GitLab' })).toBeInTheDocument()
      expect(screen.getByRole('heading', { name: 'Local' })).toBeInTheDocument()
    })

    it('groups each project under the right provider section', async () => {
      await renderPage()
      await cycleSortToProvider()

      const ghSection = screen.getByRole('heading', { name: 'GitHub' }).closest('section')
      const glSection = screen.getByRole('heading', { name: 'GitLab' }).closest('section')
      const localSection = screen.getByRole('heading', { name: 'Local' }).closest('section')

      expect(ghSection).not.toBeNull()
      expect(glSection).not.toBeNull()
      expect(localSection).not.toBeNull()
      expect(ghSection!.textContent).toContain('Gamma GitHub')
      expect(glSection!.textContent).toContain('Beta GitLab')
      expect(localSection!.textContent).toContain('Alpha Local')
    })

    it('hides headings for providers with no matching projects after filter', async () => {
      await renderPage()
      await cycleSortToProvider()

      const input = screen.getByPlaceholderText('Search projects...')
      fireEvent.change(input, { target: { value: 'github' } })

      expect(screen.getByRole('heading', { name: 'GitHub' })).toBeInTheDocument()
      // Empty GitLab / Local buckets must not render a heading at all —
      // operators should not see a section with zero cards below it.
      expect(screen.queryByRole('heading', { name: 'GitLab' })).not.toBeInTheDocument()
      expect(screen.queryByRole('heading', { name: 'Local' })).not.toBeInTheDocument()
    })

    it('falls back missing provider to Local bucket', async () => {
      mockUseProjectsReturn = {
        data: {
          projects: [
            {
              id: 'p-unset',
              name: 'Zeta Legacy',
              repository_url: '/srv/zeta',
              languages: [],
              description: null,
              // no `provider` field — legacy pre-T2.1 row
            } as Project,
          ],
          total: 1,
        },
        isLoading: false,
        error: null,
      }
      await renderPage()
      await cycleSortToProvider()

      const localSection = screen.getByRole('heading', { name: 'Local' }).closest('section')
      expect(localSection).not.toBeNull()
      expect(localSection!.textContent).toContain('Zeta Legacy')
    })
  })

  describe('create-button gating (ADR-041 phase 5.3)', () => {
    it('hides both create buttons when the user lacks create grants', async () => {
      mockCan = () => false
      await renderPage()

      expect(screen.queryByRole('button', { name: /From Forge/ })).toBeNull()
      expect(screen.queryByRole('button', { name: /New Project/ })).toBeNull()
      // The always-available task CTA stays put — gating is scoped to creates.
      expect(screen.getByTestId('new-task-button')).toBeInTheDocument()
    })

    it('shows only the source the caller is granted (forge yes, disk no)', async () => {
      // can('project_create', <feature>, 'create') — grant forge, deny disk.
      mockCan = (_resourceType, feature) => feature === 'forge'
      await renderPage()

      expect(screen.getByRole('button', { name: /From Forge/ })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /New Project/ })).toBeNull()
    })
  })
})
