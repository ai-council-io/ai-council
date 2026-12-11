import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import type { ReactNode } from 'react'

interface Proj { id: string; name: string; owner_id: string }
interface Member {
  user_id: string
  email: string
  name: string
  is_company_manager: boolean
  status: string
  roles: { id: string; name: string }[]
}

const projState: { projects: Proj[] } = { projects: [] }
const memberState: { members: Member[] } = { members: [] }

// The status + remove mutations both call their onSuccess synchronously, so the
// warning branch (warnIfOwnsProjects) runs in-line — exactly how the sibling
// CompanyProjectsTable test drives its reassign mutation.
const updateMutate = vi.fn(
  (_vars: unknown, opts?: { onSuccess?: () => void }) => opts?.onSuccess?.(),
)
const removeMutate = vi.fn(
  (_userId: string, opts?: { onSuccess?: () => void }) => opts?.onSuccess?.(),
)

vi.mock('react-router', () => ({
  Link: ({ children, ...props }: { children: ReactNode }) => (
    <a {...props}>{children}</a>
  ),
}))
vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))
vi.mock('../api/use-company-projects', () => ({
  useCompanyProjects: () => ({ data: { projects: projState.projects }, isLoading: false }),
}))
vi.mock('@/features/companies/api/use-company-members', () => ({
  useCompanyMembers: () => ({ data: { members: memberState.members }, isLoading: false }),
  useUpdateMember: () => ({ mutate: updateMutate, isPending: false }),
  useRemoveMember: () => ({ mutate: removeMutate, isPending: false }),
}))
vi.mock('@/features/admin/roles/api/use-roles', () => ({
  useRoles: () => ({ data: { roles: [] } }),
}))
vi.mock('./AddUserDialog', () => ({
  AddUserDialog: ({ canAppointManager }: { canAppointManager: boolean }) => (
    <div data-testid="add-user" data-can-appoint-manager={String(canAppointManager)} />
  ),
}))
vi.mock('./UserRoleChips', () => ({
  UserRoleChips: ({ editable }: { editable: boolean }) => (
    <span data-testid="role-chips" data-editable={String(editable)} />
  ),
}))
vi.mock('@/components/ui/confirm-dialog', () => ({
  ConfirmDialog: ({
    open,
    onConfirm,
    confirmLabel,
  }: {
    open: boolean
    onConfirm: () => void
    confirmLabel?: string
  }) =>
    open ? (
      <button type="button" onClick={onConfirm}>{confirmLabel ?? 'Confirm'}</button>
    ) : null,
}))

import { CompanyUsersTable } from './CompanyUsersTable'
import type { CompanyAdministration } from '../lib/use-company-administration'
import { toast } from 'sonner'

const MANAGER: CompanyAdministration = { canView: true, canEdit: true, isManager: true }
const DELEGATE: CompanyAdministration = { canView: true, canEdit: true, isManager: false }
const VIEWER: CompanyAdministration = { canView: true, canEdit: false, isManager: false }

function member(overrides: Partial<Member> = {}): Member {
  return {
    user_id: 'u-1',
    email: 'alice@example.com',
    name: 'Alice',
    is_company_manager: false,
    status: 'active',
    roles: [],
    ...overrides,
  }
}

beforeEach(() => {
  projState.projects = []
  memberState.members = []
  updateMutate.mockClear()
  removeMutate.mockClear()
  vi.mocked(toast.warning).mockClear()
})

