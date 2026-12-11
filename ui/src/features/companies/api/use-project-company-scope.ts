import { useEffect } from 'react'
import { useNavigate } from 'react-router'
import { useCompanies } from './use-companies'

/**
 * The active company is the lens every screen reads through (ADR-041): the project list, the
 * knowledge, the VMs, the grants. A project belongs to exactly one company, so switching the lens
 * while a project of the previous company is open leaves the reader somewhere the new company
 * cannot see — its lists come back empty and the next action runs under the wrong tenant. The
 * switch is the moment to end that view, not the first failed read afterwards.
 *
 * `true` means the project belongs to another company. When the project is in the ADDRESS the hook
 * also leaves the address — for the project selection, with `replace`, so Back does not walk into
 * the company we just left. The caller uses the return value for the other place a project is
 * held: the remembered sidebar context, which has no address of its own.
 *
 * Absence on either side is "unknown", never "elsewhere": a project row written before ADR-121's
 * backfill carries no company, and the companies query is quiet for a beat after the app mounts.
 * Neither may move the reader.
 */
export function useProjectCompanyScope(
  projectId: string | undefined,
  projectCompanyId: string | null | undefined,
): boolean {
  const { data } = useCompanies()
  const navigate = useNavigate()
  const outside = isOutsideActiveCompany(projectCompanyId, data?.active_company_id)
  useEffect(() => {
    if (projectId && outside) navigate('/', { replace: true })
  }, [projectId, outside, navigate])
  return outside
}

/** Whether `projectCompanyId` names a company other than the caller's active one. */
export function isOutsideActiveCompany(
  projectCompanyId: string | null | undefined,
  activeCompanyId: string | null | undefined,
): boolean {
  if (!projectCompanyId || !activeCompanyId) return false
  return projectCompanyId !== activeCompanyId
}
