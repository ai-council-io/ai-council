import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import { useAuth } from '@/features/auth/hooks/use-auth'

/**
 * Multi-tenancy company context (ADR-041 phase 5.2). The header switcher lists the
 * companies the caller belongs to and lets them change the *active* company —
 * which re-mints the access token server-side. Because the entire data scope
 * (projects, permissions, telemetry…) is tenant-bound, a switch drops the whole
 * query cache so every view refetches under the new company.
 */

export interface CompanyView {
  id: string
  name: string
  slug: string
  is_company_manager: boolean
  member_status: string
}

export interface CompaniesResponse {
  companies: CompanyView[]
  active_company_id: string
}

// Stable empty reference — a fresh `[]` per render breaks memo equality and,
// with React 19's cached-snapshot check, can loop.
const EMPTY_COMPANIES: CompanyView[] = []

interface SwitchCompanyResult {
  access_token: string
  company_id: string
}

export function useCompanies() {
  const { isAuthenticated } = useAuth()
  return useQuery<CompaniesResponse>({
    queryKey: ['companies'],
    queryFn: async () => {
      const resp = await apiClient.get<CompaniesResponse>('/companies')
      return resp.data
    },
    enabled: isAuthenticated,
    staleTime: 60_000,
  })
}

/**
 * The active company as an empty list needs to describe itself.
 *
 * A company-scoped list that comes back empty is ambiguous: nothing exists, or
 * nothing exists *here*. Naming the scope removes the ambiguity, and `canSwitch`
 * says whether there is anywhere else to look — with a single membership the
 * scope is never in question, so pages keep their plain copy instead of
 * spending a line on a fact the user cannot act on.
 */
export function useActiveCompany(): { name: string; canSwitch: boolean } {
  const { data } = useCompanies()
  const companies = data?.companies ?? EMPTY_COMPANIES
  const active =
    companies.find((c) => c.id === data?.active_company_id) ?? companies[0]
  return {
    name: active?.name ?? '',
    canSwitch: companies.length > 1,
  }
}

export function useSwitchCompany() {
  const { setToken } = useAuth()
  const queryClient = useQueryClient()
  return useMutation<SwitchCompanyResult, Error, string>({
    mutationFn: async (companyId: string) => {
      const resp = await apiClient.post<SwitchCompanyResult>('/companies/switch', {
        company_id: companyId,
      })
      return resp.data
    },
    onSuccess: (data) => {
      // The re-minted token carries the new active company; apiClient reads it
      // from localStorage on every request, so subsequent fetches are scoped to
      // the new tenant. Invalidate everything so no stale tenant data lingers.
      setToken(data.access_token)
      void queryClient.invalidateQueries()
    },
  })
}
