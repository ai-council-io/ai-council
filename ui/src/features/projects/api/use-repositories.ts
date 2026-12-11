import { useMutation, useQueryClient } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import type { ProjectProvider, ProjectRepository } from '@/types/api'

// Repository CRUD for a project (ADR-046, M6.1). The list itself rides on
// the project response (`project.repositories`), so every mutation simply
// invalidates the project query.

export interface AddRepositoryInput {
  projectId: string
  provider: ProjectProvider
  canonical_url?: string
  provider_repo_id?: string
  default_branch?: string
  local_path?: string
  name?: string
  description?: string
}

export function useAddRepository() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ projectId, ...body }: AddRepositoryInput) => {
      const { data } = await apiClient.post<ProjectRepository>(
        `/projects/${projectId}/repositories`,
        body,
      )
      return data
    },
    onSuccess: (_data, { projectId }) => {
      void queryClient.invalidateQueries({ queryKey: ['project', projectId] })
      void queryClient.invalidateQueries({ queryKey: ['projects'] })
    },
  })
}

export function useUpdateRepository() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({
      projectId,
      repositoryId,
      description,
      default_branch,
    }: {
      projectId: string
      repositoryId: string
      description?: string
      default_branch?: string
    }) => {
      const { data } = await apiClient.patch<ProjectRepository>(
        `/projects/${projectId}/repositories/${repositoryId}`,
        { description, default_branch },
      )
      return data
    },
    onSuccess: (_data, { projectId }) => {
      void queryClient.invalidateQueries({ queryKey: ['project', projectId] })
    },
  })
}

export function useRemoveRepository() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({
      projectId,
      repositoryId,
    }: {
      projectId: string
      repositoryId: string
    }) => {
      await apiClient.delete(
        `/projects/${projectId}/repositories/${repositoryId}`,
      )
    },
    onSuccess: (_data, { projectId }) => {
      void queryClient.invalidateQueries({ queryKey: ['project', projectId] })
      void queryClient.invalidateQueries({ queryKey: ['projects'] })
    },
  })
}
