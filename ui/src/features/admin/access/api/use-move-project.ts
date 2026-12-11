import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

/**
 * Move a project to another company/tenant (ADR-041). Authorized for a platform
 * admin or a Company Manager of BOTH the source and target companies.
 *
 * The project's owner must end up an active member of the target company:
 * either pick a ``new_owner_id`` who is a target-company member, or set
 * ``add_owner_to_target`` to add the resulting owner as part of the move.
 *
 * On success we refresh BOTH companies' project tables (the project leaves the
 * source and appears in the target) and the target's member list (in case the
 * owner was just added).
 */
export interface MoveProjectVars {
  projectId: string
  targetCompanyId: string
  newOwnerId?: string
  addOwnerToTarget?: boolean
}

export function useMoveProject(sourceCompanyId: string) {
  const qc = useQueryClient()
  return useMutation<unknown, Error, MoveProjectVars>({
    mutationFn: async ({ projectId, targetCompanyId, newOwnerId, addOwnerToTarget }) => {
      const resp = await apiClient.post(`/projects/${projectId}/move`, {
        target_company_id: targetCompanyId,
        new_owner_id: newOwnerId ?? '',
        add_owner_to_target: addOwnerToTarget ?? false,
      })
      return resp.data
    },
    onSuccess: (_data, vars) => {
      void qc.invalidateQueries({ queryKey: ['companies', sourceCompanyId, 'projects'] })
      void qc.invalidateQueries({ queryKey: ['companies', vars.targetCompanyId, 'projects'] })
      void qc.invalidateQueries({ queryKey: ['companies', vars.targetCompanyId, 'members'] })
    },
  })
}
