import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { FriendlyProjectListResponse } from '@/types/api'

// Friendly projects: a symmetric link letting this project's AI Chat read the
// friend's code and knowledge base. The gateway stores one canonical row and
// filters the list per caller, so the friend's page shows this project back
// with no extra write — which is why every mutation invalidates BOTH sides'
// friend lists, not just the current project's.

export function useFriendlyProjects(projectId: string | undefined) {
  return useQuery({
    queryKey: ['project-friends', projectId],
    queryFn: async () => {
      const { data } = await apiClient.get<FriendlyProjectListResponse>(
        `/projects/${projectId}/friends`,
      )
      return data
    },
    enabled: !!projectId,
  })
}

/** Invalidate both endpoints of the symmetric relation plus the project list. */
function invalidateBothSides(
  queryClient: ReturnType<typeof useQueryClient>,
  projectId: string,
  friendProjectId: string,
) {
  void queryClient.invalidateQueries({
    queryKey: ['project-friends', projectId],
  })
  void queryClient.invalidateQueries({
    queryKey: ['project-friends', friendProjectId],
  })
  void queryClient.invalidateQueries({ queryKey: ['projects'] })
}

export function useAddFriendlyProject(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (friendProjectId: string) => {
      await apiClient.post(`/projects/${projectId}/friends`, {
        friend_project_id: friendProjectId,
      })
    },
    onSuccess: (_data, friendProjectId) => {
      invalidateBothSides(queryClient, projectId, friendProjectId)
    },
  })
}

export function useRemoveFriendlyProject(projectId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (friendProjectId: string) => {
      await apiClient.delete(`/projects/${projectId}/friends/${friendProjectId}`)
    },
    onSuccess: (_data, friendProjectId) => {
      invalidateBothSides(queryClient, projectId, friendProjectId)
    },
  })
}
