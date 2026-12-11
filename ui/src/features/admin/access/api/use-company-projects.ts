import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * A company's projects for the Access-screen projects table (ADR-041 phase 6.2).
 * Gated on platform admin / Company Manager — this is the manager view of every
 * project in the company (to attach roles to it), independent of the caller's
 * own per-project visibility.
 */

export interface CompanyProject {
  id: string
  name: string
  owner_id: string
}

interface CompanyProjectsResponse {
  projects: CompanyProject[]
}

export function useCompanyProjects(companyId: string, enabled = true) {
  return useQuery<CompanyProjectsResponse>({
    queryKey: ['companies', companyId, 'projects'],
    queryFn: async () => {
      const resp = await apiClient.get<CompanyProjectsResponse>(
        `/companies/${companyId}/projects`,
      )
      return resp.data
    },
    enabled: Boolean(companyId) && enabled,
    staleTime: 15_000,
  })
}
