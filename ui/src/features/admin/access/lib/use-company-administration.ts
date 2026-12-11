import { useCallback } from 'react'
import { usePermissions } from '@/features/auth/hooks/use-permissions'
import { useCompanies } from '@/features/companies/api/use-companies'

/** What the caller may do administering one company. */
export interface CompanyAdministration {
  /** Read its members, roles and permission matrix (`User Management · View`). */
  canView: boolean
  /** Add, suspend, remove and re-key members; build roles and assign them (`… · Edit`). */
  canEdit: boolean
  /** Appoint managers, act on a manager, move projects out — kept with managers. */
  isManager: boolean
}

/**
 * The client mirror of the gateway's `enforce_user_management` and
 * `manages_company` (ADR-120): who may read, change, or manage a company's
 * membership. Returns a function of the company, so one hook answers a list of
 * companies as well as one page.
 *
 * WHAT IT CANNOT KNOW. Grants are loaded for the ACTIVE company only
 * (`/auth/me/permissions`), while the server reads them in the TARGET company. In
 * any other company it has the manager flag and nothing else, so a
 * `User Management` grant held there shows nothing until the caller enters that
 * company — it errs toward hiding, never toward a control the server refuses. It
 * cannot see a suspended COMPANY outside the active one either: `GET /companies`
 * carries the membership's status, not the company's.
 *
 * This decides what to SHOW; the server enforces every action.
 */
export function useCompanyAdministration(): (companyId: string) => CompanyAdministration {
  const { isPlatformAdmin, isCompanyManager, can } = usePermissions()
  const { data } = useCompanies()
  return useCallback(
    (companyId: string) => {
      if (isPlatformAdmin) return { canView: true, canEdit: true, isManager: true }
      if (companyId && companyId === data?.active_company_id) {
        return {
          canView: can('settings', 'user_management', 'view'),
          canEdit: can('settings', 'user_management', 'edit'),
          isManager: isCompanyManager,
        }
      }
      const membership = data?.companies.find((c) => c.id === companyId)
      const manages = Boolean(
        membership?.is_company_manager && membership.member_status === 'active',
      )
      return { canView: manages, canEdit: manages, isManager: manages }
    },
    [isPlatformAdmin, isCompanyManager, can, data],
  )
}
