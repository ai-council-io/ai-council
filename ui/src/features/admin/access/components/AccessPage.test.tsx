import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import type { CompanyAdministration } from '../lib/use-company-administration'

let mockAdministration: Record<string, CompanyAdministration> = {}
let mockIsPlatformAdmin = false
const mockCompanies = {
  companies: [
    { id: 'c-1', name: 'Acme', slug: 'acme', is_company_manager: false, member_status: 'active' },
    { id: 'c-2', name: 'Globex', slug: 'globex', is_company_manager: true, member_status: 'active' },
    { id: 'c-3', name: 'Initech', slug: 'initech', is_company_manager: false, member_status: 'active' },
  ],
  active_company_id: 'c-1',
}
const NONE: CompanyAdministration = { canView: false, canEdit: false, isManager: false }
const DEFAULT_COMPANY = { id: '00000000-0000-0000-0000-000000000001', name: 'Default Company', slug: '', status: 'active' }
let mockAdminCompanies: { companies: (typeof DEFAULT_COMPANY)[]; total: number } | undefined

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => ({ isPlatformAdmin: mockIsPlatformAdmin }),
}))
vi.mock('../lib/use-company-administration', () => ({
  useCompanyAdministration: () => (id: string) => mockAdministration[id] ?? NONE,
}))
vi.mock('@/features/companies/api/use-companies', () => ({
  useCompanies: () => ({ data: mockCompanies, isLoading: false }),
  useSwitchCompany: () => ({ mutate: vi.fn(), isPending: false }),
}))
vi.mock('@/features/admin/companies/api/use-admin-companies', () => ({
  useAdminCompanies: () => ({ data: mockAdminCompanies, isLoading: false }),
}))
vi.mock('./CompanyUsersTable', () => ({
  CompanyUsersTable: ({ companyId, access }: { companyId: string; access: CompanyAdministration }) => (
    <div data-testid={`users-${companyId}`} data-can-edit={String(access.canEdit)} />
  ),
}))
vi.mock('./CompanyProjectsTable', () => ({ CompanyProjectsTable: () => null }))
vi.mock('./RolesManagerDialog', () => ({
  RolesManagerDialog: ({ canEdit }: { canEdit: boolean }) => (
    <span data-testid="roles" data-can-edit={String(canEdit)} />
  ),
}))

import AccessPage from './AccessPage'

// ADR-120. The page lists the companies whose members the caller may READ — which is no longer
// "the ones they manage": a `User Management` grant in the active company opens it too.
describe('AccessPage', () => {
  beforeEach(() => {
    mockIsPlatformAdmin = false
    mockAdministration = {}
    mockAdminCompanies = undefined
  })

  it('lists a company the caller holds the grant in, read-only with a note naming the edit grant', () => {
    mockAdministration = { 'c-1': { canView: true, canEdit: false, isManager: false } }
    render(<AccessPage />)
    expect(screen.getByText('Acme')).toBeInTheDocument()
    expect(screen.queryByText('Initech')).toBeNull()
    fireEvent.click(screen.getByText('Acme'))
    expect(screen.getByTestId('users-c-1').dataset.canEdit).toBe('false')
    expect(screen.getByTestId('roles').dataset.canEdit).toBe('false')
    expect(screen.getByRole('note')).toHaveTextContent('User Management · Edit')
  })

  it('lists the companies the caller manages, with the controls', () => {
    mockAdministration = { 'c-2': { canView: true, canEdit: true, isManager: true } }
    render(<AccessPage />)
    fireEvent.click(screen.getByText('Globex'))
    expect(screen.getByTestId('users-c-2').dataset.canEdit).toBe('true')
    expect(screen.queryByRole('note')).toBeNull()
    expect(screen.queryByText('Acme')).toBeNull()
  })

  it('tells a member who administers nothing so', () => {
    render(<AccessPage />)
    expect(screen.getByText(/do not administer any company/i)).toBeInTheDocument()
  })

  // OC-5.3: the open build has the one company it was set up with. A platform admin sees it and
  // administers its users and roles; nothing offers to create, suspend or delete a company.
  it('offers a platform admin no way to create, suspend or delete a company', () => {
    mockIsPlatformAdmin = true
    mockAdminCompanies = { companies: [DEFAULT_COMPANY], total: 1 }
    render(<AccessPage />)
    expect(screen.getByText('Default Company')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^company$/i })).toBeNull()
    expect(screen.queryByTitle('Company actions')).toBeNull()
    expect(screen.getByText('Every company, its users and their roles.')).toBeInTheDocument()
  })

  // OC-10.2: where the paid build puts "+ Company", the open build says once that several
  // companies come with Enterprise — to whoever that button would be for.
  it('tells a platform admin once that several companies come with AI Council Enterprise', () => {
    mockIsPlatformAdmin = true
    mockAdminCompanies = { companies: [DEFAULT_COMPANY], total: 1 }
    render(<AccessPage />)
    expect(screen.getAllByText(/Available in AI Council Enterprise: Several companies\./)).toHaveLength(1)
  })

  it('says nothing about several companies to a company manager, who could not create one anyway', () => {
    mockAdministration = { 'c-2': { canView: true, canEdit: true, isManager: true } }
    render(<AccessPage />)
    expect(screen.getByText('Globex')).toBeInTheDocument()
    expect(screen.queryByText(/AI Council Enterprise/)).toBeNull()
  })

  it('does not tell a platform admin with no companies to create one', () => {
    mockIsPlatformAdmin = true
    mockAdminCompanies = { companies: [], total: 0 }
    render(<AccessPage />)
    expect(screen.getByText('No companies yet.')).toBeInTheDocument()
    expect(screen.queryByText(/create one/i)).toBeNull()
  })
})
