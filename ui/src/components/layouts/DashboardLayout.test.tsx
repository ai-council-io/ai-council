import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { Shield } from 'lucide-react'
import { DashboardLayout } from './DashboardLayout'
import { UiExtensionProvider, type UiExtension } from '@/app/extension'
import { MATRIX_SECTIONS, sectionGrants } from '@/features/admin/roles/catalog'
import type { Project } from '@/types/api'

const mockProject: Project = {
  id: 'proj-99',
  name: 'Test Project',
  repository_url: '/projects/test',
  languages: ['python', 'typescript'],
  description: 'A test project',
}

let mockUseProjectReturn = {
  data: mockProject as Project | undefined,
  isLoading: false,
  error: null as Error | null,
}

let mockPathname = '/projects/proj-99'
let mockSearch = ''
let mockLastProjectId: string | null = null
const mockSetLastProjectId = vi.fn()
const mockNavigate = vi.fn()

vi.mock('react-router', async (importOriginal) => ({
  matchPath: (await importOriginal<typeof import('react-router')>()).matchPath,
  Outlet: () => <div data-testid="outlet">Page content</div>,
  NavLink: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to} data-testid="nav-link">{children}</a>
  ),
  Link: ({ children, to, 'aria-current': current }: React.ComponentProps<'a'> & { to: string }) => (
    <a href={to} aria-current={current}>{children}</a>
  ),
  useLocation: () => ({ pathname: mockPathname, search: mockSearch }),
  useNavigate: () => mockNavigate,
  useParams: () => ({ id: 'proj-99' }),
}))

// The active company is the lens the shell compares an open project against (ADR-041).
// Empty by default: no company known, so nothing here is ever moved by it.
let mockActiveCompanyId = ''
vi.mock('@/features/companies/api/use-companies', () => ({
  useCompanies: () => ({
    data: { companies: [], active_company_id: mockActiveCompanyId },
  }),
}))

vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => mockUseProjectReturn,
}))

vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    isAdmin: false,
    user: { name: 'Test User', email: 'test@example.com' },
  }),
}))

// RBAC (ADR-041): the sidebar gates nav items / settings links on
// usePermissions(). Drive `can` from a per-test variable — permissive by
// default (full nav, reset in beforeEach), flipped to deny in the gating test
// below. Stubbing it also keeps the layout QueryClientProvider-free.
let mockCan: (resourceType: string, feature: string, action: string, scopeId?: string) => boolean =
  () => true
let mockIsCompanyManager = false
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({
    can: (resourceType: string, feature: string, action: string, scopeId?: string) =>
      mockCan(resourceType, feature, action, scopeId),
    isPlatformAdmin: false,
    isCompanyManager: mockIsCompanyManager,
    userId: 'user-1',
    accessEnabled: true,
    permissions: [],
  }),
}))

vi.mock('@/features/search/components/SearchBar', () => ({
  SearchBar: () => <div data-testid="search-bar" />,
}))

// RBAC (ADR-041): the sidebar mounts CompanySwitcher, which calls useCompanies
// (useQuery) and would otherwise demand a QueryClientProvider. Stub it out —
// company-switching has its own coverage; these tests focus on the layout.
vi.mock('@/features/companies/components/CompanySwitcher', () => ({
  CompanySwitcher: () => <div data-testid="company-switcher" />,
}))

vi.mock('@/stores/ui-store', () => ({
  useUiStore: Object.assign(
    (selector?: (s: Record<string, unknown>) => unknown) => {
      const state = {
        sidebarOpen: true,
        toggleSidebar: vi.fn(),
        theme: 'dark' as const,
        setTheme: vi.fn(),
        responseLanguage: 'en' as const,
        setResponseLanguage: vi.fn(),
        lastProjectId: mockLastProjectId,
        setLastProjectId: mockSetLastProjectId,
      }
      return selector ? selector(state) : state
    },
    { getState: () => ({ sidebarOpen: true, lastProjectId: mockLastProjectId }) },
  ),
  LANGUAGE_LABELS: { en: 'English', ru: 'Russian' },
}))

