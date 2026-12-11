import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'

interface DirectoryEntry {
  name: string
  path: string
  has_git: boolean
}

interface DirectoriesResponse {
  directories: DirectoryEntry[]
  root: string
}

export function useDirectories(subpath: string = '') {
  return useQuery({
    queryKey: ['directories', subpath],
    queryFn: async () => {
      const params = subpath ? { subpath } : {}
      const { data } = await apiClient.get<DirectoriesResponse>('/directories', { params })
      return data
    },
  })
}

export type { DirectoryEntry }
