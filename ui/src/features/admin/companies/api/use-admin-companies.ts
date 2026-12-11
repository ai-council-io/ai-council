import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * The platform's list of companies (ADR-041 phase 6.1): a read of the gateway admin surface
 * (`/api/v1/admin/companies`), which is gated on the platform super-admin role. Unlike
 * `features/companies` (the caller's own memberships), this lists every tenant company.
 * Writing the list — creating, suspending, deleting a company — belongs to a build's extension
 * (`UiExtension.companyManagement`), which invalidates `adminCompaniesKey`.
 */

export interface CompanyAdminView {
  id: string
  name: string
  slug: string
  status: string // "active" | "suspended" | "deleted"
  created_by: string
  created_at: string | null
  updated_at: string | null
  // ADR-041 phase 8.2: filesystem root prefix (relative to /projects) this company's
  // members may browse for "Create Project from disk". Empty = no disk access.
  disk_root: string
}

interface CompanyListResponse {
  companies: CompanyAdminView[]
  total: number
}

export const adminCompaniesKey = ['admin', 'companies'] as const

export function useAdminCompanies(enabled = true) {
  return useQuery<CompanyListResponse>({
    queryKey: adminCompaniesKey,
    queryFn: async () => {
      const resp = await apiClient.get<CompanyListResponse>('/admin/companies')
      return resp.data
    },
    enabled,
    staleTime: 15_000,
  })
}
