import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { RequirePermission, RequireProjectFeature } from './RequirePermission'

// ---- Hook / router mocks ---------------------------------------------------

interface AuthShape {
  isAuthenticated: boolean
  isAdmin?: boolean
}
interface PermsShape {
  can: (resourceType: string, feature: string, action: string, scopeId?: string) => boolean
  isPlatformAdmin: boolean
  isCompanyManager: boolean
  isLoading: boolean
  userId?: string
  accessEnabled?: boolean
}
interface ProjectQueryShape {
  data: { id: string; owner_id: string | null } | undefined
  isLoading: boolean
}

let mockAuth: AuthShape = { isAuthenticated: true }
let mockPerms: PermsShape = {
  can: () => true,
  isPlatformAdmin: false,
  isCompanyManager: false,
  isLoading: false,
}
let mockParams: { id?: string } = { id: 'p-1' }
let mockProjectQuery: ProjectQueryShape = { data: undefined, isLoading: false }

vi.mock('@/features/auth/hooks/use-auth', () => ({
  useAuth: () => mockAuth,
}))

vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => mockPerms,
}))

// Navigate renders nothing visible in the app; stub it as a probe so we can
// assert "redirected, and to where" without a real router.
vi.mock('react-router', () => ({
  Navigate: ({ to, replace }: { to: string; replace?: boolean }) => (
    <div data-testid="navigate" data-to={to} data-replace={String(Boolean(replace))} />
  ),
  useParams: () => mockParams,
}))

vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => mockProjectQuery,
}))

// ---- Helpers ---------------------------------------------------------------

const PROTECTED = <div>protected content</div>

function expectRedirectedTo(to: string) {
  const nav = screen.getByTestId('navigate')
  expect(nav).toHaveAttribute('data-to', to)
  expect(nav).toHaveAttribute('data-replace', 'true')
  expect(screen.queryByText('protected content')).toBeNull()
}

function expectAllowed() {
  expect(screen.getByText('protected content')).toBeInTheDocument()
  expect(screen.queryByTestId('navigate')).toBeNull()
}

// ---- Tests -----------------------------------------------------------------

describe('RequirePermission (ADR-041 phase 5.1 route guard)', () => {
  beforeEach(() => {
    mockAuth = { isAuthenticated: true }
    mockPerms = {
      can: () => true,
      isPlatformAdmin: false,
      isCompanyManager: false,
      isLoading: false,
    }
  })

  it('bounces unauthenticated callers to the login gate (/)', () => {
    mockAuth = { isAuthenticated: false }
    render(<RequirePermission requireAdmin>{PROTECTED}</RequirePermission>)
    expectRedirectedTo('/')
  })

  it('holds (renders nothing) while the permission set is still loading', () => {
    mockPerms = { ...mockPerms, isLoading: true, isPlatformAdmin: true }
    render(<RequirePermission requireAdmin>{PROTECTED}</RequirePermission>)
    // Neither the page nor a redirect — a blank beat, so we never flash a
    // forbidden route nor redirect before the answer is known.
    expect(screen.queryByText('protected content')).toBeNull()
    expect(screen.queryByTestId('navigate')).toBeNull()
  })

  describe('requireAdmin (platform-global pages)', () => {
    it('renders children for a platform admin', () => {
      mockPerms = { ...mockPerms, isPlatformAdmin: true }
      render(<RequirePermission requireAdmin>{PROTECTED}</RequirePermission>)
      expectAllowed()
    })

    it('redirects a non-admin (a company manager is NOT enough)', () => {
      mockPerms = { ...mockPerms, isPlatformAdmin: false, isCompanyManager: true }
      render(<RequirePermission requireAdmin>{PROTECTED}</RequirePermission>)
      expectRedirectedTo('/')
    })
  })

  describe('feature gate (resourceType + feature + action)', () => {
    it('renders children and passes the exact tuple to can() when granted', () => {
      const can = vi.fn().mockReturnValue(true)
      mockPerms = { ...mockPerms, can }
      render(
        <RequirePermission
          resourceType="project_feature"
          feature="quality"
          action="view"
          scopeId="proj-7"
        >
          {PROTECTED}
        </RequirePermission>,
      )
      expectAllowed()
      expect(can).toHaveBeenCalledWith('project_feature', 'quality', 'view', 'proj-7')
    })

    it('defaults scopeId to "" when omitted', () => {
      const can = vi.fn().mockReturnValue(true)
      mockPerms = { ...mockPerms, can }
      render(
        <RequirePermission resourceType="settings" feature="vms" action="view">
          {PROTECTED}
        </RequirePermission>,
      )
      expect(can).toHaveBeenCalledWith('settings', 'vms', 'view', '')
    })

    it('redirects when can() denies', () => {
      mockPerms = { ...mockPerms, can: () => false }
      render(
        <RequirePermission resourceType="settings" feature="vms" action="view">
          {PROTECTED}
        </RequirePermission>,
      )
      expectRedirectedTo('/')
    })

    it('redirects (never calls can) when the gate tuple is incomplete', () => {
      const can = vi.fn().mockReturnValue(true)
      mockPerms = { ...mockPerms, can }
      // feature + action present but no resourceType → guard short-circuits.
      render(
        <RequirePermission feature="vms" action="view">
          {PROTECTED}
        </RequirePermission>,
      )
      expectRedirectedTo('/')
      expect(can).not.toHaveBeenCalled()
    })
  })
})

