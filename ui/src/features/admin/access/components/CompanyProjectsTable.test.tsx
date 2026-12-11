import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'

interface Proj { id: string; name: string; owner_id: string }
interface Member { user_id: string; email: string; name: string; status: string }

const projState: { projects: Proj[] } = { projects: [] }
const memberState: { members: Member[] } = { members: [] }

const reassignMutate = vi.fn(
  (
    _vars: { projectId: string; newOwnerId: string },
    opts?: { onSuccess?: () => void; onError?: (e: Error) => void },
  ) => {
    opts?.onSuccess?.()
  },
)

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))
vi.mock('../api/use-company-projects', () => ({
  useCompanyProjects: () => ({ data: { projects: projState.projects }, isLoading: false }),
}))
vi.mock('../api/use-reassign-project-owner', () => ({
  useReassignProjectOwner: () => ({ mutate: reassignMutate, isPending: false }),
}))
vi.mock('@/features/companies/api/use-company-members', () => ({
  useCompanyMembers: () => ({ data: { members: memberState.members } }),
}))
vi.mock('@/features/admin/roles/api/use-roles', () => ({
  useRoles: () => ({ data: { roles: [] } }),
}))
// MoveProjectDialog has its own test and pulls in several data hooks; stub it
// here so this table test stays focused on ownership rendering.
vi.mock('./MoveProjectDialog', () => ({ MoveProjectDialog: () => <span data-testid="move-project" /> }))

let mockIsPlatformAdmin = true
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({ isPlatformAdmin: mockIsPlatformAdmin }),
}))

import { CompanyProjectsTable } from './CompanyProjectsTable'
import type { CompanyAdministration } from '../lib/use-company-administration'
import { toast } from 'sonner'

const MANAGER: CompanyAdministration = { canView: true, canEdit: true, isManager: true }
const DELEGATE: CompanyAdministration = { canView: true, canEdit: true, isManager: false }
const VIEWER: CompanyAdministration = { canView: true, canEdit: false, isManager: false }

beforeEach(() => {
  mockIsPlatformAdmin = true
  projState.projects = []
  memberState.members = []
  reassignMutate.mockClear()
  vi.mocked(toast.success).mockClear()
})

describe('CompanyProjectsTable (M6 ownership)', () => {
  it('marks an ownerless project with a "Needs owner" badge', () => {
    projState.projects = [{ id: 'p-1', name: 'orphan', owner_id: '' }]
    render(<CompanyProjectsTable companyId="co-1" access={MANAGER} />)
    expect(screen.getByText('Needs owner')).toBeInTheDocument()
  })

  it('resolves an owner id to the member email', () => {
    projState.projects = [{ id: 'p-1', name: 'owned', owner_id: 'u-2' }]
    memberState.members = [
      { user_id: 'u-2', email: 'bob@example.com', name: 'Bob', status: 'active' },
    ]
    render(<CompanyProjectsTable companyId="co-1" access={MANAGER} />)
    expect(screen.getByText('bob@example.com')).toBeInTheDocument()
    expect(screen.queryByText('Needs owner')).toBeNull()
  })

  it('reassigns the owner through the picker → mutation', () => {
    projState.projects = [{ id: 'p-1', name: 'orphan', owner_id: '' }]
    memberState.members = [
      { user_id: 'u-2', email: 'bob@example.com', name: 'Bob', status: 'active' },
      { user_id: 'u-3', email: 'inactive@example.com', name: 'Ida', status: 'suspended' },
    ]
    render(<CompanyProjectsTable companyId="co-1" access={MANAGER} />)

    // Ownerless → the affordance reads "Assign owner".
    fireEvent.click(screen.getByRole('button', { name: /assign owner/i }))

    const dialog = screen.getByRole('dialog')
    const select = within(dialog).getByLabelText('New owner') as HTMLSelectElement
    // Suspended members are not offered as candidates.
    expect(within(select).queryByText(/inactive@example.com/)).toBeNull()

    fireEvent.change(select, { target: { value: 'u-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Reassign owner' }))

    expect(reassignMutate).toHaveBeenCalledTimes(1)
    expect(reassignMutate.mock.calls[0][0]).toEqual({
      projectId: 'p-1',
      newOwnerId: 'u-2',
    })
    expect(toast.success).toHaveBeenCalled()
  })
})

// ADR-120, mirroring the gateway: moving a project needs a manager of both companies, and
// reassigning its owner is a platform admin's. The open build creates no project role (OC-D22: every
// member sees every project of the company); a paid build's control is tested with it.
describe('CompanyProjectsTable controls by who is looking', () => {
  beforeEach(() => {
    mockIsPlatformAdmin = false
    projState.projects = [{ id: 'p-1', name: 'billing', owner_id: 'u-2' }]
  })

  const createRole = () => screen.queryByTitle('Create a role for this project')
  const reassign = () => screen.queryByTitle("Reassign this project's owner")
  const move = () => screen.queryByTestId('move-project')

  it('shows a viewer the projects and no control', () => {
    render(<CompanyProjectsTable companyId="co-1" access={VIEWER} />)
    expect(screen.getByText('billing')).toBeInTheDocument()
    expect([createRole(), move(), reassign()]).toEqual([null, null, null])
  })

  it('offers an editor no project role to create, and says nothing of one', () => {
    render(<CompanyProjectsTable companyId="co-1" access={DELEGATE} />)
    expect([createRole(), move(), reassign()]).toEqual([null, null, null])
    expect(screen.queryByText(/giving them a project role/)).toBeNull()
  })

  it('lets a manager move a project, and not reassign its owner', () => {
    render(<CompanyProjectsTable companyId="co-1" access={MANAGER} />)
    expect(move()).not.toBeNull()
    expect(reassign()).toBeNull()
  })

  it('lets a platform admin reassign the owner', () => {
    mockIsPlatformAdmin = true
    render(<CompanyProjectsTable companyId="co-1" access={MANAGER} />)
    expect(reassign()).not.toBeNull()
  })
})
