import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { useCompanyAdministration } from './use-company-administration'

type Can = (rt: string, feature: string, action: string, scopeId?: string) => boolean

let mockPerms: { isPlatformAdmin: boolean; isCompanyManager: boolean; can: Can }
let mockCompanies: {
  companies: { id: string; is_company_manager: boolean; member_status: string }[]
  active_company_id: string
}

vi.mock('@/features/auth/hooks/use-permissions', () => ({
  usePermissions: () => mockPerms,
}))

vi.mock('@/features/companies/api/use-companies', () => ({
  useCompanies: () => ({ data: mockCompanies }),
}))

const grants = (...held: string[]): Can => (rt, feature, action) =>
  held.includes(`${rt}:${feature}:${action}`)

// ADR-120. The client mirror of `enforce_user_management` / `enforce_company_manager`.
describe('useCompanyAdministration', () => {
  beforeEach(() => {
    mockPerms = { isPlatformAdmin: false, isCompanyManager: false, can: grants() }
    mockCompanies = {
      companies: [
        { id: 'c-1', is_company_manager: false, member_status: 'active' },
        { id: 'c-2', is_company_manager: true, member_status: 'active' },
        { id: 'c-3', is_company_manager: true, member_status: 'suspended' },
      ],
      active_company_id: 'c-1',
    }
  })

  function access(companyId: string) {
    const { result } = renderHook(() => useCompanyAdministration())
    return result.current(companyId)
  }

  it('gives a platform admin everything, anywhere', () => {
    mockPerms.isPlatformAdmin = true
    expect(access('c-9')).toEqual({ canView: true, canEdit: true, isManager: true })
  })

  it('reads the grant in the active company: view reads, edit changes', () => {
    mockPerms.can = grants('settings:user_management:view')
    expect(access('c-1')).toEqual({ canView: true, canEdit: false, isManager: false })
    mockPerms.can = grants('settings:user_management:view', 'settings:user_management:edit')
    expect(access('c-1')).toEqual({ canView: true, canEdit: true, isManager: false })
  })

  it('takes the manager of the active company from the permission set', () => {
    mockPerms = { isPlatformAdmin: false, isCompanyManager: true, can: () => true }
    expect(access('c-1')).toEqual({ canView: true, canEdit: true, isManager: true })
  })

  it('knows only the manager flag in a company that is not active', () => {
    // A grant held in the ACTIVE company does not count elsewhere (the server reads the target's).
    mockPerms.can = grants('settings:user_management:view', 'settings:user_management:edit')
    expect(access('c-2')).toEqual({ canView: true, canEdit: true, isManager: true })
    expect(access('c-4')).toEqual({ canView: false, canEdit: false, isManager: false })
  })

  it('gives a suspended manager nothing, as the server does', () => {
    expect(access('c-3')).toEqual({ canView: false, canEdit: false, isManager: false })
  })
})