// ADR-120. The server lets a project's owner do everything on it without a role
// (`permission_cache.check`); a guard that asked `can()` alone bounced the owner
// off their own project's settings and chat.
describe('RequireProjectFeature', () => {
  beforeEach(() => {
    mockAuth = { isAuthenticated: true, isAdmin: false }
    mockParams = { id: 'p-1' }
    mockProjectQuery = { data: { id: 'p-1', owner_id: 'someone-else' }, isLoading: false }
    mockPerms = {
      can: () => false,
      isPlatformAdmin: false,
      isCompanyManager: false,
      isLoading: false,
      userId: 'user-1',
      accessEnabled: true,
    }
  })

  function renderGuard(action?: string) {
    render(
      <RequireProjectFeature feature="chat" action={action}>
        {PROTECTED}
      </RequireProjectFeature>,
    )
  }

  it('lets the owner in without any grant', () => {
    mockProjectQuery = { data: { id: 'p-1', owner_id: 'user-1' }, isLoading: false }
    renderGuard('edit')
    expectAllowed()
  })

  it('sends a member without the grant back to the project page', () => {
    renderGuard()
    expectRedirectedTo('/projects/p-1')
  })

  it('asks the lattice for this project, this feature and this action', () => {
    const can = vi.fn(() => true)
    mockPerms.can = can
    renderGuard('edit')
    expectAllowed()
    expect(can).toHaveBeenCalledWith('project_feature', 'chat', 'edit', 'p-1')
  })

  it('defaults the action to view', () => {
    const can = vi.fn(() => true)
    mockPerms.can = can
    renderGuard()
    expect(can).toHaveBeenCalledWith('project_feature', 'chat', 'view', 'p-1')
  })

  // A grant needs no project payload; only a refusal must wait to learn whether
  // the caller owns the project.
  it('does not wait for the project when the grant already answers', () => {
    mockProjectQuery = { data: undefined, isLoading: true }
    mockPerms.can = () => true
    renderGuard()
    expectAllowed()
  })

  it('holds a refusal while the project is still loading', () => {
    mockProjectQuery = { data: undefined, isLoading: true }
    const { container } = render(
      <RequireProjectFeature feature="chat">{PROTECTED}</RequireProjectFeature>,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('falls back to the grants alone when the project cannot be read', () => {
    mockProjectQuery = { data: undefined, isLoading: false }
    renderGuard()
    expectRedirectedTo('/projects/p-1')
  })

  it('refuses a frozen owner, as the server does', () => {
    mockProjectQuery = { data: { id: 'p-1', owner_id: 'user-1' }, isLoading: false }
    mockPerms.accessEnabled = false
    renderGuard()
    expectRedirectedTo('/projects/p-1')
  })

  it('bounces an unauthenticated caller to the login gate', () => {
    mockAuth = { isAuthenticated: false }
    renderGuard()
    expectRedirectedTo('/')
  })
})