describe('DashboardLayout', () => {
  beforeEach(() => {
    mockUseProjectReturn = {
      data: mockProject,
      isLoading: false,
      error: null,
    }
    mockCan = () => true
    mockIsCompanyManager = false
    mockPathname = '/projects/proj-99'
    mockSearch = ''
    mockLastProjectId = null
    mockSetLastProjectId.mockReset()
    mockNavigate.mockReset()
    mockActiveCompanyId = ''
  })

  it('renders sidebar with project name', () => {
    render(<DashboardLayout />)
    const matches = screen.getAllByText('Test Project')
    expect(matches.length).toBeGreaterThanOrEqual(1)
  })

  it('renders project languages as comma-separated list in sidebar', () => {
    render(<DashboardLayout />)
    expect(screen.getByText('python, typescript')).toBeInTheDocument()
  })

  it('renders single language in sidebar', () => {
    mockUseProjectReturn = {
      data: { ...mockProject, languages: ['php'] },
      isLoading: false,
      error: null,
    }
    render(<DashboardLayout />)
    expect(screen.getByText('php')).toBeInTheDocument()
    expect(screen.queryByText('python, typescript')).not.toBeInTheDocument()
  })

  it('renders empty string when no languages', () => {
    mockUseProjectReturn = {
      data: { ...mockProject, languages: [] },
      isLoading: false,
      error: null,
    }
    render(<DashboardLayout />)
    const matches = screen.getAllByText('Test Project')
    expect(matches.length).toBeGreaterThanOrEqual(1)
    expect(screen.queryByText('python')).not.toBeInTheDocument()
  })

  it('shows placeholder when project is loading', () => {
    mockUseProjectReturn = { data: undefined, isLoading: true, error: null }
    render(<DashboardLayout />)
    expect(screen.getByText('...')).toBeInTheDocument()
  })

  it('renders navigation items', () => {
    render(<DashboardLayout />)
    expect(screen.getByText('Dashboard')).toBeInTheDocument()
    expect(screen.getByText('Code')).toBeInTheDocument()
    expect(screen.getByText('AI Chat')).toBeInTheDocument()
  })

  // RBAC (ADR-041 phase 5.1): project nav items carrying a `feature` are filtered
  // out when the caller lacks `project_feature:<feature>:view`. Featureless
  // items (Dashboard) are never gated.
  it('hides feature-gated nav items the user cannot view, keeps featureless ones', () => {
    mockCan = () => false
    render(<DashboardLayout />)
    expect(screen.queryByText('Code')).not.toBeInTheDocument()
    expect(screen.queryByText('AI Chat')).not.toBeInTheDocument()
    expect(screen.queryByText('Quality')).not.toBeInTheDocument()
    // Dashboard has no `feature` → always shown.
    expect(screen.getByText('Dashboard')).toBeInTheDocument()
  })

  // ADR-114: the C4, Dependencies and Expert Review pages were removed. A nav
  // item left behind would lead to a NotFound page — or, worse, to a page that
  // still half-exists.
  it('offers none of the retired pages', () => {
    render(<DashboardLayout />)
    const hrefs = screen.getAllByRole('link').map((a) => a.getAttribute('href'))
    expect(hrefs).not.toContain('/projects/proj-99/dependencies')
    expect(hrefs).not.toContain('/projects/proj-99/expert-review')
    expect(screen.queryByText('C4 Architecture')).not.toBeInTheDocument()
    expect(screen.queryByText('Expert Review')).not.toBeInTheDocument()
    // Control: the project nav did render, so the absences above mean something.
    expect(hrefs).toContain('/projects/proj-99/code')
  })

  // Every permission the nav asks about must be one a role can be granted. The matrix mirror is
  // held against the server catalog by tests/unit/test_authz_service/test_catalog_mirror.py, so
  // together they catch a key renamed in one place and not the other (c4 → graph, ADR-114): such
  // an entry is hidden from every member who is not a platform admin, and admins bypass `can`,
  // so no admin-driven check would notice.
  it('asks only for permissions the catalog can grant', () => {
    const asked = new Set<string>()
    mockCan = (resourceType, feature, action) => {
      asked.add(`${resourceType}:${feature}:${action}`)
      return true
    }
    render(<DashboardLayout />)
    const grantable = new Set(sectionGrants(MATRIX_SECTIONS))
    // Control: the nav did ask, and asked about the key ADR-114 renamed.
    expect(asked).toContain('project_feature:graph:view')
    expect([...asked].filter((key) => !grantable.has(key))).toEqual([])
  })

  // The branch list is graph data and shares the graph's grant, renamed from
  // `c4` when the page it was named after went away.
  it('gates Branches on the graph grant', () => {
    mockCan = (_rt, feature) => feature === 'graph'
    const { unmount } = render(<DashboardLayout />)
    expect(screen.getByText('Branches')).toBeInTheDocument()
    unmount()

    mockCan = (_rt, feature) => feature !== 'graph'
    render(<DashboardLayout />)
    expect(screen.queryByText('Branches')).not.toBeInTheDocument()
  })

  // ADR-120: the server lets a project's owner open every feature of it without a role, and so
  // does the nav — the one bypass `can()` cannot know.
  it("shows the owner their project's features without any grant", () => {
    mockCan = () => false
    mockUseProjectReturn = {
      data: { ...mockProject, owner_id: 'user-1' },
      isLoading: false,
      error: null,
    }
    render(<DashboardLayout />)
    expect(screen.getByText('Code')).toBeInTheDocument()
    expect(screen.getByText('AI Chat')).toBeInTheDocument()
    expect(screen.getByText('Settings')).toBeInTheDocument()
  })

  it('renders page outlet', () => {
    render(<DashboardLayout />)
    expect(screen.getByTestId('outlet')).toBeInTheDocument()
  })

  describe('project settings', () => {
    it('puts the settings page in the project nav', () => {
      render(<DashboardLayout />)
      expect(screen.getByText('Settings').closest('a')).toHaveAttribute(
        'href',
        '/projects/proj-99/settings',
      )
    })

    // Settings is a first-class project_feature now: no `settings:view`, no
    // entry point (the route guard bounces a direct URL too).
    it('hides the settings entry without project_feature:settings:view', () => {
      mockCan = () => false
      render(<DashboardLayout />)
      expect(screen.queryByText('Settings')).not.toBeInTheDocument()
    })

    it('shows the settings entry to a caller granted settings:view', () => {
      mockCan = (resourceType, feature, action) =>
        resourceType === 'project_feature' &&
        feature === 'settings' &&
        action === 'view'
      render(<DashboardLayout />)
      expect(screen.getByText('Settings')).toBeInTheDocument()
    })

    it('names the open section in the breadcrumb trail', () => {
      mockPathname = '/projects/proj-99/settings/repositories'
      render(<DashboardLayout />)
      const trail = screen.getByRole('navigation', { name: 'breadcrumb' })
      expect(trail.textContent).toContain('Test Project')
      expect(trail.textContent).toContain('Settings')
      expect(trail.textContent).toContain('Repositories')
    })

    it('names a section an extension adds in the breadcrumb trail', () => {
      mockPathname = '/projects/proj-99/settings/extension-probe'
      render(
        <UiExtensionProvider
          value={{
            projectSettingsSections: [
              {
                id: 'extension-probe',
                label: 'Extension probe',
                description: 'A section an extension adds.',
                icon: Shield,
                group: 'sources',
                element: null,
              },
            ],
          }}
        >
          <DashboardLayout />
        </UiExtensionProvider>,
      )
      const trail = screen.getByRole('navigation', { name: 'breadcrumb' })
      expect(trail.textContent).toContain('Settings')
      expect(trail.textContent).toContain('Extension probe')
    })

    // /projects/:id/graph draws the whole project, or the graph around one
    // entity when the query names it (AF-245). The trail says which, so the
    // reader is never told they are somewhere they are not.
    it('names the project graph when no entity is focused', () => {
      mockPathname = '/projects/proj-99/graph'
      render(<DashboardLayout />)
      const trail = screen.getByRole('navigation', { name: 'breadcrumb' })
      expect(trail.textContent).toContain('Graph')
      expect(trail.textContent).not.toContain('Entity graph')
      expect(trail.textContent).not.toContain('C4 Architecture')
    })

    it('names the entity graph when one is focused', () => {
      mockPathname = '/projects/proj-99/graph'
      mockSearch = '?start_fqn=python_package%2Fai-council.graph_service'
      render(<DashboardLayout />)
      const trail = screen.getByRole('navigation', { name: 'breadcrumb' })
      expect(trail.textContent).toContain('Entity graph')
    })

    // /projects/:id/analysis/:jobId puts a uuid in the same slot — naming it
    // would read as noise, so only settings expands to a third crumb.
    it('leaves other pages at a two-level trail', () => {
      mockPathname = '/projects/proj-99/analysis/job-7'
      render(<DashboardLayout />)
      const trail = screen.getByRole('navigation', { name: 'breadcrumb' })
      expect(trail.textContent).toContain('Analysis')
      expect(trail.textContent).not.toContain('job-7')
    })
  })

  // Open the user (avatar) menu. Radix's DropdownMenuTrigger opens on the
  // pointerdown/up sequence (not a bare click) — mirrors TaskDetailPage's helper.
  function openUserMenu() {
    const trigger = screen.getByTestId('user-menu-trigger')
    fireEvent.pointerDown(trigger, { button: 0, pointerType: 'mouse' })
    fireEvent.pointerUp(trigger, { button: 0, pointerType: 'mouse' })
    fireEvent.click(trigger, { button: 0 })
  }

  describe('settings items an extension adds (ADR-230)', () => {
    const probe: UiExtension = {
      settingsItems: [
        {
          path: '/settings/extension-probe',
          label: 'Extension probe',
          icon: Shield,
          permission: ['settings', 'license', 'view'],
        },
      ],
    }

    function renderWith(extension: UiExtension) {
      render(
        <UiExtensionProvider value={extension}>
          <DashboardLayout />
        </UiExtensionProvider>,
      )
      openUserMenu()
    }

    it("shows the item to a holder of its grant, and it opens the item's page", () => {
      mockCan = (resourceType, feature, action) =>
        resourceType === 'settings' && feature === 'license' && action === 'view'
      renderWith(probe)
      fireEvent.click(screen.getByText('Extension probe'))
      expect(mockNavigate).toHaveBeenCalledWith('/settings/extension-probe')
    })

    it('hides the item from a caller without the grant', () => {
      mockCan = (_resourceType, feature) => feature !== 'license'
      renderWith(probe)
      expect(screen.queryByText('Extension probe')).toBeNull()
      expect(screen.getByText('Git Forges')).toBeInTheDocument()
    })

    it('the open menu has no License or Document Sources item, even for a caller who may view one', () => {
      mockCan = () => true
      render(<DashboardLayout />)
      openUserMenu()
      expect(screen.getByText('AI Backends')).toBeInTheDocument()
      expect(screen.queryByText('License')).toBeNull()
      expect(screen.queryByText('Document Sources')).toBeNull()
    })
  })

  // A paid build adds pages of its own under a project (ADR-230). The open tree
  // knows the slot and nothing about what fills it.
  describe('project nav items an extension adds (ADR-230)', () => {
    const probe: UiExtension = {
      projectNavItems: [
        {
          path: '/extension-probe',
          label: 'Extension probe',
          icon: Shield,
          permission: ['knowledge', 'view'],
          beforePath: '/defects',
          relatedPages: { '/extension-queue': 'Extension queue' },
        },
      ],
    }

    function renderWith(extension: UiExtension) {
      render(
        <UiExtensionProvider value={extension}>
          <DashboardLayout />
        </UiExtensionProvider>,
      )
    }

    it("shows the item before its anchor in the project's navigation", () => {
      renderWith(probe)
      const link = screen.getByText('Extension probe').closest('a')
      expect(link?.getAttribute('href')).toBe('/projects/proj-99/extension-probe')
      const links = screen.getAllByRole('link').map((item) => item.textContent?.trim())
      const index = links.indexOf('Extension probe')
      expect(links.slice(index - 1, index + 2)).toEqual(['Knowledge review', 'Extension probe', 'Defects'])
    })

    it('hides the item from a caller without the grant it names', () => {
      mockCan = (resourceType, feature) =>
        !(resourceType === 'project_feature' && feature === 'knowledge')
      renderWith(probe)
      expect(screen.queryByText('Extension probe')).toBeNull()
    })

    it('names the page an extension adds in the breadcrumb trail', () => {
      mockPathname = '/projects/proj-99/extension-probe'
      renderWith(probe)
      const trail = screen.getByRole('navigation', { name: 'breadcrumb' })
      expect(trail.textContent).toContain('Extension probe')
    })

    it('selects the parent item and labels the related page without adding a sidebar link', () => {
      mockPathname = '/projects/proj-99/extension-queue/record'
      renderWith(probe)
      expect(screen.getByRole('link', { name: 'Extension probe' })).toHaveAttribute('aria-current', 'page')
      expect(screen.getByRole('navigation', { name: 'breadcrumb' })).toHaveTextContent('Extension queue')
      expect(screen.queryByRole('link', { name: 'Extension queue' })).toBeNull()
    })
  })

  describe('user-menu settings links (ADR-041 phase 5.1)', () => {
    it('shows every settings link the caller may view', () => {
      render(<DashboardLayout />)
      openUserMenu()
      expect(screen.getByText('Git Forges')).toBeInTheDocument()
      expect(screen.getByText('Developer VMs')).toBeInTheDocument()
      expect(screen.getByText('AI Backends')).toBeInTheDocument()
    })

    it('hides settings links the caller cannot view, keeps the profile', () => {
      mockCan = () => false
      render(<DashboardLayout />)
      openUserMenu()
      expect(screen.queryByText('Git Forges')).toBeNull()
      expect(screen.queryByText('Developer VMs')).toBeNull()
      expect(screen.queryByText('AI Backends')).toBeNull()
      expect(screen.queryByText('License')).toBeNull()
      expect(screen.queryByText('Users & Access')).toBeNull()
      // One's own profile — the password — is never refused (ADR-120); the keys are.
      expect(screen.getByText('Profile')).toBeInTheDocument()
      expect(screen.queryByText('Profile & API Keys')).toBeNull()
    })

    it('leads anyone to Editions: the page is static text and needs no grant (OC-D27)', () => {
      mockCan = () => false
      render(<DashboardLayout />)
      openUserMenu()
      fireEvent.click(screen.getByText('Editions'))
      expect(mockNavigate).toHaveBeenCalledWith('/settings/editions')
    })

    it('names the API keys in the profile entry for a holder of Profile · View', () => {
      mockCan = (resourceType, feature, action) =>
        resourceType === 'settings' && feature === 'profile' && action === 'view'
      render(<DashboardLayout />)
      openUserMenu()
      expect(screen.getByText('Profile & API Keys')).toBeInTheDocument()
    })

    it('opens each installation-wide page to a holder of its View grant', () => {
      mockCan = (resourceType, feature, action) =>
        resourceType === 'settings' && action === 'view' && feature === 'user_management'
      render(<DashboardLayout />)
      openUserMenu()
      expect(screen.getByText('Users & Access')).toBeInTheDocument()
      // Control: the platform-admin pages stay the platform admin's.
      expect(screen.queryByText('Branch Sweeps')).toBeNull()
    })

    it('opens Developer VMs to someone who may only enrol their own', () => {
      mockCan = (resourceType, feature, action) =>
        resourceType === 'settings' && feature === 'vms' && action === 'edit'
      render(<DashboardLayout />)
      openUserMenu()
      expect(screen.getByText('Developer VMs')).toBeInTheDocument()
    })

    it('shows only the settings area the caller is granted', () => {
      // can('settings', <feature>, 'view') — grant vms only.
      mockCan = (resourceType, feature) => resourceType === 'settings' && feature === 'vms'
      render(<DashboardLayout />)
      openUserMenu()
      expect(screen.getByText('Developer VMs')).toBeInTheDocument()
      expect(screen.queryByText('Git Forges')).toBeNull()
      expect(screen.queryByText('AI Backends')).toBeNull()
    })

    it('hides the Users & Access link from a plain member', () => {
      mockCan = (_rt, feature) => feature !== 'user_management'
      render(<DashboardLayout />)
      openUserMenu()
      expect(screen.queryByText('Users & Access')).toBeNull()
    })

    // A manager is answered by `can()` itself (its manager bypass), like every other grant.
    it('reveals Users & Access for a company manager', () => {
      mockIsCompanyManager = true
      mockCan = () => true
      render(<DashboardLayout />)
      openUserMenu()
      expect(screen.getByText('Users & Access')).toBeInTheDocument()
    })
  })

  describe('icon-only controls carry an accessible name', () => {
    // An icon-only button exposes no text, so a screen reader announces it as a
    // bare "button". Every one of them needs an explicit name.
    it('names the header controls', () => {
      render(<DashboardLayout />)
      expect(screen.getByRole('button', { name: 'Open navigation menu' })).toBeInTheDocument()
      expect(
        screen.getByRole('button', { name: 'Appearance and language settings' }),
      ).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Account menu' })).toBeInTheDocument()
    })

    it('names the sidebar collapse toggle for the state it will move to', () => {
      render(<DashboardLayout />)
      expect(screen.getByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument()
    })

    it('leaves no unnamed button behind', () => {
      render(<DashboardLayout />)
      const buttons = screen.getAllByRole('button')
      expect(buttons.length).toBeGreaterThan(3)
      const unnamed = buttons.filter(
        (b) => !(b.getAttribute('aria-label') ?? b.textContent ?? '').trim(),
      )
      expect(unnamed.map((b) => b.outerHTML)).toEqual([])
    })
  })
})

describe('DashboardLayout — a remembered project that is going away (ADR-180)', () => {
  const deleting = { kind: 'delete' as const, requested_at: null, requested_by: null, error: null }

  beforeEach(() => {
    mockPathname = '/'
    mockLastProjectId = 'proj-99'
    mockSetLastProjectId.mockReset()
    mockUseProjectReturn = { data: mockProject, isLoading: false, error: null }
  })

  it('drops it once its deletion is asked for', () => {
    mockUseProjectReturn = {
      data: { ...mockProject, purge: deleting }, isLoading: false, error: null,
    }
    render(<DashboardLayout />)
    expect(mockSetLastProjectId).toHaveBeenCalledWith(null)
  })

  it('drops it once it is gone', () => {
    mockUseProjectReturn = {
      data: undefined,
      isLoading: false,
      error: Object.assign(new Error('Project not found'), { response: { status: 404 } }),
    }
    render(<DashboardLayout />)
    expect(mockSetLastProjectId).toHaveBeenCalledWith(null)
  })

  it('keeps a remembered project that is not going away', () => {
    render(<DashboardLayout />)
    expect(mockSetLastProjectId).not.toHaveBeenCalledWith(null)
  })

  it('keeps a remembered project whose clear runs — it stays a project', () => {
    mockUseProjectReturn = {
      data: { ...mockProject, purge: { ...deleting, kind: 'clear' as const } },
      isLoading: false,
      error: null,
    }
    render(<DashboardLayout />)
    expect(mockSetLastProjectId).not.toHaveBeenCalledWith(null)
  })

  it('keeps the project in the URL: the reader is looking at it, and its notice says why', () => {
    mockPathname = '/projects/proj-99'
    mockUseProjectReturn = {
      data: { ...mockProject, purge: deleting }, isLoading: false, error: null,
    }
    render(<DashboardLayout />)
    expect(mockSetLastProjectId).not.toHaveBeenCalledWith(null)
  })
})

// Switching company is a change of lens (ADR-041): everything on screen is scoped to it. A project
// belongs to exactly one company, so a project of the one we left must not stay open — its lists
// come back empty and the next action lands in the wrong tenant.
describe('DashboardLayout — a project of the company we are not in', () => {
  beforeEach(() => {
    mockActiveCompanyId = 'company-b'
    mockSetLastProjectId.mockReset()
    mockNavigate.mockReset()
  })

  const inCompanyA = { ...mockProject, company_id: 'company-a' }

  it('leaves the project in the address for the project selection', () => {
    mockPathname = '/projects/proj-99/knowledge'
    mockUseProjectReturn = { data: inCompanyA, isLoading: false, error: null }
    render(<DashboardLayout />)
    expect(mockNavigate).toHaveBeenCalledWith('/', { replace: true })
  })

  it("drops a remembered project of that company from the sidebar", () => {
    mockPathname = '/'
    mockLastProjectId = 'proj-99'
    mockUseProjectReturn = { data: inCompanyA, isLoading: false, error: null }
    render(<DashboardLayout />)
    expect(mockSetLastProjectId).toHaveBeenCalledWith(null)
  })

  it("keeps a project of the company we are in", () => {
    mockPathname = '/projects/proj-99'
    mockUseProjectReturn = {
      data: { ...mockProject, company_id: 'company-b' },
      isLoading: false,
      error: null,
    }
    render(<DashboardLayout />)
    expect(mockNavigate).not.toHaveBeenCalled()
  })

  it('stays put while the project carries no company (unknown is not elsewhere)', () => {
    mockPathname = '/projects/proj-99'
    mockUseProjectReturn = { data: mockProject, isLoading: false, error: null }
    render(<DashboardLayout />)
    expect(mockNavigate).not.toHaveBeenCalled()
  })
})
