import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * Reassign a project onto a new owner (M6). Platform-admin only. The owner
 * drives background sweeps — analysis and commit-poll clone run under the
 * owner's per-user forge credentials — so an ownerless project silently stops
 * updating. This hands it to an active user.
 *
 * Invalidates the company-projects query so the owner column and the
 * "needs owner" markers refresh in place, no navigation needed.
 */
export interface ReassignOwnerVars {
  projectId: string
  newOwnerId: string
}

export function useReassignProjectOwner(companyId: string) {
  const qc = useQueryClient()
  return useMutation<unknown, Error, ReassignOwnerVars>({
    mutationFn: async ({ projectId, newOwnerId }) => {
      const resp = await apiClient.post(`/projects/${projectId}/owner`, {
        new_owner_id: newOwnerId,
      })
      return resp.data
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['companies', companyId, 'projects'] })
    },
  })
}