describe('CompanyUsersTable deactivation warning (M6)', () => {
  it('warns when suspending a user who owns projects', () => {
    memberState.members = [member()]
    projState.projects = [
      { id: 'p-1', name: 'a', owner_id: 'u-1' },
      { id: 'p-2', name: 'b', owner_id: 'u-1' },
    ]
    render(<CompanyUsersTable companyId="co-1" access={MANAGER} />)

    fireEvent.click(screen.getByTitle('Suspend in this company'))

    expect(updateMutate).toHaveBeenCalledTimes(1)
    expect(toast.warning).toHaveBeenCalledWith(
      expect.stringContaining('2 projects still owned by this user need a new owner'),
    )
  })

  it('does not warn when suspending a user who owns no projects', () => {
    memberState.members = [member()]
    projState.projects = [{ id: 'p-1', name: 'a', owner_id: 'someone-else' }]
    render(<CompanyUsersTable companyId="co-1" access={MANAGER} />)

    fireEvent.click(screen.getByTitle('Suspend in this company'))

    expect(updateMutate).toHaveBeenCalledTimes(1)
    expect(toast.warning).not.toHaveBeenCalled()
  })

  it('does not warn when activating (re-enabling) an owner', () => {
    // Reactivation restores access — nothing goes ownerless — so no warning,
    // even though this user owns projects.
    memberState.members = [member({ status: 'suspended' })]
    projState.projects = [{ id: 'p-1', name: 'a', owner_id: 'u-1' }]
    render(<CompanyUsersTable companyId="co-1" access={MANAGER} />)

    fireEvent.click(screen.getByTitle('Activate in this company'))

    expect(updateMutate).toHaveBeenCalledTimes(1)
    expect(toast.warning).not.toHaveBeenCalled()
  })

  it('warns when removing a user who owns a project', () => {
    memberState.members = [member()]
    projState.projects = [{ id: 'p-1', name: 'a', owner_id: 'u-1' }]
    render(<CompanyUsersTable companyId="co-1" access={MANAGER} />)

    fireEvent.click(screen.getByTitle('Remove from company'))
    // The mocked ConfirmDialog surfaces the confirm action inline.
    fireEvent.click(screen.getByText('Remove'))

    expect(removeMutate).toHaveBeenCalledTimes(1)
    expect(toast.warning).toHaveBeenCalledWith(
      expect.stringContaining('1 project still owned by this user need a new owner'),
    )
  })
})

// ADR-120. What each kind of administrator is shown, mirroring the gateway: `User Management ·
// View` reads, `· Edit` administers members, and managers stay with managers.
describe('CompanyUsersTable controls by who is looking', () => {
  const plain = member({ user_id: 'u-1', email: 'alice@example.com' })
  const boss = member({ user_id: 'u-2', email: 'bob@example.com', is_company_manager: true })

  function row(email: string): HTMLElement {
    return screen.getByText(email).closest('tr') as HTMLElement
  }

  it('shows a viewer the members and no control at all', () => {
    memberState.members = [plain, boss]
    render(<CompanyUsersTable companyId="co-1" access={VIEWER} />)
    expect(screen.queryByTestId('add-user')).toBeNull()
    expect(screen.queryByTitle('Suspend in this company')).toBeNull()
    expect(screen.queryByTitle('Remove from company')).toBeNull()
    expect(screen.queryByTitle('Toggle Manager')).toBeNull()
    expect(screen.getAllByTestId('role-chips').map((c) => c.dataset.editable)).toEqual(['false', 'false'])
    // Control: the members themselves are there.
    expect(row('bob@example.com')).toHaveTextContent('Manager')
  })

  it('lets a delegate administer members, and not act on a manager', () => {
    memberState.members = [plain, boss]
    render(<CompanyUsersTable companyId="co-1" access={DELEGATE} />)
    expect(screen.getByTestId('add-user').dataset.canAppointManager).toBe('false')
    expect(row('alice@example.com').querySelector('[title="Suspend in this company"]')).not.toBeNull()
    expect(row('alice@example.com').querySelector('[title="Remove from company"]')).not.toBeNull()
    expect(row('bob@example.com').querySelector('[title="Suspend in this company"]')).toBeNull()
    expect(row('bob@example.com').querySelector('[title="Remove from company"]')).toBeNull()
    expect(screen.queryByTitle('Toggle Manager')).toBeNull()
    expect(screen.getAllByTestId('role-chips').map((c) => c.dataset.editable)).toEqual(['true', 'true'])
  })

  it('lets a manager act on everyone, managers included, and appoint them', () => {
    memberState.members = [plain, boss]
    render(<CompanyUsersTable companyId="co-1" access={MANAGER} />)
    expect(screen.getByTestId('add-user').dataset.canAppointManager).toBe('true')
    expect(row('bob@example.com').querySelector('[title="Remove from company"]')).not.toBeNull()
    expect(screen.getAllByTitle('Toggle Manager')).toHaveLength(2)
  })
})
