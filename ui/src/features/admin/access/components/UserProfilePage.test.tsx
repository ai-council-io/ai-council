import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import type { CompanyAdministration } from '../lib/use-company-administration'

let mockAccess: CompanyAdministration
let mockMember: { user_id: string; email: string; name: string; is_company_manager: boolean; status: string; roles: [] }

vi.mock('react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a>{children}</a>,
  useParams: () => ({ userId: 'u-2' }),
  useSearchParams: () => [new URLSearchParams('company_id=co-1')],
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({ isPlatformAdmin: false }),
}))
vi.mock('@/features/companies/api/use-companies', () => ({
  useCompanies: () => ({ data: { companies: [], active_company_id: 'co-1' } }),
}))
vi.mock('@/features/companies/api/use-company-members', () => ({
  useCompanyMembers: () => ({ data: { members: [mockMember] }, isLoading: false }),
  useSetMemberPassword: () => ({ mutate: vi.fn(), isPending: false }),
  useUpdateMember: () => ({ mutate: vi.fn(), isPending: false }),
}))
vi.mock('@/features/admin/roles/api/use-roles', () => ({
  useRoles: () => ({ data: { roles: [] } }),
}))
vi.mock('../api/use-admin-user', () => ({
  useAdminUser: () => ({ data: undefined }),
  useUpdateAdminUser: () => ({ mutate: vi.fn(), isPending: false }),
}))
vi.mock('../lib/use-company-administration', () => ({
  useCompanyAdministration: () => () => mockAccess,
}))
vi.mock('./UserRoleChips', () => ({
  UserRoleChips: ({ editable }: { editable: boolean }) => (
    <span data-testid="role-chips" data-editable={String(editable)} />
  ),
}))
// The card's own behaviour is `MemberContextDeliveryCard.test.tsx`; here, what the page hands it.
vi.mock('./MemberContextDeliveryCard', () => ({
  MemberContextDeliveryCard: (props: {
    canView: boolean; canEdit: boolean; targetIsManagerOutOfReach: boolean; userId: string
  }) => (
    <span
      data-testid="context-delivery"
      data-view={String(props.canView)}
      data-edit={String(props.canEdit)}
      data-manager-out-of-reach={String(props.targetIsManagerOutOfReach)}
      data-user={props.userId}
    />
  ),
}))

import UserProfilePage from './UserProfilePage'

const reset = () => screen.queryByRole('button', { name: 'Reset password' })
const suspend = () => screen.queryByRole('button', { name: /Suspend/ })

// ADR-120, mirroring the gateway: `User Management · Edit` acts on members, a manager is acted on
// only by a manager.
describe('UserProfilePage actions by who is looking', () => {
  beforeEach(() => {
    mockMember = { user_id: 'u-2', email: 'bob@example.com', name: 'Bob', is_company_manager: false, status: 'active', roles: [] }
  })

  it('shows a reader the member and no action, saying which grant acts', () => {
    mockAccess = { canView: true, canEdit: false, isManager: false }
    render(<UserProfilePage />)
    expect(screen.getAllByText('bob@example.com').length).toBeGreaterThan(0)
    expect([reset(), suspend()]).toEqual([null, null])
    expect(screen.getByTestId('role-chips').dataset.editable).toBe('false')
    expect(screen.getByRole('note')).toHaveTextContent('User Management · Edit')
    expect(screen.queryByText('Access')).toBeNull() // no empty action card left behind
  })

  it('lets a delegate reset and suspend a plain member', () => {
    mockAccess = { canView: true, canEdit: true, isManager: false }
    render(<UserProfilePage />)
    expect(reset()).not.toBeNull()
    expect(suspend()).not.toBeNull()
    expect(screen.queryByRole('note')).toBeNull()
  })

  it('keeps a delegate off a manager', () => {
    mockAccess = { canView: true, canEdit: true, isManager: false }
    mockMember = { ...mockMember, is_company_manager: true }
    render(<UserProfilePage />)
    expect([reset(), suspend()]).toEqual([null, null])
    expect(screen.getByRole('note')).toHaveTextContent(/company manager/i)
  })

  it('lets a manager act on a manager', () => {
    mockAccess = { canView: true, canEdit: true, isManager: true }
    mockMember = { ...mockMember, is_company_manager: true }
    render(<UserProfilePage />)
    expect(reset()).not.toBeNull()
    expect(suspend()).not.toBeNull()
  })
})

// ADR-149: the member's context-delivery limits follow the same rule as every action on a member.
describe('UserProfilePage context-delivery limits', () => {
  beforeEach(() => {
    mockMember = { user_id: 'u-2', email: 'bob@example.com', name: 'Bob', is_company_manager: false, status: 'active', roles: [] }
  })

  it('hands a reader the limits to read and an editor the limits to change', () => {
    mockAccess = { canView: true, canEdit: false, isManager: false }
    const { unmount } = render(<UserProfilePage />)
    const card = screen.getByTestId('context-delivery')
    expect([card.dataset.view, card.dataset.edit, card.dataset.user]).toEqual(['true', 'false', 'u-2'])
    unmount()

    mockAccess = { canView: true, canEdit: true, isManager: false }
    render(<UserProfilePage />)
    expect(screen.getByTestId('context-delivery').dataset.edit).toBe('true')
  })

  it("keeps a manager's limits with managers", () => {
    mockMember = { ...mockMember, is_company_manager: true }
    mockAccess = { canView: true, canEdit: true, isManager: false }
    const { unmount } = render(<UserProfilePage />)
    expect(screen.getByTestId('context-delivery').dataset.managerOutOfReach).toBe('true')
    unmount()

    mockAccess = { canView: true, canEdit: true, isManager: true }
    render(<UserProfilePage />)
    expect(screen.getByTestId('context-delivery').dataset.managerOutOfReach).toBe('false')
  })
})
